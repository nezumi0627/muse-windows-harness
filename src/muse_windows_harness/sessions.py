"""Local session registry and read-only session probes (v0.5.0).

Two jobs live here, kept apart so the registry works without any VM:

- :class:`SessionRegistry`: the local list of chats (sessions) shown by
  ``GET /api/sessions`` and ``muse-win-harness sessions list``. It merges
  three sources: ``main`` (the main chat, id ``"main"``), ``local``
  (sessions seen in ``chat-history.jsonl`` plus ones registered with
  ``POST /api/sessions``), and ``remote`` (the ``api/session/list``
  result cached by a successful probe). Titles and the remote cache live
  in ``sessions.json`` in the state directory.
- The ``api/session/list`` probes from RESEARCH.md §1.1:
  :func:`run_probes` runs the four read-only probes over one
  :class:`~muse_windows_harness._vendor.link_client.LinkSession`
  (opened with ``register_device=False`` by :func:`probe_sessions`, so a
  probe never takes over ``serve``'s device registration) and
  :func:`session_exists` checks one side chat with the vendored
  ``open_side_chat`` (``POST /chat/subscribe``: 200 = exists, 404 = not).

Nothing here sends a chat message. ``sessions.json`` missing or broken
is treated as empty, and a save failure never stops the caller: the
registry just keeps working in memory.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from muse_windows_harness import history, state

log = logging.getLogger(__name__)

SESSIONS_FILE = "sessions.json"
MAIN_SESSION_ID = "main"
MAIN_TITLE = "メイン"
UNTITLED = "タイトルなし"
NEW_CHAT_TITLE = "新しいチャット"
TITLE_LEN = 40
SUMMARY_LEN = 200

# (method, path, body) of the RESEARCH.md §1.1 probes, in order. The
# third probe only runs when a known session id is given.
SESSION_LIST_PATH = "/api/session/list"
CHAT_HISTORY_PATH = "/chat/history?limit=20"


def probe_plan(session_id: str | None = None) -> list[tuple[str, str, bytes]]:
    """The four §1.1 probes, in the order RESEARCH.md tries them."""
    plan = [
        ("GET", SESSION_LIST_PATH, b""),
        ("POST", SESSION_LIST_PATH, b"{}"),
    ]
    if session_id:
        plan.append(("GET", f"{SESSION_LIST_PATH}/{session_id}", b""))
    plan.append(("GET", CHAT_HISTORY_PATH, b""))
    return plan


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _title_from_text(text: str) -> str:
    """A session title: the first user message, whitespace collapsed."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= TITLE_LEN:
        return collapsed
    return collapsed[:TITLE_LEN] + "…"


# -- probe result summaries ----------------------------------------------

def summarize_response(response: object) -> dict:
    """A small summary of one probe reply (never the whole body).

    An array reports its length and the key names of its elements; anything
    else reports its shape and the first 200 characters.
    """
    if isinstance(response, list):
        keys: set[str] = set()
        for item in response:
            if isinstance(item, dict):
                keys.update(str(key) for key in item.keys())
        return {
            "kind": "array",
            "count": len(response),
            "item_keys": sorted(keys),
        }
    if isinstance(response, dict):
        return {
            "kind": "object",
            "keys": sorted(str(key) for key in response.keys()),
            "preview": json.dumps(response, ensure_ascii=False)[:SUMMARY_LEN],
        }
    if isinstance(response, str):
        return {"kind": "text", "preview": response[:SUMMARY_LEN]}
    if response is None:
        return {"kind": "empty", "preview": ""}
    return {"kind": type(response).__name__, "preview": str(response)[:SUMMARY_LEN]}


