"""Local API: token auth, endpoints, serve/YOLO control, chat via fake VM.

The HTTP tests run a real server on an ephemeral localhost port and hit
it with http.client. The chat test reuses the fake VM from
test_chat_flow: POST /api/chat sends through it, and the background
subscriber collects the fake's reply into GET /api/messages.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import threading
import time

import pytest

from test_chat_flow import ANSWER, close, connected_session
from muse_windows_harness import __version__, activity, api, chat, history, service, state

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "node_id": "gadget-abcdef",
    "api_url_v2": "https://api.muse.ai",
}
VM = {"vm_id": "vm-1", "vm_auth_token": "tok"}


def request(port, method, path, body=None, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Harness-Token"] = token
    conn.request(
        method, path,
        body=json.dumps(body) if body is not None else None,
        headers=headers,
    )
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        payload = None
    return response.status, payload


class RunningApi:
    """A HarnessApi serving on an ephemeral port in a thread."""

    def __init__(self, tmp_path, **kwargs):
        self.obj = api.HarnessApi(directory=tmp_path, **kwargs)
        self.thread = threading.Thread(
            target=self.obj.run, kwargs={"port": 0}, daemon=True
        )
        self.thread.start()
        deadline = time.monotonic() + 5
        while self.obj._httpd is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.obj._httpd is not None
        self.port = self.obj._httpd.server_address[1]
        self.token = self.obj.token

    def close(self):
        self.obj.stop()
        self.thread.join(timeout=10)

    def call(self, method, path, body=None, token="TOKEN"):
        use_token = self.token if token == "TOKEN" else token
        return request(self.port, method, path, body, use_token)


@pytest.fixture
def running_api(tmp_path):
    server = RunningApi(tmp_path)
    try:
        yield server
    finally:
        server.close()


# -- token ---------------------------------------------------------------

def test_api_token_is_created_once_and_stable(tmp_path):
    first = state.get_or_create_api_token(tmp_path)
    assert first
    assert len(first) >= 32
    assert (tmp_path / state.API_TOKEN_FILE).read_text(encoding="utf-8").strip() == first
    assert state.get_or_create_api_token(tmp_path) == first
    assert state.api_token(tmp_path) == first


def test_api_token_is_absent_before_first_use(tmp_path):
    assert state.api_token(tmp_path) is None


# -- activity log ----------------------------------------------------------

def test_activity_log_records_and_summarizes(tmp_path):
    log = activity.ActivityLog(tmp_path)
    log.record("file.read", {"ok": True, "payload": {"content": "abcd"}})
    log.record("shell.run", {"ok": True, "payload": {"exit_code": 3}})
    log.record("file.write", {"ok": False, "error": "requires --yolo"})
    entries = log.entries()
    assert [e["command"] for e in entries] == ["file.read", "shell.run", "file.write"]
    assert entries[0]["result"] == "read 4 chars"
    assert entries[1]["result"] == "exit 3"
    assert entries[2]["result"] == "requires --yolo"
    assert entries[2]["ok"] is False
    # Reloaded from the JSONL file, same entries.
    assert [e["command"] for e in activity.ActivityLog(tmp_path).entries()] == [
        "file.read", "shell.run", "file.write",
    ]


# -- chat history ----------------------------------------------------------

def test_chat_history_add_messages_and_since(tmp_path):
    store = history.ChatHistory(tmp_path)
    first = store.add("main", "user", "hello", message_id="u1", ts="2026-12-27T00:00:00Z")
    store.add("main", "muse", "hi", message_id="r1", ts="2026-12-27T00:00:01Z")
    store.add("main", "muse", "hi", message_id="r1", ts="2026-12-27T00:00:01Z")
    assert first["id"] == "u1"
    messages = store.messages("main")
    assert [m["id"] for m in messages] == ["u1", "r1"]  # duplicate id stored once
    assert [m["id"] for m in store.messages("main", since="2026-12-27T00:00:00Z")] == ["r1"]
    assert [m["id"] for m in store.messages("main", since="u1")] == ["r1"]
    assert store.messages("main", since="no-such-id") == messages
    assert store.messages("other") == []
    # Reloaded from the JSONL file.
    assert [m["id"] for m in history.ChatHistory(tmp_path).messages("main")] == ["u1", "r1"]


# -- YOLO flag and live toggle ----------------------------------------------

def test_yolo_flag_flips_between_invokes(tmp_path):
    flag = service.YoloFlag(False)
    log = activity.ActivityLog(tmp_path)
    session = service.build_session(PAIRING, VM, yolo_flag=flag, activity_log=log)
    target = tmp_path / "note.txt"
    refused = session._run_command(
        "file.write", {"path": str(target), "content": "x\n"}, None
    )
    assert refused["ok"] is False
    flag.set(True)
    allowed = session._run_command(
        "file.write", {"path": str(target), "content": "x\n"}, None
    )
    assert allowed["ok"] is True
    assert target.read_text(encoding="utf-8") == "x\n"
    assert [e["command"] for e in log.entries()] == ["file.write", "file.write"]
    assert log.entries()[0]["ok"] is False
    assert log.entries()[1]["ok"] is True


# -- HTTP: auth and read endpoints ------------------------------------------

def test_health_needs_the_token(running_api):
    assert running_api.call("GET", "/api/health", token=None)[0] == 401
    assert running_api.call("GET", "/api/health", token="wrong")[0] == 401
    status, payload = running_api.call("GET", "/api/health")
    assert (status, payload) == (200, {"ok": True})


def test_status_reports_version_and_flags(running_api):
    status, payload = running_api.call("GET", "/api/status")
    assert status == 200
    assert payload == {
        "paired": False,
        "vm_connected": False,
        "serve_running": False,
        "yolo": False,
        "version": __version__,
    }


def test_unknown_route_and_bad_body(running_api):
    assert running_api.call("GET", "/api/nope")[0] == 404
    conn = http.client.HTTPConnection("127.0.0.1", running_api.port, timeout=10)
    conn.request(
        "POST", "/api/yolo", body="{not json",
        headers={"X-Harness-Token": running_api.token},
    )
    response = conn.getresponse()
    assert response.status == 400
    response.read()
    conn.close()


def test_messages_endpoint_with_since(running_api):
    running_api.obj.chat_history.add("main", "user", "a", message_id="u1", ts="2026-12-27T00:00:00Z")
    running_api.obj.chat_history.add("main", "muse", "b", message_id="r1", ts="2026-12-27T00:00:01Z")
    status, payload = running_api.call("GET", "/api/messages?session=main")
    assert status == 200
    assert [m["id"] for m in payload["messages"]] == ["u1", "r1"]
    status, payload = running_api.call("GET", "/api/messages?session=main&since=u1")
    assert [m["id"] for m in payload["messages"]] == ["r1"]
    status, payload = running_api.call("GET", "/api/messages")
    assert [m["id"] for m in payload["messages"]] == ["u1", "r1"]


def test_activity_endpoint(running_api):
    running_api.obj.activity_log.record("dir.list", {"ok": True, "payload": {"entries": []}})
    status, payload = running_api.call("GET", "/api/activity")
    assert status == 200
    assert payload["entries"][0]["command"] == "dir.list"
    assert payload["entries"][0]["result"] == "0 entries"


def test_chat_needs_a_message(running_api):
    status, payload = running_api.call("POST", "/api/chat", {})
    assert status == 400
    assert "message" in payload["error"]


# -- HTTP: YOLO and serve control --------------------------------------------

def test_yolo_toggle(running_api):
    status, payload = running_api.call("POST", "/api/yolo", {"enabled": True})
    assert (status, payload) == (200, {"yolo": True})
    assert running_api.call("GET", "/api/status")[1]["yolo"] is True
    status, payload = running_api.call("POST", "/api/yolo", {"enabled": False})
    assert (status, payload) == (200, {"yolo": False})
    assert running_api.call("POST", "/api/yolo", {})[0] == 400


def test_serve_start_and_stop_with_stubbed_service(tmp_path, monkeypatch):
    started = threading.Event()

    async def fake_serve(*, yolo_flag=None, activity_log=None,
                         credentials_dir=None, stop=None, **kwargs):
        started.set()
        await stop.wait()
        return 0

    monkeypatch.setattr(service, "serve", fake_serve)
    server = RunningApi(tmp_path, serve_start_wait_s=0.1)
    try:
        status, payload = server.call("POST", "/api/serve/start", {"yolo": True})
        assert (status, payload) == (200, {"serve_running": True, "yolo": True})
        assert started.wait(5)
        assert server.call("GET", "/api/status")[1]["serve_running"] is True
        # Starting again while running keeps it running, and flips the flag.
        status, payload = server.call("POST", "/api/serve/start", {"yolo": False})
        assert (status, payload) == (200, {"serve_running": True, "yolo": False})
        status, payload = server.call("POST", "/api/serve/stop")
        assert (status, payload) == (200, {"serve_running": False})
        assert server.call("GET", "/api/status")[1]["serve_running"] is False
    finally:
        server.close()


def test_serve_start_failure_without_pairing(tmp_path):
    server = RunningApi(tmp_path)
    try:
        status, payload = server.call("POST", "/api/serve/start", {})
        assert status == 502
        assert "Not paired" in payload["error"]
        assert server.call("GET", "/api/status")[1]["serve_running"] is False
    finally:
        server.close()


# -- HTTP: chat against the fake VM ------------------------------------------

def test_chat_round_trip_through_fake_vm(tmp_path):
    """POST /api/chat sends; the subscriber stores the fake's reply."""
    box: dict = {}

    async def factory():
        session, vm, stop, task, vm_task = await connected_session(ANSWER)
        box["session"] = session
        box["stop"] = stop
        box["task"] = task
        box["vm_task"] = vm_task
        return chat.ChatConnection(session, stop, task)

    server = RunningApi(tmp_path, connection_factory=factory)
    try:
        status, payload = server.call(
            "POST", "/api/chat", {"message": "what is 2 + 2?"}
        )
        assert status == 200
        assert payload == {"message_id": "u1", "session_id": "main"}
        deadline = time.monotonic() + 10
        found = []
        while time.monotonic() < deadline:
            _, data = server.call("GET", "/api/messages?session=main")
            found = data["messages"]
            if any(m["role"] == "muse" and m["text"] == "Four." for m in found):
                break
            time.sleep(0.2)
        assert [(m["role"], m["text"]) for m in found] == [
            ("user", "what is 2 + 2?"),
            ("muse", "Four."),
        ]
        assert server.call("GET", "/api/status")[1]["vm_connected"] is True
    finally:
        # Clean up the fake VM on the bridge loop first, while it still runs.
        loop = server.obj.bridge._loop
        if box and loop is not None:
            async def cleanup():
                await close(box["session"], box["stop"], box["task"], box["vm_task"])

            asyncio.run_coroutine_threadsafe(cleanup(), loop).result(10)
        server.close()


