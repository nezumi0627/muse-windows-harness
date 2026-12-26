"""Chat history kept locally for the API.

``POST /api/chat`` sends a message and ``GET /api/messages`` returns the
messages of a session: the user's own sends plus Muse's replies, which a
background subscriber (see ``api.ChatBridge``) collects from
``/chat/subscribe``. History is an in-memory per-session list (the last
500 messages each) plus a JSONL file in the state directory
(``chat-history.jsonl``), so it survives a restart of the API server.

Limits, stated plainly: this is the history the harness itself saw. A
reply only lands here while the API server runs with a live connection;
messages sent from anywhere else (the Muse app, ``muse-win-harness
chat``) are not in it, and a reply still streaming when the server stops
may be missing. ``since`` accepts either an ISO-8601 timestamp or a
message id.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from muse_windows_harness import state

log = logging.getLogger(__name__)

HISTORY_FILE = "chat-history.jsonl"
MAX_MESSAGES_PER_SESSION = 500


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_since(since: str) -> datetime | None:
    """An ISO-8601 timestamp, or None when ``since`` is not one."""
    try:
        moment = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


class ChatHistory:
    """Thread-safe per-session message lists, persisted as JSONL."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or state.state_dir()
        self._lock = threading.Lock()
        self._sessions: dict[str, deque[dict]] = {}
        self._load()

    def _load(self) -> None:
        try:
            lines = (self.directory / HISTORY_FILE).read_text(
                encoding="utf-8"
            ).splitlines()
        except OSError:
            return
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            session_id = message.get("session_id")
            if not isinstance(session_id, str) or not message.get("id"):
                continue
            stored = {
                "id": message["id"],
                "role": message.get("role"),
                "text": message.get("text"),
                "ts": message.get("ts"),
            }
            self._sessions.setdefault(
                session_id, deque(maxlen=MAX_MESSAGES_PER_SESSION)
            ).append(stored)

    def add(
        self,
        session_id: str,
        role: str,
        text: str,
        *,
        message_id: str | None = None,
        ts: str | None = None,
    ) -> dict:
        """Store one message; a repeated ``message_id`` is stored once."""
        message_id = message_id or uuid.uuid4().hex
        record = {
            "id": message_id,
            "role": role,
            "text": text,
            "ts": ts or _utc_now(),
        }
        with self._lock:
            session = self._sessions.setdefault(
                session_id, deque(maxlen=MAX_MESSAGES_PER_SESSION)
            )
            if any(m["id"] == message_id for m in session):
                return record
            session.append(record)
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                with open(
                    self.directory / HISTORY_FILE, "a", encoding="utf-8"
                ) as fh:
                    fh.write(
                        json.dumps(
                            {"session_id": session_id, **record},
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            except OSError:
                log.warning("chat history could not be written")
        return record

    def messages(self, session_id: str, *, since: str | None = None) -> list[dict]:
        """The session's messages, oldest first, after ``since`` if given."""
        with self._lock:
            stored = list(self._sessions.get(session_id, ()))
        if not since:
            return stored
        moment = _parse_since(since)
        if moment is not None:
            return [m for m in stored if _parse_since(m["ts"]) and _parse_since(m["ts"]) > moment]
        for index, message in enumerate(stored):
            if message["id"] == since:
                return stored[index + 1 :]
        return stored
