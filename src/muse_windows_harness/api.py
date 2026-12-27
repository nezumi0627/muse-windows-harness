"""The local HTTP API for the desktop app (``muse-win-harness api``).

A small stdlib-only server (``http.server``) bound to 127.0.0.1, guarded
by a token in ``api-token.txt`` in the state directory (sent as
``X-Harness-Token``). It reuses the existing chat and service layers
instead of reimplementing them:

- ``POST /api/chat`` sends through :func:`chat.send_only` on one
  persistent :class:`chat.ChatConnection` (``ChatBridge``), and a
  background subscriber per session collects Muse's replies from
  ``/chat/subscribe`` into :class:`history.ChatHistory`.
- ``POST /api/serve/start|stop`` runs the harness service in a thread
  (``ServeManager``); the YOLO flag is shared, so ``POST /api/yolo``
  flips the mode of a running service from the next invoke on.
- ``GET /api/activity`` reads :class:`activity.ActivityLog`, which the
  service fills from ``service.build_session``.

Contract (the desktop app is built against it; change it only with a
version bump and a note in the README):

- Base ``http://127.0.0.1:8765``; every request needs
  ``X-Harness-Token: <token>`` (missing or wrong: 401).
- ``GET /api/health`` -> ``{"ok": true}``
- ``GET /api/status`` -> ``{"paired", "vm_connected", "serve_running",
  "yolo", "version"}``
- ``POST /api/chat`` ``{"message", "session"?}`` ->
  ``{"message_id", "session_id"}``
- ``GET /api/messages?session=<id>&since=<ts|id>`` ->
  ``{"messages": [{"id", "role", "text", "ts"}]}``
- ``GET /api/vm-history?limit=<n>`` -> ``{"messages", "channel",
  "status"}``: the VM's own chat history (``GET /chat/history`` on
  the daemon; see ``vm_history``). Messages carry ``id``, ``role``,
  ``text``, ``ts`` and ``session_id`` (null when the event names
  none). This is what the desktop shows on open; ``/api/messages``
  stays the live stream of what this API saw.
- ``POST /api/serve/start`` ``{"yolo"?}`` ->
  ``{"serve_running": true, "yolo"}``
- ``POST /api/serve/stop`` -> ``{"serve_running": false}``
- ``POST /api/yolo`` ``{"enabled"}`` -> ``{"yolo"}``
- ``GET /api/activity`` ->
  ``{"entries": [{"ts", "command", "result", "ok"}]}``
- ``GET /api/sessions`` ->
  ``{"sessions": [{"id", "title", "source", "message_count", "last_ts"}]}``
  (``source`` is ``main`` / ``local`` / ``remote``; see ``sessions``)
- ``POST /api/sessions`` ``{"title"?}`` ->
  ``{"id", "title", "source": "local"}`` (registers a local id; the SDK
  creates the chat itself on the first send to it)
- ``POST /api/sessions/{id}/rename`` ``{"title"}`` -> ``{"id", "title"}``
  (local title only; the VM side is never renamed)
- ``GET /api/sessions/{id}/exists`` -> ``{"id", "exists": bool}``
  (``open_side_chat`` on a non-registering connection)
- ``POST /api/sessions/probe`` ``{"session_id"?}`` ->
  ``{"probes", "remote_sessions", "cached"}`` (the RESEARCH.md §1.1
  read-only probes, on a non-registering connection; a session array in
  any reply is cached as the remote source)

Known limits: message history only holds what this API server itself
sent and received while running (see ``history``) — the VM's own
history is available separately as ``GET /api/vm-history`` (see
``vm_history``); ``vm_connected`` only says a connection is open, not
that the VM is reachable right now.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

from muse_windows_harness import (
    __version__,
    activity,
    chat,
    history,
    service,
    sessions,
    state,
    vm_history,
)
from muse_windows_harness._vendor.link_client import RequestRejected

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765
BIND_HOST = "127.0.0.1"
MAIN_SESSION = "main"
SUBSCRIBE_RETRY_S = 2.0
# The bridge's budget for one send_only call: the subscribe-open wait
# (SUBSCRIBE_OPEN_TIMEOUT_S, 30s) plus the send itself (60s), with room
# for the subscription cleanup.
SEND_TIMEOUT_S = 100


# -- chat bridge ----------------------------------------------------------

def _reply_text(event: dict) -> tuple[str | None, str | None]:
    """(message_id, text) of a finished Muse reply event, else (None, None)."""
    if event.get("event") not in ("delta.message_done", "message.assistant"):
        return None, None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None, None
    message_id = payload.get("message_id") or event.get("message_id") or payload.get("id")
    text = payload.get("display_text") or payload.get("text")
    if not isinstance(text, str) or not text:
        content = payload.get("content")
        if isinstance(content, list):
            parts = [
                item["text"]
                for item in content
                if isinstance(item, dict)
                and item.get("type") == "text"
                and isinstance(item.get("text"), str)
                and item["text"]
            ]
            text = "\n".join(parts) if parts else None
    if not isinstance(text, str) or not text:
        return None, None
    return (message_id if isinstance(message_id, str) else None, text)


class ChatBridge:
    """One persistent ChatConnection, shared by the API's chat endpoints.

    The connection lives on its own asyncio loop in a thread: the HTTP
    handlers (other threads) reach it through
    ``asyncio.run_coroutine_threadsafe``. A subscriber task per session
    follows ``/chat/subscribe`` and stores Muse's finished replies in
    the history; a stream that ends (or a fresh side chat's 404) is
    retried after a short pause while the bridge runs.
    """

    def __init__(
        self,
        directory: Path | None = None,
        connection_factory: Callable[[], "chat.ChatConnection"] | None = None,
        chat_history: history.ChatHistory | None = None,
    ) -> None:
        self.directory = directory or state.state_dir()
        self._factory = connection_factory
        self.history = chat_history or history.ChatHistory(self.directory)
        self._lock = threading.RLock()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._conn: chat.ChatConnection | None = None
        self._subscribers: dict[str, asyncio.Future] = {}
        self._stop_requested = threading.Event()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_requested.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="harness-chat-bridge", daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + 5
        while self._loop is None and time.monotonic() < deadline:
            time.sleep(0.01)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_forever()
        finally:
            loop.close()
            self._loop = None

    def stop(self) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            self._stop_requested.set()
            loop = self._loop
            if loop is not None and not loop.is_closed():
                futures = []
                for future in list(self._subscribers.values()):
                    future.cancel()
                    futures.append(future)
                if futures:
                    # Let the cancelled subscribers finish before the loop
                    # stops, or the loop closes under their feet.
                    concurrent.futures.wait(futures, timeout=5)
                if self._conn is not None:
                    conn, self._conn = self._conn, None
                    try:
                        done = asyncio.run_coroutine_threadsafe(conn.close(), loop)
                        done.result(timeout=10)
                    except (RuntimeError, concurrent.futures.TimeoutError):
                        pass
                if not loop.is_closed():
                    loop.call_soon_threadsafe(loop.stop)
            if self._thread is not None:
                self._thread.join(timeout=10)
                self._thread = None

    @property
    def connected(self) -> bool:
        return self._conn is not None

    def _run(self, coro, timeout: float):
        loop = self._loop
        if loop is None:
            raise chat.ChatError("the chat bridge is not running")
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

    async def _default_factory(self) -> chat.ChatConnection:
        pairing = chat.load_pairing(self.directory)
        return await chat.ChatConnection.open(pairing, self.directory)

    def ensure_connection(self, *, timeout: float = 60) -> chat.ChatConnection:
        """The open connection, connecting first when there is none."""
        with self._lock:
            if self._conn is not None:
                return self._conn
            factory = self._factory or self._default_factory
            self._conn = self._run(factory(), timeout)
            return self._conn

    def send(self, message: str, session_id: str | None = None) -> dict:
        """Send a message; returns ``{"message_id", "session_id"}``."""
        session_key = session_id or MAIN_SESSION
        # "main" is the harness's local alias for the main chat. The VM
        # takes no session_id for the main chat; forwarding the literal
        # string "main" would target a side chat with that id (and the VM
        # rejects it), so translate it to None here. History and the
        # subscriber still use the local "main" key.
        vm_session = None if session_key == MAIN_SESSION else session_id
        with self._lock:
            conn = self.ensure_connection()
            try:
                ack = self._run(
                    conn.send_only(message, vm_session), SEND_TIMEOUT_S
                )
            except Exception:
                self._drop_connection()
                raise
        message_id = ack.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            raise chat.ChatError(
                "Muse accepted the message without an acknowledgement"
            )
        ack_session = ack.get("session_id")
        session_key = (
            ack_session
            if isinstance(ack_session, str) and ack_session
            else session_key
        )
        self.history.add(
            session_key, "user", message, message_id=message_id
        )
        self.ensure_subscriber(session_key)
        return {"message_id": message_id, "session_id": session_key}

    def _drop_connection(self) -> None:
        conn, self._conn = self._conn, None
        loop = self._loop
        if conn is not None and loop is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(conn.close(), loop)
            except RuntimeError:
                pass

    def ensure_subscriber(self, session_id: str) -> None:
        """Start (or keep) the reply subscriber for a session."""
        loop = self._loop
        if loop is None:
            return
        future = self._subscribers.get(session_id)
        if future is not None and not future.done():
            return
        self._subscribers[session_id] = asyncio.run_coroutine_threadsafe(
            self._subscriber(session_id), loop
        )

    async def _subscriber(self, session_id: str) -> None:
        while not self._stop_requested.is_set():
            conn = self._conn
            if conn is None:
                await asyncio.sleep(SUBSCRIBE_RETRY_S)
                continue
            try:
                async for event in chat.iter_events(conn.session, session_id):
                    message_id, text = _reply_text(event)
                    if text is not None:
                        self.history.add(
                            session_id, "muse", text, message_id=message_id
                        )
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001 - subscriber must not die
                log.warning("chat subscription for %s failed: %s", session_id, exc)
            await asyncio.sleep(SUBSCRIBE_RETRY_S)


# -- serve manager --------------------------------------------------------

class ServeManager:
    """The harness service, run in a thread so the API can start/stop it."""

    def __init__(
        self,
        directory: Path | None = None,
        yolo_flag: service.YoloFlag | None = None,
        activity_log: activity.ActivityLog | None = None,
        *,
        start_wait_s: float = 2.0,
    ) -> None:
        self.directory = directory or state.state_dir()
        self.yolo_flag = yolo_flag if yolo_flag is not None else service.YoloFlag(False)
        self.activity_log = activity_log or activity.ActivityLog(self.directory)
        self._start_wait_s = start_wait_s
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._error: BaseException | None = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, *, yolo: bool | None = None) -> bool:
        """Start the service; True when it is (still) running afterwards.

        ``yolo`` sets the shared flag first when given. Raises the
        service's error when it fails fast (e.g. no pairing); a failure
        after the wait shows up as ``serve_running: false`` in /api/status.
        """
        if yolo is not None:
            self.yolo_flag.set(yolo)
        if self.is_running():
            return True
        self._error = None
        self._thread = threading.Thread(
            target=self._run, name="harness-service", daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + self._start_wait_s
        while time.monotonic() < deadline:
            if not self._thread.is_alive():
                break
            time.sleep(0.05)
        if not self._thread.is_alive() and self._error is not None:
            error, self._error = self._error, None
            raise error
        return self.is_running()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._runner())
        except BaseException as exc:  # noqa: BLE001 - reported to start()
            self._error = exc
        finally:
            loop.close()
            self._loop = None

    async def _runner(self) -> int:
        stop = asyncio.Event()
        self._stop_event = stop
        return await service.serve(
            yolo_flag=self.yolo_flag,
            activity_log=self.activity_log,
            credentials_dir=self.directory,
            stop=stop,
        )

    def stop(self) -> bool:
        """Stop the service; True when it was running."""
        if not self.is_running():
            return False
        loop, stop_event = self._loop, self._stop_event
        if loop is not None and stop_event is not None:
            loop.call_soon_threadsafe(stop_event.set)
        assert self._thread is not None
        self._thread.join(timeout=10)
        return True


# -- the API object ---------------------------------------------------------

class HarnessApi:
    """The state behind the local API: token, flags, bridge, service."""

    def __init__(
        self,
        *,
        directory: Path | None = None,
        token: str | None = None,
        connection_factory: Callable[[], "chat.ChatConnection"] | None = None,
        activity_log: activity.ActivityLog | None = None,
        chat_history: history.ChatHistory | None = None,
        serve_start_wait_s: float = 2.0,
        probe_connection=None,
    ) -> None:
        self.directory = directory or state.state_dir()
        self.token = token or state.get_or_create_api_token(self.directory)
        self.yolo_flag = service.YoloFlag(False)
        self.activity_log = activity_log or activity.ActivityLog(self.directory)
        self.chat_history = chat_history or history.ChatHistory(self.directory)
        self.bridge = ChatBridge(
            self.directory, connection_factory, self.chat_history
        )
        # An open ChatConnection (or async CM yielding one) for the
        # sessions probe/exists endpoints; None opens a real
        # non-registering connection per call. Tests inject a fake here.
        self._probe_connection = probe_connection
        self.serve_manager = ServeManager(
            self.directory,
            self.yolo_flag,
            self.activity_log,
            start_wait_s=serve_start_wait_s,
        )
        self._httpd: ThreadingHTTPServer | None = None
        self._stop_lock = threading.Lock()
        self._stopped = False

    def status(self) -> dict:
        pairing_state, _ = state.pairing_state(self.directory)
        return {
            "paired": pairing_state == state.VALID,
            "vm_connected": self.bridge.connected,
            "serve_running": self.serve_manager.is_running(),
            "yolo": self.yolo_flag.enabled,
            "version": __version__,
        }

    def list_sessions(self) -> dict:
        """The merged session list, freshly read each time."""
        return {"sessions": sessions.SessionRegistry(self.directory).list()}

    def create_session(self, title: str | None = None) -> dict:
        return sessions.SessionRegistry(self.directory).create(title)

    def rename_session(self, session_id: str, title: str) -> dict:
        return sessions.SessionRegistry(self.directory).rename(session_id, title)

    def probe_sessions(self, session_id: str | None = None) -> dict:
        """Run the §1.1 probes (blocking; the handler thread has no loop)."""
        return asyncio.run(
            sessions.probe_sessions(
                self.directory,
                session_id,
                connection=self._probe_connection,
            )
        )

    def check_session(self, session_id: str) -> dict:
        """Whether Muse has this side chat, on a non-registering connection."""
        exists = asyncio.run(
            sessions.check_session_exists(
                self.directory,
                session_id,
                connection=self._probe_connection,
            )
        )
        return {"id": session_id, "exists": exists}

    def vm_history(self, limit: int = vm_history.DEFAULT_LIMIT) -> dict:
        """The VM's own chat history (blocking; the handler thread has no loop)."""
        return asyncio.run(
            vm_history.fetch_vm_history(
                self.directory,
                limit,
                connection=self._probe_connection,
            )
        )

    def run(self, *, port: int = DEFAULT_PORT) -> None:
        """Serve the API in the foreground until Ctrl-C or :meth:`stop`."""
        self.bridge.start()
        server = ApiServer((BIND_HOST, port), ApiHandler, api=self)
        self._httpd = server
        log.info("local API listening on http://%s:%d", BIND_HOST, port)
        try:
            server.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        # Called both by the run thread's finally and by whoever asked
        # for the shutdown; only the first call does the work.
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            httpd, self._httpd = self._httpd, None
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            self.serve_manager.stop()
            self.bridge.stop()


class ApiServer(ThreadingHTTPServer):
    """An HTTP server that carries its HarnessApi."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, *, api: HarnessApi) -> None:
        self.api = api
        super().__init__(address, handler)


class _BadRequest(Exception):
    pass


class ApiHandler(BaseHTTPRequestHandler):
    """One API request: token auth, then a route."""

    protocol_version = "HTTP/1.1"
    server_version = "MuseHarness/" + __version__

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - stdlib name
        log.debug("%s - %s", self.address_string(), fmt % args)

    # -- plumbing ------------------------------------------------------

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise _BadRequest("invalid Content-Length") from None
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise _BadRequest("body must be JSON") from None
        if not isinstance(data, dict):
            raise _BadRequest("body must be a JSON object")
        return data

    def _authorized(self) -> bool:
        token = self.headers.get("X-Harness-Token")
        return bool(token) and hmac.compare_digest(token, self.server.api.token)

    # -- routes ----------------------------------------------------------

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        api = self.server.api
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            if method == "GET" and parsed.path == "/api/health":
                self._send_json(200, {"ok": True})
            elif method == "GET" and parsed.path == "/api/status":
                self._send_json(200, api.status())
            elif method == "GET" and parsed.path == "/api/messages":
                session_id = query.get("session", [MAIN_SESSION])[0]
                since = query.get("since", [None])[0]
                self._send_json(
                    200,
                    {"messages": api.chat_history.messages(session_id, since=since)},
                )
            elif method == "GET" and parsed.path == "/api/vm-history":
                raw_limit = query.get("limit", [None])[0]
                try:
                    limit = (
                        int(raw_limit)
                        if raw_limit is not None
                        else vm_history.DEFAULT_LIMIT
                    )
                except ValueError:
                    raise _BadRequest("limit must be a number") from None
                self._send_json(200, api.vm_history(limit))
            elif method == "GET" and parsed.path == "/api/activity":
                self._send_json(200, {"entries": api.activity_log.entries()})
            elif method == "GET" and parsed.path == "/api/sessions":
                self._send_json(200, api.list_sessions())
            elif method == "POST" and parsed.path == "/api/sessions":
                body = self._read_json()
                title = body.get("title")
                if title is not None and not isinstance(title, str):
                    raise _BadRequest("title must be a string")
                self._send_json(200, api.create_session(title))
            elif method == "POST" and parsed.path == "/api/sessions/probe":
                body = self._read_json()
                session_id = body.get("session_id")
                if session_id is not None and not isinstance(session_id, str):
                    raise _BadRequest("session_id must be a string")
                self._send_json(200, api.probe_sessions(session_id))
            elif method == "POST" and parsed.path.startswith("/api/sessions/") \
                    and parsed.path.endswith("/rename"):
                session_id = unquote(parsed.path[len("/api/sessions/"):-len("/rename")])
                if not session_id or "/" in session_id:
                    self._send_json(404, {"error": "not found"})
                    return
                body = self._read_json()
                title = body.get("title")
                if not isinstance(title, str) or not title.strip():
                    raise _BadRequest("title is required")
                try:
                    self._send_json(200, api.rename_session(session_id, title))
                except ValueError as exc:
                    raise _BadRequest(str(exc)) from None
            elif method == "GET" and parsed.path.startswith("/api/sessions/") \
                    and parsed.path.endswith("/exists"):
                session_id = unquote(parsed.path[len("/api/sessions/"):-len("/exists")])
                if not session_id or "/" in session_id:
                    self._send_json(404, {"error": "not found"})
                    return
                self._send_json(200, api.check_session(session_id))
            elif method == "POST" and parsed.path == "/api/chat":
                body = self._read_json()
                message = body.get("message")
                if not isinstance(message, str) or not message.strip():
                    raise _BadRequest("message is required")
                session_id = body.get("session")
                if session_id is not None and not isinstance(session_id, str):
                    raise _BadRequest("session must be a string")
                self._send_json(
                    200, api.bridge.send(message, session_id or None)
                )
            elif method == "POST" and parsed.path == "/api/serve/start":
                body = self._read_json()
                yolo = body.get("yolo")
                if yolo is not None and not isinstance(yolo, bool):
                    raise _BadRequest("yolo must be a boolean")
                api.serve_manager.start(yolo=yolo)
                self._send_json(
                    200,
                    {
                        "serve_running": True,
                        "yolo": api.yolo_flag.enabled,
                    },
                )
            elif method == "POST" and parsed.path == "/api/serve/stop":
                api.serve_manager.stop()
                self._send_json(200, {"serve_running": False})
            elif method == "POST" and parsed.path == "/api/yolo":
                body = self._read_json()
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    raise _BadRequest("enabled is required")
                api.yolo_flag.set(enabled)
                self._send_json(200, {"yolo": api.yolo_flag.enabled})
            else:
                self._send_json(404, {"error": "not found"})
        except _BadRequest as exc:
            self._send_json(400, {"error": str(exc)})
        except (chat.ChatError, RequestRejected) as exc:
            # A VM-side refusal (e.g. the send was rejected) is a
            # downstream failure, not an internal error.
            self._send_json(502, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - handler boundary
            log.warning("API %s %s failed: %s", method, parsed.path, exc)
            self._send_json(500, {"error": str(exc) or "internal error"})

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        self._dispatch("POST")


def run_api(
    *,
    directory: Path | None = None,
    port: int = DEFAULT_PORT,
) -> None:
    """Build the API and serve it in the foreground."""
    HarnessApi(directory=directory).run(port=port)