def test_chat_main_session_sends_without_session_id(tmp_path):
    """POST /api/chat with session "main" must not send session_id "main".

    "main" is the harness's local alias for the main chat; the VM takes
    no session_id for it. Forwarding the literal string would target a
    side chat with that id (and the VM rejects it).
    """
    box: dict = {}

    async def factory():
        session, vm, stop, task, vm_task = await connected_session(ANSWER)
        box["session"] = session
        box["vm"] = vm
        box["stop"] = stop
        box["task"] = task
        box["vm_task"] = vm_task
        return chat.ChatConnection(session, stop, task)

    server = RunningApi(tmp_path, connection_factory=factory)
    try:
        status, payload = server.call(
            "POST", "/api/chat", {"message": "やあ", "session": "main"}
        )
        assert status == 200
        assert payload == {"message_id": "u1", "session_id": "main"}
        sent = [b for (_m, p, b) in box["vm"].chat_requests if p == "/chat/stream"]
        assert sent, "no /chat/stream request reached the fake VM"
        assert "session_id" not in sent[-1]
    finally:
        loop = server.obj.bridge._loop
        if box and loop is not None:
            async def cleanup():
                await close(box["session"], box["stop"], box["task"], box["vm_task"])

            asyncio.run_coroutine_threadsafe(cleanup(), loop).result(10)
        server.close()


