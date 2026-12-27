"""Connect to your Muse's VM and chat, over the paired device credentials.

The minimal path is: load the pairing -> refresh the device tokens when
they are due -> ``fetch_vms`` -> pick the VM -> Noise WebSocket -> send on
``/chat/stream`` -> follow the answer on ``/chat/subscribe``.

Nothing here pairs: pairing is ``muse-win-pair pair``'s job (in the
muse-windows-pairing tool). Token values are never printed or logged.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import time
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Callable

from muse_windows_harness import __version__, state
from muse_windows_harness._vendor import muse_api, server_hosts
from muse_windows_harness._vendor.link_client import (
    DeviceDescription,
    HttpStreamError,
    LinkSession,
    Outcome,
    acknowledgement,
)
from muse_windows_harness._vendor.muse_turn import (
    MuseTurn,
    TurnEvent,
    _acknowledged_message_ids,
)

log = logging.getLogger(__name__)

# Device tokens rotate every 3 hours (the API's rotation age).
TOKEN_REFRESH_AGE_S = 3 * 3600
# How long the one-shot wait for Muse's answer runs, unless --wait says otherwise.
DEFAULT_WAIT_S = 300
# How long a fresh side chat's subscription gets to open before sending.
SUBSCRIBE_OPEN_TIMEOUT_S = 30
# How long connect waits for the Noise handshake and the registration.
TRANSPORT_TIMEOUT_S = 20
# Pause after waking a VM before trying again.
WAKE_RETRY_DELAY_S = 10
REPLY_POLL_S = 0.5
CLEANUP_S = 2.0
MAX_HELD_EVENTS = 64
MAX_HELD_TEXT_BYTES = 64 * 1024


class ChatError(Exception):
    """A chat failure, worded for the user (never carrying a token)."""


class TerminalChatError(ChatError):
    """A chat failure retrying cannot fix (pair again, or re-pair).

    ``serve``'s reconnect loop treats this as terminal and stops, while a
    plain ChatError (network down, VM asleep, rotation unanswered) is
    retried with backoff.
    """


# -- pairing and tokens ---------------------------------------------------

def load_pairing(directory: Path | None = None) -> dict:
    """The saved pairing, or a ChatError saying how to get one."""
    directory = directory or state.state_dir()
    pairing_state, pairing = state.pairing_state(directory)
    if pairing_state == state.GONE:
        raise TerminalChatError(
            "Not paired yet: no pairing is saved in "
            f"{directory}.\n"
            "  Pair this PC first with the muse-windows-pairing tool:\n"
            "    muse-win-pair pair\n"
            "  then run this again."
        )
    if pairing_state == state.INVALID:
        problem = state.pairing_problem(pairing)
        raise TerminalChatError(
            f"The saved pairing is unusable ({problem or 'invalid record'}).\n"
            "  Pair again with the muse-windows-pairing tool:\n"
            "    muse-win-pair pair --force"
        )
    if pairing is None:
        raise TerminalChatError(
            f"Could not read the saved pairing in {directory}.\n"
            "  Run `muse-win-pair doctor` in the muse-windows-pairing tool."
        )
    return pairing


def refresh_tokens(
    pairing: dict,
    directory: Path | None = None,
    *,
    force: bool = False,
    sdk_token: str | None = None,
) -> dict:
    """The pairing with current device tokens, rotating them when they are due.

    Returns the pairing unchanged when its access token is still fresh, or
    when a refresh provably never used the refresh token. Raises ChatError
    when the pairing was refused (pair again), when a rotation went
    unanswered (wait 5 minutes: the old tokens are kept), or when the
    rotated pair could not be saved (the old tokens are kept).

    The old saved file is never touched until the rotated pair is confirmed
    valid: the refresh token is single-use with one previous grace, so
    losing it would end the pairing.
    """
    directory = directory or state.state_dir()
    saved_at = pairing.get("access_token_saved_at", 0)
    if not force and saved_at > time.time() - TOKEN_REFRESH_AGE_S:
        return pairing
    if state.rotation_held(pairing, directory):
        raise ChatError(
            "A token rotation just went unanswered; the old tokens are kept.\n"
            "  Wait 5 minutes, then try again. If it keeps failing, pair again:\n"
            "    muse-win-pair pair --force"
        )
    api_root = muse_api.api_root(pairing.get("api_url_v2", ""))
    try:
        already = state.begin_rotation(pairing, directory)
    except OSError:
        log.warning("token rotation not started: its journal can't be saved")
        return pairing
    if already:
        log.info("an earlier rotation of this refresh token went unanswered")
    tokens, status = muse_api.refresh_device_token(
        pairing["refresh_token"], pairing["node_id"], api_root, sdk_token
    )
    if tokens:
        access = tokens.get("access_token")
        refresh = tokens.get("refresh_token")
        if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh):
            log.warning("token refresh response missing tokens")
            raise ChatError(
                "The token rotation answered without new tokens; "
                "the old tokens are kept.\n"
                "  Wait 5 minutes, then try again."
            )
        rotated = {
            **pairing,
            "access_token": access,
            "refresh_token": refresh,
            "access_token_saved_at": int(time.time()),
        }
        try:
            state.save_json(state.PAIRING_FILE, rotated, directory)
        except OSError:
            # The old file is whole (atomic write); the server may already
            # have rotated, so the journal stays and holds the next retry.
            raise ChatError(
                "The rotated tokens could not be saved; the old pairing "
                "is still in place.\n"
                "  Wait 5 minutes, then try again."
            ) from None
        state.end_rotation(directory)
        log.info("device token rotated")
        return rotated
    if status == 401:
        state.end_rotation(directory)
        raise TerminalChatError(
            "The pairing was refused by the Muse API (the refresh token "
            "is dead).\n"
            "  Pair again with the muse-windows-pairing tool:\n"
            "    muse-win-pair pair --force"
        )
    if muse_api.may_have_rotated(status):
        # The journal stays: the next try within 5 minutes is held above.
        raise ChatError(
            "The token rotation got no usable answer; the old tokens are kept.\n"
            "  Wait 5 minutes, then try again."
        )
    state.end_rotation(directory)
    return pairing


# -- VM lookup ------------------------------------------------------------

def fetch_vms(pairing: dict) -> tuple[list[dict], int | None]:
    """Leased VMs for the device token, plus the HTTP status if one arrived."""
    api_root = muse_api.api_root(pairing.get("api_url_v2", ""))
    return muse_api.fetch_vms_with_status(pairing["access_token"], api_root)


def select_vm(vms: list[dict], preferred_vm_id: object = None) -> dict | None:
    """The VM to connect to: the one setup named, else the default, else the first."""
    if isinstance(preferred_vm_id, str) and preferred_vm_id:
        for vm in vms:
            if muse_api.vm_session_id(vm) == preferred_vm_id:
                return vm
    return next((v for v in vms if v.get("is_default")), vms[0] if vms else None)


def _no_commands(name: str, params: dict, timeout_ms: int | None) -> dict:
    """Muse's device commands, of which this chat-only client registers none."""
    return {"ok": False, "error": "this device registers no commands"}


