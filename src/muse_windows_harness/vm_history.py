"""The VM's own chat history: ``GET /chat/history`` on the daemon.

``GET /api/messages`` only holds what this API server itself sent and
received while running. The VM keeps the real history: the 2026-12-27
live probe answered ``GET /chat/history?limit=20`` with 200 and
``{"ok": true, "result": {"channel": "all", "chat_events": [...]}}``
(RESEARCH.md §1.1). This module fetches it on a non-registering
connection (like the session probes) and extracts plain messages the
desktop can show.

Event shape, as the vendored parsers read it (the ESP32
``muse_apps_chat.c`` parser and ``muse_turn.py``): each event is a
record with ``event`` / ``event_name``, ``type``, ``seq`` and a
``payload`` holding ``role``, ``message_id`` (or ``id``), ``text`` /
``content`` / ``display_text`` and a ``transcript``. Extra fields the
live probe showed (``agent_id``, ``chat_context``) are ignored. Text
follows the vendored precedence: ``display_text``, then the message's
own transcript row, then ``content`` (see ``muse_turn._final_text``);
user messages use ``text`` / ``content`` / ``display_text`` in order.
Ids are bare (the canonical rows' ``assistant-msg-`` prefix stripped).

Open questions, recorded not guessed (see RESEARCH.md §1.1):

- Which chat: the probe got ``channel: "all"``, so the call may return
  events from every chat. Events may carry a ``session_id`` (the turn
  tracker reads one); when they do it is returned per message and the
  caller can filter. When they don't, no filtering is possible and the
  caller must say so.
- Order: the ESP32 client asks ``limit=1`` for the latest message, so
  the window holds the most recent events; whether the list itself is
  oldest- or newest-first is unconfirmed. When every event carries a
  numeric ``seq`` the messages are sorted by it, oldest first;
  otherwise the daemon's order is kept as-is.
- Timestamps: no timestamp field is known in these events. ``ts`` is
  whatever timestamp-like string an event carries (``timestamp``,
  ``ts``, ``created_at``, ``time``), else "".
"""

from __future__ import annotations

import logging
from pathlib import Path

from muse_windows_harness import chat, state
from muse_windows_harness._vendor.muse_turn import _bare_message_id, _final_text

log = logging.getLogger(__name__)

CHAT_HISTORY_PATH = "/chat/history"
DEFAULT_LIMIT = 20
MAX_LIMIT = 100

_TS_KEYS = ("timestamp", "ts", "created_at", "time")
_MUSE_EVENTS = ("message.assistant", "delta.message_done", "delta.text_append")


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _user_text(payload: dict) -> str | None:
    """A user message's text: ``text``, then ``content``, then ``display_text``."""
    for key in ("text", "content", "display_text"):
        text = _str(payload.get(key))
        if text is not None:
            return text
    return None


def _event_message(event: object) -> dict | None:
    """One chat event as a plain message, or None when it says nothing showable."""
    if not isinstance(event, dict):
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    role = payload.get("role")
    if role == "user":
        text = _user_text(payload)
        mapped_role = "user"
    elif role == "assistant":
        text = None  # resolved below, needs the message id
        mapped_role = "muse"
    else:
        # No role: infer from the event name, the way the ESP32 parser
        # treats final/delta events as assistant rows.
        name = event.get("event") or event.get("event_name")
        if name in _MUSE_EVENTS:
            mapped_role = "muse"
            text = None
        elif name == "message.user":
            mapped_role = "user"
            text = _user_text(payload)
        else:
            return None
    message_id = (
        payload.get("message_id")
        or event.get("message_id")
        or payload.get("id")
        or event.get("id")
    )
    bare_id = _bare_message_id(message_id) if isinstance(message_id, str) else None
    if mapped_role == "muse":
        text = _final_text(payload, message_id if isinstance(message_id, str) else "")
    if not isinstance(text, str) or not text:
        return None
    seq = event.get("seq")
    seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else None
    if bare_id is None:
        # No id to de-duplicate or merge by: only a sequence number can
        # still name the message stably.
        if seq is None:
            return None
        bare_id = f"vm:{seq}"
    ts = ""
    for key in _TS_KEYS:
        found = _str(event.get(key)) or _str(payload.get(key))
        if found is not None:
            ts = found
            break
    session_id = payload.get("session_id") or event.get("session_id")
    return {
        "id": bare_id,
        "role": mapped_role,
        "text": text,
        "ts": ts,
        "session_id": session_id if isinstance(session_id, str) else None,
        "_seq": seq,
    }