def test_chat_fresh_side_chat_send_returns_200(tmp_path):
    """POST /api/chat to a side chat Muse doesn't know yet still sends.

    The subscribe-first step (mirroring send_and_wait) sees the 404 and
    treats the chat as fresh, so the message creates it instead of the
    API answering 502.
    """
    box: dict = {}

    async def factory():
        session, vm, stop, task, vm_task = await connected_session(
            [],
            ack={"message_id": "u1", "session_id": "fresh-chat"},
            subscribe_404_once=True,
        )
        box["session"] = session
        box["vm"] = vm
        box["stop"] = stop
        box["task"] = task
        box["vm_task"] = vm_task
        return chat.ChatConnection(session, stop, task)

    server = RunningApi(tmp_path, connection_factory=factory)
    try:
        status, payload = server.call(
            "POST", "/api/chat", {"message": "やあ", "session": "fresh-chat"}
        )
        assert status == 200
        assert payload == {"message_id": "u1", "session_id": "fresh-chat"}
        kinds = [(m, p) for m, p, _ in box["vm"].chat_requests]
        # Subscribe first, then the send; the background subscriber's own
        # /chat/subscribe follows after the send returns.
        assert kinds[:2] == [("POST", "/chat/subscribe"), ("POST", "/chat/stream")]
    finally:
        loop = server.obj.bridge._loop
        if box and loop is not None:
            async def cleanup():
                await close(box["session"], box["stop"], box["task"], box["vm_task"])

            asyncio.run_coroutine_threadsafe(cleanup(), loop).result(10)
        server.close()