def extract_remote_sessions(response: object) -> list[dict] | None:
    """Session rows out of a probe reply, or None when it has none.

    Accepts a bare array, or a dict carrying one under ``result``,
    ``sessions``, ``data`` or ``items``. A row needs an ``id`` (or
    ``session_id``); anything else is dropped.
    """
    candidates: list[object] = []
    if isinstance(response, list):
        candidates.append(response)
    elif isinstance(response, dict):
        for key in ("result", "sessions", "data", "items"):
            value = response.get(key)
            if isinstance(value, list):
                candidates.append(value)
        if not candidates:
            for value in response.values():
                if isinstance(value, list):
                    candidates.append(value)
    for candidate in candidates:
        rows: list[dict] = []
        usable = False
        for item in candidate:  # type: ignore[union-attr]
            if not isinstance(item, dict):
                continue
            session_id = item.get("id") or item.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                continue
            usable = True
            count = item.get("message_count", item.get("count", 0))
            rows.append(
                {
                    "id": session_id,
                    "title": item.get("title") or item.get("name") or "",
                    "source": "remote",
                    "message_count": count if isinstance(count, int) else 0,
                    "last_ts": item.get("updated_at")
                    or item.get("last_ts")
                    or item.get("created_at"),
                }
            )
        if usable:
            return rows
    return None


def _probe_headers(session, body: bytes):
    """The headers the RESEARCH.md probes send, if the session can make them."""
    make = getattr(session, "_http_headers", None)
    if make is None:
        return None
    try:
        from muse_windows_harness._vendor.noise import Header
    except ImportError:
        return make()
    extra = [Header("Content-Type", "application/json")] if body else []
    return make(extra)


async def run_probes(session, session_id: str | None = None):
    """Run the §1.1 probes on an open session.

    Returns ``(probes, remote_sessions)``: one probe record per probe
    (``method``, ``path``, ``status``, ``ok``, ``summary`` and, on a
    transport failure, ``error``), and the remote session rows when any
    probe returned a session array, else None. A failed probe is a
    record, never an exception; sending never happens here.
    """
    probes: list[dict] = []
    remote: list[dict] | None = None
    for method, path, body in probe_plan(session_id):
        try:
            reply = await session.request(
                method, path, body, headers=_probe_headers(session, body)
            )
        except Exception as exc:  # noqa: BLE001 - probe: report and continue
            probes.append(
                {
                    "method": method,
                    "path": path,
                    "status": None,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"[:SUMMARY_LEN],
                    "summary": None,
                }
            )
            continue
        if not isinstance(reply, dict):
            probes.append(
                {
                    "method": method,
                    "path": path,
                    "status": None,
                    "ok": False,
                    "error": "unexpected reply shape",
                    "summary": None,
                }
            )
            continue
        status = reply.get("status")
        ok = bool(reply.get("ok"))
        response = reply.get("response")
        probes.append(
            {
                "method": method,
                "path": path,
                "status": status if isinstance(status, int) else None,
                "ok": ok,
                "summary": summarize_response(response),
            }
        )
        if remote is None and ok:
            remote = extract_remote_sessions(response)
    return probes, remote


async def session_exists(session, session_id: str) -> bool:
    """Whether Muse has a side chat with this id (``open_side_chat``).

    200 = exists, 404 = not; any other failure is raised, not guessed.
    """
    try:
        found = await session.open_side_chat(session_id)
    except Exception as exc:  # noqa: BLE001 - 404 is the "not exists" answer
        if getattr(exc, "status", None) == 404:
            return False
        raise
    return bool(getattr(found, "exists", False))


# -- the local registry ---------------------------------------------------

