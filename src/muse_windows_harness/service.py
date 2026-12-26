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
``--yolo`` the service runs in confirm mode: destructive commands are
refused by the YOLO gate in ``commands.run_command`` for its whole life.
"""

from __future__ import annotations

import asyncio
import logging
import platform
from pathlib import Path
from typing import Callable

from muse_windows_harness import __version__, chat, commands, state
from muse_windows_harness._vendor import server_hosts
from muse_windows_harness._vendor.link_client import (
    DeviceDescription,
    LinkSession,
    Outcome,
)

log = logging.getLogger(__name__)

TRANSPORT_TIMEOUT_S = 20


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
    connect: Callable | None = None,
) -> LinkSession:
    """A LinkSession that answers invokes with the harness commands."""
    from muse_windows_harness._vendor import muse_api

    session_id = muse_api.vm_session_id(vm)
    if not session_id:
        raise chat.ChatError("The VM chosen has no id a session can name.")

    def run(name: str, params: dict, timeout_ms: int | None) -> dict:
        return commands.run_command(name, params, yolo=yolo)

    return LinkSession(
        noise_host=server_hosts.noise_host(pairing.get("noise_host")),
        vm_id=session_id,
        vm_auth_token=vm["vm_auth_token"],
        device=describe_device(pairing["node_id"]),
        run_command=run,
        connect=connect,
    )


class HarnessService:
    """One resident service run: connect, register, answer invokes."""

    def __init__(
        self,
        *,
        yolo: bool = False,
        credentials_dir: Path | None = None,
        connect: Callable | None = None,
    ) -> None:
        self.yolo = yolo
        self.credentials_dir = credentials_dir
        self.connect = connect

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
        return build_session(pairing, vm, yolo=self.yolo, connect=self.connect)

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
            "harness serving (%s)", "yolo mode" if self.yolo else "confirm mode"
        )
        return await task

    async def serve(
        self, *, session_id: str | None = None, stop: asyncio.Event | None = None
    ) -> int:
        """Connect and serve until Ctrl-C or ``stop``; 0 on a clean stop."""
        _ = session_id  # reserved: a side chat the service also follows later
        directory = self.credentials_dir or state.state_dir()
        pairing = chat.load_pairing(directory)
        session = self._open_session(pairing)
        own_stop = stop if stop is not None else asyncio.Event()
        try:
            outcome = await self.serve_session(session, own_stop)
        except KeyboardInterrupt:
            own_stop.set()
            return 0
        if outcome is Outcome.STOPPED:
            return 0
        log.warning("harness session ended: %s", outcome.value)
        return 1


async def serve(
    *,
    yolo: bool = False,
    session_id: str | None = None,
    credentials_dir: Path | None = None,
    connect: Callable | None = None,
    stop: asyncio.Event | None = None,
) -> int:
    """Serve the harness commands until Ctrl-C; 0 on a clean stop."""
    service = HarnessService(
        yolo=yolo, credentials_dir=credentials_dir, connect=connect
    )
    return await service.serve(session_id=session_id, stop=stop)