def test_chat_reply_to_message_id_ack_returns_200(tmp_path):
    """POST /api/chat accepts a side-chat ack naming only reply_to_message_id.

    Live 2026-12-27: the VM's side-chat ack carries the user message id as
    ``reply_to_message_id`` (no ``message_id``), which the CLI's reader
    accepts but the API's old ack check rejected with 502 "accepted the
    message without an acknowledgement" — even though the message arrived.
    The API normalizes the id to ``message_id`` in its answer.
    """
    box: dict = {}

    async def factory():
        session, vm, stop, task, vm_task = await connected_session(
            ANSWER,
            ack={"reply_to_message_id": "u9", "session_id": "side-1"},
        )
        box["session"] = session
        box["stop"] = stop
        box["task"] = task
        box["vm_task"] = vm_task
        return chat.ChatConnection(session, stop, task)

    server = RunningApi(tmp_path, connection_factory=factory)
    try:
        status, payload = server.call(
            "POST", "/api/chat", {"message": "やあ", "session": "side-1"}
        )
        assert status == 200
        assert payload == {"message_id": "u9", "session_id": "side-1"}
    finally:
        loop = server.obj.bridge._loop
        if box and loop is not None:
            async def cleanup():
                await close(box["session"], box["stop"], box["task"], box["vm_task"])

            asyncio.run_coroutine_threadsafe(cleanup(), loop).result(10)
        server.close()


def test_chat_rejected_by_muse_is_502(tmp_path):
    """A VM refusal of /chat/stream surfaces as 502, not 500."""
    box: dict = {}

    async def factory():
        session, vm, stop, task, vm_task = await connected_session(
            ANSWER, chat_status=404
        )
        box["session"] = session
        box["stop"] = stop
        box["task"] = task
        box["vm_task"] = vm_task
        return chat.ChatConnection(session, stop, task)

    server = RunningApi(tmp_path, connection_factory=factory)
    try:
        status, payload = server.call(
            "POST", "/api/chat", {"message": "やあ", "session": "main"}
        )
        assert status == 502
        assert "HTTP 404" in payload["error"]
    finally:
        loop = server.obj.bridge._loop
        if box and loop is not None:
            async def cleanup():
                await close(box["session"], box["stop"], box["task"], box["vm_task"])

            asyncio.run_coroutine_threadsafe(cleanup(), loop).result(10)
        server.close()


# -- CLI ---------------------------------------------------------------------

def test_api_cli_parses_port_and_show_token():
    from muse_windows_harness import cli

    args = cli.build_parser().parse_args(["api", "--port", "8766", "--show-token"])
    assert args.port == 8766
    assert args.show_token is True
    args = cli.build_parser().parse_args(["api"])
    assert args.port == api.DEFAULT_PORT
    assert args.show_token is False