class SessionRegistry:
    """The session list, merged from main / local history / remote cache.

    ``sessions.json`` holds ``{"local": {id: {"title", "created_at"}},
    "remote": [{id, title, source, message_count, last_ts}],
    "remote_cached_at": iso}``. A missing or broken file loads as empty;
    a save failure is logged and ignored.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or state.state_dir()
        self._data = self._load()

    # -- persistence ---------------------------------------------------

    def _load(self) -> dict:
        empty = {"local": {}, "remote": [], "remote_cached_at": None}
        try:
            raw = (self.directory / SESSIONS_FILE).read_text(encoding="utf-8")
        except OSError:
            return empty
        try:
            data = json.loads(raw)
        except ValueError:
            log.warning("sessions file %s is broken; treating it as empty", SESSIONS_FILE)
            return empty
        if not isinstance(data, dict):
            return empty
        local: dict[str, dict] = {}
        saved_local = data.get("local")
        if isinstance(saved_local, dict):
            for session_id, entry in saved_local.items():
                if not isinstance(session_id, str):
                    continue
                if isinstance(entry, str):
                    local[session_id] = {"title": entry, "created_at": None}
                elif isinstance(entry, dict) and isinstance(entry.get("title"), str):
                    local[session_id] = {
                        "title": entry["title"],
                        "created_at": entry.get("created_at"),
                    }
        remote: list[dict] = []
        saved_remote = data.get("remote")
        if isinstance(saved_remote, list):
            for item in saved_remote:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    remote.append(
                        {
                            "id": item["id"],
                            "title": item.get("title") or "",
                            "source": "remote",
                            "message_count": item.get("message_count") or 0,
                            "last_ts": item.get("last_ts"),
                        }
                    )
        cached_at = data.get("remote_cached_at")
        return {
            "local": local,
            "remote": remote,
            "remote_cached_at": cached_at if isinstance(cached_at, str) else None,
        }

    def _save(self) -> None:
        try:
            state.save_json(SESSIONS_FILE, self._data, self.directory)
        except OSError:
            log.warning("sessions file %s could not be saved", SESSIONS_FILE)

    # -- local history scan ----------------------------------------------

    def _scan_history(self) -> dict[str, dict]:
        """Per-session counts, last times and first user text from the JSONL."""
        found: dict[str, dict] = {}
        try:
            lines = (self.directory / history.HISTORY_FILE).read_text(
                encoding="utf-8"
            ).splitlines()
        except OSError:
            return found
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            session_id = message.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                continue
            entry = found.setdefault(
                session_id,
                {"message_count": 0, "last_ts": None, "first_user_text": None},
            )
            entry["message_count"] += 1
            ts = message.get("ts")
            if isinstance(ts, str) and ts and (
                entry["last_ts"] is None or ts > entry["last_ts"]
            ):
                entry["last_ts"] = ts
            if (
                entry["first_user_text"] is None
                and message.get("role") == "user"
                and isinstance(message.get("text"), str)
                and message["text"].strip()
            ):
                entry["first_user_text"] = message["text"]
        return found

    # -- the merged list -------------------------------------------------

    def list(self) -> list[dict]:
        """Sessions: main first, the rest newest-first by last activity."""
        scanned = self._scan_history()
        local_titles = self._data["local"]
        entries: dict[str, dict] = {}

        def title_for(session_id: str, info: dict | None) -> str:
            override = local_titles.get(session_id)
            if override is not None:
                return override["title"]
            first_text = info.get("first_user_text") if info else None
            if first_text:
                return _title_from_text(first_text)
            return UNTITLED

        main_info = scanned.get(MAIN_SESSION_ID)
        entries[MAIN_SESSION_ID] = {
            "id": MAIN_SESSION_ID,
            "title": local_titles[MAIN_SESSION_ID]["title"]
            if MAIN_SESSION_ID in local_titles
            else (
                _title_from_text(main_info["first_user_text"])
                if main_info and main_info.get("first_user_text")
                else MAIN_TITLE
            ),
            "source": "main",
            "message_count": main_info["message_count"] if main_info else 0,
            "last_ts": main_info["last_ts"] if main_info else None,
        }
        for session_id, info in scanned.items():
            if session_id == MAIN_SESSION_ID:
                continue
            entries[session_id] = {
                "id": session_id,
                "title": title_for(session_id, info),
                "source": "local",
                "message_count": info["message_count"],
                "last_ts": info["last_ts"],
            }
        for session_id, entry in local_titles.items():
            if session_id in entries:
                entries[session_id]["title"] = entry["title"]
                continue
            entries[session_id] = {
                "id": session_id,
                "title": entry["title"],
                "source": "local",
                "message_count": 0,
                "last_ts": entry.get("created_at"),
            }
        for item in self._data["remote"]:
            if item["id"] in entries:
                continue
            entries[item["id"]] = {
                "id": item["id"],
                "title": item.get("title") or UNTITLED,
                "source": "remote",
                "message_count": item.get("message_count") or 0,
                "last_ts": item.get("last_ts"),
            }
        rest = [entry for key, entry in entries.items() if key != MAIN_SESSION_ID]
        rest.sort(key=lambda entry: entry["last_ts"] or "", reverse=True)
        return [entries[MAIN_SESSION_ID], *rest]

    # -- mutations ---------------------------------------------------------

    def create(self, title: str | None = None) -> dict:
        """Register a new local session id (the SDK creates it on first send)."""
        session_id = str(uuid.uuid4())
        clean = title.strip() if isinstance(title, str) else ""
        self._data["local"][session_id] = {
            "title": clean or NEW_CHAT_TITLE,
            "created_at": _utc_now(),
        }
        self._save()
        return {"id": session_id, "title": clean or NEW_CHAT_TITLE, "source": "local"}

    def rename(self, session_id: str, title: str) -> dict:
        """Change only the local title; the VM side is never renamed."""
        clean = title.strip() if isinstance(title, str) else ""
        if not clean:
            raise ValueError("title is required")
        entry = self._data["local"].setdefault(
            session_id, {"title": clean, "created_at": _utc_now()}
        )
        entry["title"] = clean
        self._save()
        return {"id": session_id, "title": clean}

    def cache_remote(self, remote_sessions: list[dict]) -> None:
        """Store a probe's remote rows for the list; overwrites the old cache."""
        self._data["remote"] = [
            {
                "id": row["id"],
                "title": row.get("title") or "",
                "source": "remote",
                "message_count": row.get("message_count") or 0,
                "last_ts": row.get("last_ts"),
            }
            for row in remote_sessions
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        ]
        self._data["remote_cached_at"] = _utc_now()
        self._save()


