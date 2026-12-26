"""The activity log: what Muse invoked on this PC, and what came back.

Every command the harness runs for Muse (see ``service.build_session``)
is recorded here: an in-memory ring buffer (the last 500 entries) plus a
JSONL file in the state directory (``activity.jsonl``), so the list
survives a restart of the API server. The desktop app reads it through
``GET /api/activity``.

Only a short summary of the result is stored — never a file's contents
or a command's full output.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from muse_windows_harness import state

log = logging.getLogger(__name__)

ACTIVITY_FILE = "activity.jsonl"
MAX_ENTRIES = 500


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def summarize_result(result: dict) -> str:
    """One short line for a command result: the error, or what it did."""
    if not isinstance(result, dict) or not result.get("ok"):
        error = result.get("error") if isinstance(result, dict) else None
        return str(error) if error else "failed"
    payload = result.get("payload")
    if not isinstance(payload, dict):
        return "ok"
    if "exit_code" in payload:
        return f"exit {payload['exit_code']}"
    if isinstance(payload.get("content"), str):
        return f"read {len(payload['content'])} chars"
    if isinstance(payload.get("bytes"), int):
        return f"wrote {payload['bytes']} bytes"
    if isinstance(payload.get("results"), list):
        return f"{len(payload['results'])} matches"
    if isinstance(payload.get("entries"), list):
        return f"{len(payload['entries'])} entries"
    return "ok"


class ActivityLog:
    """Thread-safe ring buffer of invoke records, persisted as JSONL."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or state.state_dir()
        self._lock = threading.Lock()
        self._entries: deque[dict] = deque(maxlen=MAX_ENTRIES)
        self._load()

    def _load(self) -> None:
        try:
            lines = (self.directory / ACTIVITY_FILE).read_text(
                encoding="utf-8"
            ).splitlines()
        except OSError:
            return
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("command"):
                self._entries.append(entry)

    def record(self, command: str, result: dict, *, ts: str | None = None) -> dict:
        """Record one invoke; returns the stored entry."""
        entry = {
            "ts": ts or _utc_now(),
            "command": command,
            "result": summarize_result(result),
            "ok": bool(result.get("ok")) if isinstance(result, dict) else False,
        }
        with self._lock:
            self._entries.append(entry)
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                with open(
                    self.directory / ACTIVITY_FILE, "a", encoding="utf-8"
                ) as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                log.warning("activity log could not be written")
        return entry

    def entries(self) -> list[dict]:
        """All kept entries, oldest first."""
        with self._lock:
            return list(self._entries)