def describe_device(node_id: str) -> DeviceDescription:
    """This PC as a gadget device, for link.register."""
    return DeviceDescription(
        node_id=node_id,
        display_name=platform.node() or node_id,
        version=__version__,
        commands={},
    )


# -- following one answer ---------------------------------------------------

def _text_bytes(event: dict) -> int:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return 0
    return sum(
        len(payload[key].encode("utf-8", errors="surrogatepass"))
        for key in ("text", "display_text", "content", "transcript")
        if isinstance(payload.get(key), str)
    )


class _ReplyReader:
    """Passes MuseTurn the events that follow one request's own message.

    Events repeating an earlier ``seq`` are dropped. Until Muse acknowledges
    the message, events wait here (bounded). Then a ``message.user`` event
    for the acknowledged message opens the answer, and one for any other
    message on the chat closes it again; events of a reply already taken,
    and events naming the message or a taken reply as their parent, always
    count.
    """

    def __init__(self, turn: MuseTurn) -> None:
        self.turn = turn
        self.changed = asyncio.Event()
        self.user_ids: set[str] | None = None
        self.after_note = False
        self.last_seq = 0
        self.last_row_seq = 0
        self.held: list[dict] = []
        self.held_text = 0
        self.events: list[TurnEvent] = []

    def take(self, event: dict) -> None:
        seq = event.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            if event.get("event") in ("message.user", "message.assistant"):
                if seq <= self.last_row_seq:
                    return
                self.last_row_seq = seq
            else:
                if seq <= self.last_seq:
                    return
                self.last_seq = seq
        if self.user_ids is None:
            if len(self.held) >= MAX_HELD_EVENTS:
                raise ValueError("too many chat events before Muse acknowledged the message")
            self.held_text += _text_bytes(event)
            if self.held_text > MAX_HELD_TEXT_BYTES:
                raise ValueError("more than 64 KiB of chat text before Muse acknowledged the message")
            self.held.append(event)
            return
        self._route(event)
        self.changed.set()

    def acknowledge(self, response: dict, *, fresh: bool) -> None:
        self.turn.acknowledge(response)
        self.user_ids = _acknowledged_message_ids(response)
        self.after_note = fresh
        held, self.held = self.held, []
        for event in held:
            self._route(event)
        self.changed.set()

    def _route(self, event: dict) -> None:
        payload = event.get("payload")
        if event.get("type") != "event" or not isinstance(payload, dict):
            return
        chat = payload.get("session_id") or event.get("session_id")
        if chat and self.turn.session_id and chat != self.turn.session_id:
            return
        message_id = payload.get("message_id") or event.get("message_id") or payload.get("id")
        message_id = message_id if isinstance(message_id, str) else None
        if event.get("event") == "message.user":
            self.after_note = message_id in self.user_ids
            return
        parent = payload.get("reply_to_message_id") or payload.get("parent_message_id")
        parent = parent if isinstance(parent, str) else None
        if (
            self.after_note
            or parent in self.user_ids
            or self.turn._reply_key(message_id) is not None
            or self.turn._reply_key(parent) is not None
        ):
            self.events.extend(self.turn.feed(event))

    def drain_events(self) -> list[TurnEvent]:
        events, self.events = self.events, []
        return events