# -- probe / exists with a real connection ----------------------------------

async def probe_sessions(
    directory: Path | None = None,
    session_id: str | None = None,
    *,
    connection=None,
):
    """Run the §1.1 probes and cache any remote sessions found.

    With no ``connection`` given, a non-registering connection is opened
    here (``register_device=False``) and closed afterwards. Tests may pass
    an open ``ChatConnection`` (or an async context manager yielding one).
    Returns ``{"probes", "remote_sessions", "cached"}``.
    """
    directory = directory or state.state_dir()
    if connection is None:
        from muse_windows_harness import chat

        pairing = chat.load_pairing(directory)
        async with await chat.ChatConnection.open(
            pairing, directory, register_device=False
        ) as conn:
            probes, remote = await run_probes(conn.session, session_id)
    elif hasattr(connection, "__aenter__"):
        async with connection as conn:
            probes, remote = await run_probes(conn.session, session_id)
    else:
        probes, remote = await run_probes(connection.session, session_id)
    cached = False
    if remote:
        SessionRegistry(directory).cache_remote(remote)
        cached = True
    return {"probes": probes, "remote_sessions": remote, "cached": cached}


async def check_session_exists(
    directory: Path | None = None,
    session_id: str = "",
    *,
    connection=None,
) -> bool:
    """Whether Muse has a side chat with this id, on a non-registering connection."""
    directory = directory or state.state_dir()
    if connection is None:
        from muse_windows_harness import chat

        pairing = chat.load_pairing(directory)
        async with await chat.ChatConnection.open(
            pairing, directory, register_device=False
        ) as conn:
            return await session_exists(conn.session, session_id)
    if hasattr(connection, "__aenter__"):
        async with connection as conn:
            return await session_exists(conn.session, session_id)
    return await session_exists(connection.session, session_id)