def extract_messages(response: object) -> tuple[list[dict], str | None]:
    """Plain messages out of a ``/chat/history`` reply, oldest first.

    Accepts the ``{"ok", "result": {"channel", "chat_events": [...]}}``
    shape the live probe saw, or a bare ``{"chat_events": [...]}``.
    Returns ``(messages, channel)``; ``messages`` carry ``id``,
    ``role``, ``text``, ``ts`` and ``session_id`` (None when the event
    names none). A repeated id keeps its last occurrence, so a final
    event's text wins over its deltas.
    """
    events: list[object] = []
    channel: str | None = None
    if isinstance(response, dict):
        result = response.get("result")
        if isinstance(result, dict):
            channel = _str(result.get("channel"))
            if isinstance(result.get("chat_events"), list):
                events = result["chat_events"]
        if not events and isinstance(response.get("chat_events"), list):
            events = response["chat_events"]
    by_id: dict[str, dict] = {}
    order: list[str] = []
    for event in events:
        message = _event_message(event)
        if message is None:
            continue
        seq = message.pop("_seq")
        if message["id"] not in by_id:
            order.append(message["id"])
        # Keep the last occurrence, with its sequence number.
        by_id[message["id"]] = {**message, "_seq": seq}
    messages = [by_id[message_id] for message_id in order]
    if messages and all(m["_seq"] is not None for m in messages):
        messages.sort(key=lambda m: m["_seq"])
    for message in messages:
        del message["_seq"]
    return messages, channel


def _history_headers(session):
    """The headers the history request sends, if the session can make them."""
    make = getattr(session, "_http_headers", None)
    if make is None:
        return None
    return make([])


async def fetch_vm_history(
    directory: Path | None = None,
    limit: int = DEFAULT_LIMIT,
    *,
    connection=None,
):
    """Fetch the VM's chat history on a non-registering connection.

    With no ``connection`` given, one is opened here
    (``register_device=False``) and closed afterwards, the same pattern
    as the session probes; tests may pass an open ``ChatConnection``
    (or an async context manager yielding one). Returns
    ``{"messages", "channel", "status"}``. A non-200 reply raises
    :class:`~muse_windows_harness.chat.ChatError`.
    """
    directory = directory or state.state_dir()
    limit = max(1, min(int(limit), MAX_LIMIT))
    path = f"{CHAT_HISTORY_PATH}?limit={limit}"
    if connection is None:
        pairing = chat.load_pairing(directory)
        async with await chat.ChatConnection.open(
            pairing, directory, register_device=False
        ) as conn:
            return await _fetch_on(conn.session, path)
    if hasattr(connection, "__aenter__"):
        async with connection as conn:
            return await _fetch_on(conn.session, path)
    return await _fetch_on(connection.session, path)


async def _fetch_on(session, path: str) -> dict:
    reply = await session.request(
        "GET", path, b"", headers=_history_headers(session)
    )
    if not isinstance(reply, dict):
        raise chat.ChatError("the VM answered the history request unexpectedly")
    status = reply.get("status")
    if not reply.get("ok") or status != 200:
        raise chat.ChatError(
            f"the VM refused the history request (HTTP {status})"
        )
    messages, channel = extract_messages(reply.get("response"))
    log.info("VM history: %d messages (channel %s)", len(messages), channel)
    return {"messages": messages, "channel": channel, "status": status}
