"""The resident harness service.

Connects to your Muse's VM, registers the harness commands
(:func:`commands.specs`) with ``link.register``, and answers every
``link.invoke`` with :func:`commands.run_command`, returning the result
with ``link.result``. The invoke dispatch itself lives in the vendored
:class:`~muse_windows_harness._vendor.link_client.LinkSession`; this
module only owns the service loop around it, following the shape of the
SDK's ``musegadget.service.Service`` without its Linux-only parts (no
run-as account, no local Unix socket, no wake scheduler — waking is
``chat.ChatConnection``'s job, reused here only through its helpers).

Entry point: :func:`serve` (also ``muse-win-harness serve``). It runs
until Ctrl-C (or the caller's ``stop`` event), then returns 0. Without
``--yolo`` the service starts in confirm mode: destructive commands are
refused by the YOLO gate in ``commands.run_command``. The gate reads a
shared :class:`YoloFlag`, so the local API (``POST /api/yolo``) can flip
the mode while the service runs; the flip applies to the next invoke.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import threading
from pathlib import Path
from typing import Callable

from muse_windows_harness import __version__, activity, chat, commands, state
from muse_windows_harness._vendor import server_hosts
from muse_windows_harness._vendor.link_client import (
    DeviceDescription,
    LinkSession,
    Outcome,
)

log = logging.getLogger(__name__)

TRANSPORT_TIMEOUT_S = 20

# Reconnect defaults for `serve` (see HarnessService.serve): reconnect
# forever, waiting 1s after the first drop and doubling up to 60s.
# Unlimited is the default because a resident service that exits on a
# transient network or VM drop defeats its own purpose; the user stops
# it with Ctrl-C (or POST /api/serve/stop), never by waiting for a drop.
DEFAULT_RECONNECT_ATTEMPTS = 0  # 0 = keep trying forever
DEFAULT_RECONNECT_DELAY_S = 1.0
DEFAULT_RECONNECT_MAX_DELAY_S = 60.0


def backoff_delay(attempt: int, initial: float, maximum: float) -> float:
    """Delay before reconnect attempt number ``attempt`` (1-based).

    Doubles from ``initial`` up to ``maximum``: 1, 2, 4, 8, 16, 32, 60, 60…
    """
    return min(initial * (2 ** (attempt - 1)), maximum)


class YoloFlag:
    """The YOLO switch, shared so it can change while the service runs.

    ``build_session`` reads it at each invoke, so a toggle from the local
    API (``POST /api/yolo``) takes effect on the next command Muse sends,
    without restarting the service. The flag is the only mutable part of
    the gate; ``commands.run_command`` itself still takes a plain bool.
    """

    def __init__(self, enabled: bool = False) -> None:
        self._enabled = bool(enabled)
        self._lock = threading.Lock()

    def set(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled


def describe_device(node_id: str) -> DeviceDescription:
    """This PC as a gadget device, with the harness commands registered."""
    return DeviceDescription(
        node_id=node_id,
        display_name=platform.node() or node_id,
        version=__version__,
        commands=commands.specs(),
    )


def build_session(
    pairing: dict,
    vm: dict,
    *,
    yolo: bool = False,
    yolo_flag: YoloFlag | None = None,
    activity_log: activity.ActivityLog | None = None,
    connect: Callable | None = None,
) -> LinkSession:
    """A LinkSession that answers invokes with the harness commands.

    ``yolo_flag``, when given, is read at each invoke (so a toggle applies
    to the next command); otherwise the fixed ``yolo`` value gates every
    invoke. ``activity_log`` records each invoke and its outcome.
    """
    from muse_windows_harness._vendor import muse_api

    session_id = muse_api.vm_session_id(vm)
    if not session_id:
        raise chat.ChatError("The VM chosen has no id a session can name.")

    def run(name: str, params: dict, timeout_ms: int | None) -> dict:
        current_yolo = yolo_flag.enabled if yolo_flag is not None else yolo
        result = commands.run_command(name, params, yolo=current_yolo)
        if activity_log is not None:
            activity_log.record(name, result)
        return result

    return LinkSession(
        noise_host=server_hosts.noise_host(pairing.get("noise_host")),
        vm_id=session_id,
        vm_auth_token=vm["vm_auth_token"],
        device=describe_device(pairing["node_id"]),
        run_command=run,
        connect=connect,
    )


class HarnessService:
    """One resident service run: connect, register, answer invokes.

    With the default reconnect settings, :meth:`serve` keeps the service
    up across drops: a lost connection (or a failed connect) is retried
    with exponential backoff, forever unless ``reconnect_attempts`` caps
    it. Only a stop request (Ctrl-C / the ``stop`` event) and terminal
    failures — the pairing is gone (``UNPAIRED``, or a
    :class:`~muse_windows_harness.chat.TerminalChatError` such as "not
    paired" or "refresh token dead") — end the loop without retrying.
    """

    def __init__(
        self,
        *,
        yolo: bool = False,
        yolo_flag: YoloFlag | None = None,
        activity_log: activity.ActivityLog | None = None,
        credentials_dir: Path | None = None,
        connect: Callable | None = None,
        reconnect_attempts: int = DEFAULT_RECONNECT_ATTEMPTS,
        reconnect_delay: float = DEFAULT_RECONNECT_DELAY_S,
        reconnect_max_delay: float = DEFAULT_RECONNECT_MAX_DELAY_S,
    ) -> None:
        self.yolo = yolo
        self.yolo_flag = yolo_flag if yolo_flag is not None else YoloFlag(yolo)
        self.activity_log = activity_log
        self.credentials_dir = credentials_dir
        self.connect = connect
        self.reconnect_attempts = reconnect_attempts
        self.reconnect_delay = reconnect_delay
        self.reconnect_max_delay = reconnect_max_delay

    @property
    def yolo_enabled(self) -> bool:
        return self.yolo_flag.enabled

    def _open_session(self, pairing: dict) -> LinkSession:
        """Refresh tokens, pick the VM, and build the session."""
        directory = self.credentials_dir or state.state_dir()
        try:
            sdk_token = state.sdk_token(directory)
        except ValueError:
            log.warning("saved SDK token is invalid; refreshing without it")
            sdk_token = None
        pairing = chat.refresh_tokens(pairing, directory, sdk_token=sdk_token)
        vms, status = chat.fetch_vms(pairing)
        if status == 401:
            log.warning("device token rejected by the API; refreshing")
            pairing = chat.refresh_tokens(
                pairing, directory, force=True, sdk_token=sdk_token
            )
            vms, status = chat.fetch_vms(pairing)
        if not vms:
            if status is None:
                raise chat.ChatError(
                    "Could not reach api.muse.ai.\n"
                    "  Check the network connection and try again."
                )
            raise chat.ChatError(
                f"Muse returned no VMs for this device (HTTP {status}).\n"
                "  Check the Muse app still lists this device, then pair again:\n"
                "    muse-win-pair pair --force"
            )
        vm = chat.select_vm(vms, pairing.get("preferred_vm_id"))
        if vm is None:
            raise chat.ChatError("Muse returned no VMs for this device.")
        return build_session(
            pairing,
            vm,
            yolo=self.yolo,
            yolo_flag=self.yolo_flag,
            activity_log=self.activity_log,
            connect=self.connect,
        )

    async def serve_session(self, session: LinkSession, stop: asyncio.Event) -> Outcome:
        """Run one session until ``stop`` is set; returns its outcome."""
        task = asyncio.ensure_future(session.run(stop))
        try:
            await session.wait_transport_ready(TRANSPORT_TIMEOUT_S)
            await session.wait_registered(TRANSPORT_TIMEOUT_S)
        except (asyncio.TimeoutError, ConnectionError) as exc:
            stop.set()
            outcome = await asyncio.wait_for(task, 5)
            raise chat.ChatError(
                f"Could not connect to the VM ({type(exc).__name__}).\n"
                "  Try again in a bit; the VM may still be waking up."
            ) from exc
        log.info(
            "harness serving (%s)",
            "yolo mode" if self.yolo_flag.enabled else "confirm mode",
        )
        return await task

    async def serve(
        self, *, session_id: str | None = None, stop: asyncio.Event | None = None
    ) -> int:
        """Connect and serve until Ctrl-C or ``stop``; 0 on a clean stop.

        A dropped session (or a failed connect) reconnects with backoff
        (see the class docstring); the pairing is re-read from disk on
        every attempt, so a token rotation during the run is picked up.
        Returns 1 when the reconnect budget runs out.
        """
        _ = session_id  # reserved: a side chat the service also follows later
        directory = self.credentials_dir or state.state_dir()
        own_stop = stop if stop is not None else asyncio.Event()
        reconnects = 0
        while True:
            pairing = chat.load_pairing(directory)
            try:
                session = self._open_session(pairing)
                outcome = await self.serve_session(session, own_stop)
            except KeyboardInterrupt:
                own_stop.set()
                return 0
            except chat.TerminalChatError:
                raise
            except chat.ChatError as exc:
                log.warning("harness connection failed: %s", exc)
                outcome = None
            if outcome is Outcome.STOPPED or own_stop.is_set():
                return 0
            if outcome is Outcome.UNPAIRED:
                raise chat.ChatError(
                    "The Muse removed this device (unpaired).\n"
                    "  Pair again with the muse-windows-pairing tool:\n"
                    "    muse-win-pair pair --force"
                )
            reconnects += 1
            if self.reconnect_attempts and reconnects > self.reconnect_attempts:
                log.error(
                    "reconnect attempts exhausted (%d); stopping",
                    self.reconnect_attempts,
                )
                return 1
            delay = backoff_delay(
                reconnects, self.reconnect_delay, self.reconnect_max_delay
            )
            log.warning(
                "harness session ended (%s); reconnecting in %.1fs "
                "(attempt %d%s)",
                outcome.value if outcome is not None else "connect failed",
                delay,
                reconnects,
                "" if not self.reconnect_attempts else f" of {self.reconnect_attempts}",
            )
            try:
                await asyncio.wait_for(own_stop.wait(), timeout=delay)
                return 0  # stopped while waiting to reconnect
            except asyncio.TimeoutError:
                continue


async def serve(
    *,
    yolo: bool = False,
    yolo_flag: YoloFlag | None = None,
    activity_log: activity.ActivityLog | None = None,
    session_id: str | None = None,
    credentials_dir: Path | None = None,
    connect: Callable | None = None,
    stop: asyncio.Event | None = None,
    reconnect_attempts: int = DEFAULT_RECONNECT_ATTEMPTS,
    reconnect_delay: float = DEFAULT_RECONNECT_DELAY_S,
    reconnect_max_delay: float = DEFAULT_RECONNECT_MAX_DELAY_S,
) -> int:
    """Serve the harness commands until Ctrl-C; 0 on a clean stop.

    Reconnects with backoff after a drop (unlimited by default); see
    :class:`HarnessService`.
    """
    service = HarnessService(
        yolo=yolo,
        yolo_flag=yolo_flag,
        activity_log=activity_log,
        credentials_dir=credentials_dir,
        connect=connect,
        reconnect_attempts=reconnect_attempts,
        reconnect_delay=reconnect_delay,
        reconnect_max_delay=reconnect_max_delay,
    )
    return await service.serve(session_id=session_id, stop=stop)