def _reply_text(turn: MuseTurn) -> str:
    return "\n\n".join(
        reply.text.strip() for reply in turn.replies.values() if reply.text.strip()
    )


def _stream_problem(follower: asyncio.Future) -> str:
    """Why the reply stream ended, without text a server could have put there."""
    exc = None if follower.cancelled() else follower.exception()
    if exc is None:
        return "Muse closed the reply stream"
    if isinstance(exc, HttpStreamError):
        return f"HTTP {exc.status}"
    if isinstance(exc, ValueError):  # the size bounds in MuseTurn and subscribe_chat
        return str(exc)
    return f"the reply stream failed ({type(exc).__name__})"


async def _wait_for_event(event: asyncio.Event, task: asyncio.Future, timeout: float) -> None:
    """Wait until ``event`` is set, ``task`` ends or ``timeout`` passes."""
    if event.is_set() or task.done() or timeout <= 0:
        return
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({waiter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()


async def _follow(
    session: LinkSession,
    session_id: str | None,
    opened: asyncio.Event,
    reader: _ReplyReader,
) -> None:
    async for event in session.subscribe_chat(session_id, opened=opened):
        reader.take(event)


@dataclass
class SendOutcome:
    """What waiting for one answer ended with."""

    reply: str | None  # the answer text, or None when none came
    partial: bool = False  # True when the wait ran out mid-answer
    detail: str = ""  # why it ended early, when it did


async def send_and_wait(
    session: LinkSession,
    message: str,
    session_id: str | None = None,
    *,
    wait_s: float = DEFAULT_WAIT_S,
    emit: Callable[[TurnEvent], None] | None = None,
) -> SendOutcome:
    """Send a message and wait up to ``wait_s`` seconds in all for Muse's answer.

    The chat subscription opens before the message goes. A side chat Muse
    doesn't know yet is created by the message, so the message goes first
    and the chat's replies are the answer. ``emit`` gets each turn event
    (reply text as it streams) as it arrives.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    reader = _ReplyReader(MuseTurn(session_id))
    opened = asyncio.Event()

    def follow() -> asyncio.Future:
        return asyncio.ensure_future(_follow(session, session_id, opened, reader))

    follower, sending = follow(), None
    try:
        await _wait_for_event(opened, follower, min(wait_s, SUBSCRIBE_OPEN_TIMEOUT_S))
        fresh = False
        if not opened.is_set():
            failure = None if not follower.done() or follower.cancelled() else follower.exception()
            if session_id and isinstance(failure, HttpStreamError) and failure.status == 404:
                fresh = True  # Muse doesn't know this side chat; the message creates it
            else:
                why = _stream_problem(follower) if follower.done() else "it did not open in time"
                raise ChatError(
                    f"could not follow Muse's replies ({why}); the message was not sent"
                )
        sending = asyncio.ensure_future(session.send_chat(message, session_id))
        await asyncio.wait({sending}, timeout=max(deadline - loop.time(), 0.0))
        if not sending.done():
            raise ChatError(
                f"Muse did not acknowledge the message within {wait_s:g} seconds; "
                "it may still have received it, and the message is not resent"
            )
        ack = sending.result()
        try:
            reader.acknowledge(acknowledgement(ack), fresh=fresh)
        except ValueError as exc:
            raise ChatError(f"Muse's acknowledgement was invalid: {exc}") from None
        if fresh:
            follower = follow()
        turn = reader.turn
        while True:
            if emit is not None:
                for turn_event in reader.drain_events():
                    emit(turn_event)
            now = time.monotonic()
            if turn.settled(now) or (_reply_text(turn) and turn.complete(now)):
                return SendOutcome(_reply_text(turn))
            remaining = deadline - loop.time()
            if follower.done() or remaining <= 0:
                detail = (
                    _stream_problem(follower)
                    if follower.done()
                    else f"no answer within {wait_s:g} seconds"
                )
                text = _reply_text(turn)
                return SendOutcome(text if text else None, True, detail)
            reader.changed.clear()
            await _wait_for_event(reader.changed, follower, min(remaining, REPLY_POLL_S))
    finally:
        tasks = {t for t in (follower, sending) if t is not None and not t.done()}
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=CLEANUP_S)


def _ack_result(ack: dict) -> dict:
    """Muse's acknowledgement payload, with its message id checked.

    Mirrors the vendored reader's rules (``muse_turn._acknowledged_message_ids``,
    the same check the CLI's ``send_and_wait`` applies): the id may live under
    ``"result"`` or at the top level, and either ``message_id`` or
    ``reply_to_message_id`` names the user message. The returned dict always
    carries ``message_id`` — normalized from ``reply_to_message_id`` when that
    is the one present — so callers such as ``api.ChatBridge.send`` and the
    CLI's ``--send-only`` (both read ``["message_id"]``) keep working unchanged.
    """
    try:
        response = acknowledgement(ack)
        _acknowledged_message_ids(response)
    except ValueError:
        raise ChatError("Muse accepted the message without an acknowledgement") from None
    result = response.get("result", response)
    normalized = dict(result)
    if not isinstance(normalized.get("message_id"), str) or not normalized["message_id"]:
        normalized["message_id"] = result["reply_to_message_id"]
    return normalized


async def _subscribe_discard(
    session: LinkSession, session_id: str, opened: asyncio.Event
) -> None:
    """Consume a chat subscription, dropping its events.

    ``send_only`` opens the subscribe first for a side chat (mirroring
    :func:`send_and_wait`); it needs the stream open, not the events.
    """
    async for _event in session.subscribe_chat(session_id, opened=opened):
        pass


async def send_only(
    session: LinkSession, message: str, session_id: str | None = None
) -> dict:
    """Send a message and return Muse's acknowledgement (with ``message_id``).

    For a side chat the subscription opens first, mirroring
    :func:`send_and_wait`: a 404 means Muse doesn't know the chat yet and
    the message creates it, so the send still goes ahead; any other
    subscription failure means the message was not sent. The main chat
    (no ``session_id``) sends directly, as before.
    """
    if not session_id:
        ack = await asyncio.wait_for(session.send_chat(message, None), timeout=60)
        return _ack_result(ack)
    opened = asyncio.Event()
    follower = asyncio.ensure_future(
        _subscribe_discard(session, session_id, opened)
    )
    try:
        await _wait_for_event(opened, follower, SUBSCRIBE_OPEN_TIMEOUT_S)
        if not opened.is_set():
            failure = None if not follower.done() or follower.cancelled() else follower.exception()
            if not (isinstance(failure, HttpStreamError) and failure.status == 404):
                why = _stream_problem(follower) if follower.done() else "it did not open in time"
                raise ChatError(
                    f"could not follow Muse's replies ({why}); the message was not sent"
                )
            # Fresh: Muse doesn't know this side chat; the message creates it.
        ack = await asyncio.wait_for(session.send_chat(message, session_id), timeout=60)
        return _ack_result(ack)
    finally:
        if not follower.done():
            follower.cancel()
        await asyncio.wait({follower}, timeout=CLEANUP_S)


# -- connection -------------------------------------------------------------

class ChatConnection:
    """One connected Noise session to your Muse's VM."""

    def __init__(self, session: LinkSession, stop: asyncio.Event, task: asyncio.Task) -> None:
        self.session = session
        self._stop = stop
        self._task = task

    @classmethod
    async def open(
        cls,
        pairing: dict,
        directory: Path | None = None,
        *,
        vm_id: str | None = None,
        wake: bool = True,
        connect: Callable | None = None,
        register_device: bool = True,
    ) -> "ChatConnection":
        """Connect to the VM: refresh tokens when due, fetch VMs, Noise handshake.

        Retries once after waking a VM the edge couldn't reach, and once
        after re-fetching VMs when the VM bearer was rejected.

        With ``register_device=False`` no ``link.register`` is sent, so the
        session never takes over another connection's device registration
        (the SDK voice-call's pattern); the session still chats and calls.
        ``serve`` keeps the registering session, and ``call`` opens its own
        non-registering one, so the two can run side by side.
        """
        directory = directory or state.state_dir()
        try:
            sdk_token = state.sdk_token(directory)
        except ValueError:
            log.warning("saved SDK token is invalid; refreshing without it")
            sdk_token = None
        pairing = refresh_tokens(pairing, directory, sdk_token=sdk_token)
        api_root = muse_api.api_root(pairing.get("api_url_v2", ""))
        vms, status = fetch_vms(pairing)
        if status == 401:
            log.warning("device token rejected by the API; refreshing")
            pairing = refresh_tokens(pairing, directory, force=True, sdk_token=sdk_token)
            vms, status = fetch_vms(pairing)
        if not vms:
            if status is None:
                raise ChatError(
                    "Could not reach api.muse.ai.\n"
                    "  Check the network connection and try again."
                )
            raise ChatError(
                f"Muse returned no VMs for this device (HTTP {status}).\n"
                "  Check the Muse app still lists this device, then pair again:\n"
                "    muse-win-pair pair --force"
            )
        vm = select_vm(vms, vm_id or pairing.get("preferred_vm_id"))
        if vm is None:
            raise ChatError("Muse returned no VMs for this device.")
        session_id = muse_api.vm_session_id(vm)
        if not session_id:
            raise ChatError("The VM chosen has no id a session can name.")

        woke = False
        refetched = False
        while True:
            session = LinkSession(
                noise_host=server_hosts.noise_host(pairing.get("noise_host")),
                vm_id=session_id,
                vm_auth_token=vm["vm_auth_token"],
                device=describe_device(pairing["node_id"]),
                run_command=_no_commands,
                connect=connect,
                register_device=register_device,
            )
            stop = asyncio.Event()
            task = asyncio.ensure_future(session.run(stop))
            try:
                await session.wait_transport_ready(TRANSPORT_TIMEOUT_S)
                if register_device:
                    await session.wait_registered(TRANSPORT_TIMEOUT_S)
            except (asyncio.TimeoutError, ConnectionError):
                outcome = task.result() if task.done() and not task.cancelled() else None
                if isinstance(outcome, Outcome):
                    if outcome is Outcome.UNREACHABLE and wake and not woke:
                        woke = True
                        log.info("VM unreachable; waking it once")
                        muse_api.wake_vm(pairing["access_token"], session_id, api_root)
                        await asyncio.sleep(WAKE_RETRY_DELAY_S)
                        continue
                    if outcome is Outcome.AUTH_REJECTED and not refetched:
                        refetched = True
                        log.info("VM bearer rejected; re-fetching VMs once")
                        vms, _ = fetch_vms(pairing)
                        vm = select_vm(vms, vm_id or pairing.get("preferred_vm_id"))
                        if vm is None:
                            break
                        session_id = muse_api.vm_session_id(vm)
                        continue
                    raise ChatError(
                        f"Could not connect to the VM ({outcome.value}).\n"
                        "  Try again in a bit; if it keeps failing, run "
                        "`muse-win-pair doctor` in the muse-windows-pairing tool."
                    ) from None
                if task.done() and not task.cancelled() and task.exception() is not None:
                    exc = task.exception()
                    raise ChatError(
                        f"Could not connect to the VM ({type(exc).__name__}).\n"
                        "  Check the network connection and try again."
                    ) from None
                raise ChatError(
                    "The VM did not answer in time.\n"
                    "  Try again in a bit; the VM may still be waking up."
                ) from None
            return cls(session, stop, task)

    async def send_and_wait(
        self,
        message: str,
        session_id: str | None = None,
        *,
        wait_s: float = DEFAULT_WAIT_S,
        emit: Callable[[TurnEvent], None] | None = None,
    ) -> SendOutcome:
        return await send_and_wait(
            self.session, message, session_id, wait_s=wait_s, emit=emit
        )

    async def send_only(
        self, message: str, session_id: str | None = None
    ) -> dict:
        return await send_only(self.session, message, session_id)

    async def close(self) -> None:
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def __aenter__(self) -> "ChatConnection":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()


async def iter_events(
    session: LinkSession, session_id: str | None = None
) -> AsyncIterator[dict]:
    """Yield raw chat events from the subscription (for the interactive loop)."""
    async for event in session.subscribe_chat(session_id):
        yield event
