"""Sessions (v0.5.0): registry, probes, exists, API endpoints, CLI.

Probe/exists tests run two ways: against stub sessions (fast, no Noise)
and against the fake VM over a real non-registering LinkSession (the
connection mode the real probe uses: ``register_device=False``).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from fake_vm import FakeVm, make_pipes
from test_api import RunningApi
from test_chat_flow import DEVICE, close, run
from muse_windows_harness import cli, history, sessions
from muse_windows_harness._vendor.link_client import (
    HttpStreamError,
    LinkSession,
)


def seed_history(directory, rows):
    """Write chat-history.jsonl rows: (session_id, role, text, ts)."""
    store = history.ChatHistory(directory)
    for session_id, role, text, ts in rows:
        store.add(session_id, role, text, ts=ts)
    return store


# -- stub sessions -----------------------------------------------------------

class FakeProbeSession:
    """A LinkSession stand-in: canned request() replies, no VM."""

    def __init__(self, replies):
        # (method, path) -> {"ok", "status", "response"} (or Exception)
        self.replies = replies
        self.requests: list[tuple[str, str, bytes]] = []

    async def request(self, method, path, body=b"", **kwargs):
        self.requests.append((method, path, body))
        reply = self.replies.get((method, path))
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def open_side_chat(self, session_id):
        raise AssertionError("not used by this stub")


class FakeExistsSession:
    """A LinkSession stand-in: open_side_chat answers from a set."""

    def __init__(self, existing):
        self.existing = set(existing)

    async def open_side_chat(self, session_id):
        if session_id in self.existing:
            return SimpleNamespace(session_id=session_id, exists=True)
        raise HttpStreamError(404, "/chat/subscribe")


def fake_connection(session):
    return SimpleNamespace(session=session)


# -- registry: list ----------------------------------------------------------

def test_list_main_first_then_newest(tmp_path):
    seed_history(
        tmp_path,
        [
            ("main", "user", "hello main, this is a long first message for the title check 123456", "2026-12-27T00:00:00Z"),
            ("main", "muse", "hi", "2026-12-27T00:00:01Z"),
            ("side-old", "user", "old chat", "2026-12-27T00:00:00Z"),
            ("side-new", "user", "new chat here", "2026-12-27T00:01:00Z"),
            ("side-new", "muse", "reply", "2026-12-27T00:02:00Z"),
        ],
    )
    found = sessions.SessionRegistry(tmp_path).list()
    assert [entry["id"] for entry in found] == ["main", "side-new", "side-old"]
    main = found[0]
    assert main["source"] == "main"
    assert main["message_count"] == 2
    assert main["last_ts"] == "2026-12-27T00:00:01Z"
    assert main["title"].startswith("hello main")
    assert found[1]["source"] == "local"
    assert found[1]["message_count"] == 2
    assert found[1]["title"] == "new chat here"
    assert found[2]["title"] == "old chat"


def test_list_main_without_history_is_titled_main(tmp_path):
    found = sessions.SessionRegistry(tmp_path).list()
    assert found == [
        {
            "id": "main",
            "title": "メイン",
            "source": "main",
            "message_count": 0,
            "last_ts": None,
        }
    ]


def test_list_ignores_broken_history_lines(tmp_path):
    (tmp_path / history.HISTORY_FILE).write_text(
        "not json\n"
        + json.dumps(
            {"session_id": "s1", "id": "u1", "role": "user",
             "text": "hey", "ts": "2026-12-27T00:00:00Z"}
        )
        + "\n"
        + json.dumps({"no_session": True})
        + "\n",
        encoding="utf-8",
    )
    found = sessions.SessionRegistry(tmp_path).list()
    assert [entry["id"] for entry in found] == ["main", "s1"]
    assert found[1]["title"] == "hey"


def test_list_title_is_first_user_message_truncated(tmp_path):
    long_text = "x" * 100
    seed_history(tmp_path, [("s1", "muse", "reply first", "2026-12-27T00:00:00Z"),
                            ("s1", "user", long_text, "2026-12-27T00:00:01Z")])
    found = sessions.SessionRegistry(tmp_path).list()
    assert found[1]["title"] == "x" * 40 + "…"


def test_list_with_missing_or_broken_sessions_file(tmp_path):
    assert [e["id"] for e in sessions.SessionRegistry(tmp_path).list()] == ["main"]
    (tmp_path / sessions.SESSIONS_FILE).write_text("{broken", encoding="utf-8")
    assert [e["id"] for e in sessions.SessionRegistry(tmp_path).list()] == ["main"]


def test_list_merges_remote_cache_and_local_wins(tmp_path):
    seed_history(tmp_path, [("local-1", "user", "local chat", "2026-12-27T00:00:00Z")])
    registry = sessions.SessionRegistry(tmp_path)
    registry.cache_remote(
        [
            {"id": "remote-1", "title": "Remote Chat", "source": "remote",
             "message_count": 5, "last_ts": "2026-12-27T01:00:00Z"},
            {"id": "local-1", "title": "Remote Name", "source": "remote",
             "message_count": 9, "last_ts": "2026-12-27T02:00:00Z"},
        ]
    )
    found = sessions.SessionRegistry(tmp_path).list()
    by_id = {entry["id"]: entry for entry in found}
    assert by_id["remote-1"]["source"] == "remote"
    assert by_id["remote-1"]["title"] == "Remote Chat"
    assert by_id["remote-1"]["message_count"] == 5
    # Seen locally: the local row (and its title) wins over the remote one.
    assert by_id["local-1"]["source"] == "local"
    assert by_id["local-1"]["title"] == "local chat"


# -- registry: create / rename ------------------------------------------------

def test_create_registers_a_uuid_and_lists_it(tmp_path):
    registry = sessions.SessionRegistry(tmp_path)
    created = registry.create()
    assert created["source"] == "local"
    assert created["title"] == "新しいチャット"
    created2 = registry.create("My title")
    assert created2["title"] == "My title"
    assert created["id"] != created2["id"]
    found = sessions.SessionRegistry(tmp_path).list()
    assert {created["id"], created2["id"]} <= {e["id"] for e in found}
    assert [e for e in found if e["id"] == created2["id"]][0]["message_count"] == 0


def test_rename_changes_only_the_local_title(tmp_path):
    seed_history(tmp_path, [("s1", "user", "original title", "2026-12-27T00:00:00Z")])
    registry = sessions.SessionRegistry(tmp_path)
    assert registry.rename("s1", "Renamed") == {"id": "s1", "title": "Renamed"}
    found = sessions.SessionRegistry(tmp_path).list()
    assert [e for e in found if e["id"] == "s1"][0]["title"] == "Renamed"
    # Renaming an id with no history registers the title for later.
    assert registry.rename("ghost", "Ghost") == {"id": "ghost", "title": "Ghost"}
    assert [e for e in sessions.SessionRegistry(tmp_path).list()
            if e["id"] == "ghost"][0]["source"] == "local"
    with pytest.raises(ValueError):
        registry.rename("s1", "   ")


# -- summaries and extraction ---------------------------------------------------

def test_summarize_response_array_and_object():
    summary = sessions.summarize_response(
        [{"id": "a", "title": "A"}, {"id": "b", "updated_at": "x"}]
    )
    assert summary == {
        "kind": "array",
        "count": 2,
        "item_keys": ["id", "title", "updated_at"],
    }
    summary = sessions.summarize_response({"sessions": [], "ok": True})
    assert summary["kind"] == "object"
    assert summary["keys"] == ["ok", "sessions"]
    assert sessions.summarize_response(None) == {"kind": "empty", "preview": ""}
    assert sessions.summarize_response("abc")["preview"] == "abc"


def test_extract_remote_sessions_shapes():
    rows = sessions.extract_remote_sessions(
        [{"session_id": "s1", "title": "One"}, {"id": "s2"}]
    )
    assert rows is not None
    assert rows[0] == {
        "id": "s1", "title": "One", "source": "remote",
        "message_count": 0, "last_ts": None,
    }
    assert rows[1]["id"] == "s2"
    wrapped = sessions.extract_remote_sessions(
        {"result": [{"id": "s3", "name": "Three", "updated_at": "2026-12-27T00:00:00Z"}]}
    )
    assert wrapped is not None and wrapped[0]["title"] == "Three"
    assert wrapped[0]["last_ts"] == "2026-12-27T00:00:00Z"
    assert sessions.extract_remote_sessions({"ok": True}) is None
    assert sessions.extract_remote_sessions([{"no_id": 1}]) is None
    assert sessions.extract_remote_sessions("nope") is None


# -- probes against stub sessions --------------------------------------------

def _ok_response(body):
    return {"ok": True, "status": 200, "response": body}


def _not_found():
    return {"ok": False, "status": 404, "response": {"ok": False}}


def test_run_probes_success_caches_remote(tmp_path):
    stub = FakeProbeSession(
        {
            ("GET", "/api/session/list"): _ok_response(
                [{"id": "r1", "title": "Remote One"},
                 {"id": "r2", "title": "Remote Two"}]
            ),
            ("POST", "/api/session/list"): _ok_response({"ok": True}),
            ("GET", "/chat/history?limit=20"): _ok_response({"ok": True}),
        }
    )

    async def scenario():
        return await sessions.probe_sessions(
            tmp_path, connection=fake_connection(stub)
        )

    result = run(scenario())
    assert [p["method"] for p in result["probes"]] == ["GET", "POST", "GET"]
    assert [p["path"] for p in result["probes"]] == [
        "/api/session/list", "/api/session/list", "/chat/history?limit=20",
    ]
    assert result["probes"][0]["status"] == 200
    assert result["probes"][0]["ok"] is True
    assert result["probes"][0]["summary"]["kind"] == "array"
    assert result["probes"][0]["summary"]["count"] == 2
    assert result["cached"] is True
    assert [r["id"] for r in result["remote_sessions"]] == ["r1", "r2"]
    # The remote rows are cached in sessions.json for the list.
    by_id = {e["id"]: e for e in sessions.SessionRegistry(tmp_path).list()}
    assert by_id["r1"]["source"] == "remote"
    assert by_id["r1"]["title"] == "Remote One"
    # Only read-only requests went out, in the §1.1 order.
    assert [(m, p) for m, p, _ in stub.requests] == [
        ("GET", "/api/session/list"),
        ("POST", "/api/session/list"),
        ("GET", "/chat/history?limit=20"),
    ]
    assert stub.requests[1][2] == b"{}"


def test_run_probes_with_known_session_id_and_all_404(tmp_path):
    stub = FakeProbeSession(
        {
            ("GET", "/api/session/list"): _not_found(),
            ("POST", "/api/session/list"): _not_found(),
            ("GET", "/api/session/list/known-id"): _not_found(),
            ("GET", "/chat/history?limit=20"): _not_found(),
        }
    )

    async def scenario():
        return await sessions.probe_sessions(
            tmp_path, "known-id", connection=fake_connection(stub)
        )

    result = run(scenario())
    assert len(result["probes"]) == 4
    assert result["probes"][2]["path"] == "/api/session/list/known-id"
    assert all(p["status"] == 404 and p["ok"] is False for p in result["probes"])
    assert result["remote_sessions"] is None
    assert result["cached"] is False
    assert sessions.SessionRegistry(tmp_path).list()[0]["id"] == "main"


def test_run_probes_transport_error_is_a_record(tmp_path):
    stub = FakeProbeSession(
        {
            ("GET", "/api/session/list"): ConnectionError("boom"),
            ("POST", "/api/session/list"): _not_found(),
            ("GET", "/chat/history?limit=20"): _not_found(),
        }
    )

    async def scenario():
        probes, remote = await sessions.run_probes(stub)
        return probes, remote

    probes, remote = run(scenario())
    assert probes[0]["status"] is None
    assert probes[0]["ok"] is False
    assert "ConnectionError" in probes[0]["error"]
    assert remote is None


# -- exists against stub sessions ---------------------------------------------

def test_session_exists_true_and_false():
    async def scenario():
        stub = FakeExistsSession({"side-1"})
        return (
            await sessions.session_exists(stub, "side-1"),
            await sessions.session_exists(stub, "nope"),
        )

    assert run(scenario()) == (True, False)


def test_check_session_exists_uses_injected_connection(tmp_path):
    async def scenario():
        return await sessions.check_session_exists(
            tmp_path, "side-1",
            connection=fake_connection(FakeExistsSession({"side-1"})),
        )

    assert run(scenario()) is True


# -- probes / exists against the fake VM --------------------------------------

async def unregistered_session(probe_responses=None, subscribe_status=200,
                               subscribe_404_once=False):
    """A non-registering LinkSession talking to a fake VM, plus its stop/task."""
    device_ws, vm_ws = make_pipes()

    async def connect(url, headers):
        return device_ws

    session = LinkSession(
        noise_host="gw.example",
        vm_id="vm-1",
        vm_auth_token="tok",
        device=DEVICE,
        run_command=lambda *args: {"ok": False, "error": "no commands"},
        connect=connect,
        register_device=False,
    )
    vm = FakeVm(
        vm_ws,
        probe_responses=probe_responses,
        subscribe_status=subscribe_status,
        subscribe_404_once=subscribe_404_once,
    )
    stop = asyncio.Event()
    task = asyncio.ensure_future(session.run(stop))
    vm_task = asyncio.ensure_future(vm.serve())
    await vm.handshake()
    await asyncio.wait_for(session.wait_transport_ready(5), 5)
    assert session.registered_at is None
    assert vm.register_received is False
    return session, vm, stop, task, vm_task


def test_probe_against_fake_vm_success():
    async def scenario():
        session, vm, stop, task, vm_task = await unregistered_session(
            probe_responses={
                "/api/session/list": (
                    200,
                    [{"id": "vm-side", "title": "VM Side",
                      "updated_at": "2026-12-27T00:00:00Z"}],
                ),
                "/chat/history?limit=20": (200, {"ok": True, "result": []}),
            }
        )
        try:
            return await sessions.run_probes(session)
        finally:
            await close(session, stop, task, vm_task)

    probes, remote = run(scenario())
    assert [p["status"] for p in probes] == [200, 200, 200]
    assert all(p["ok"] for p in probes)
    assert remote is not None and remote[0]["id"] == "vm-side"


def test_probe_against_fake_vm_all_404():
    async def scenario():
        session, vm, stop, task, vm_task = await unregistered_session(
            probe_responses={
                "/api/session/list": (404, {"ok": False}),
                "/chat/history?limit=20": (404, {"ok": False}),
            }
        )
        try:
            return await sessions.run_probes(session)
        finally:
            await close(session, stop, task, vm_task)

    probes, remote = run(scenario())
    assert all(p["status"] == 404 for p in probes)
    assert remote is None


def test_exists_against_fake_vm():
    async def scenario():
        session, vm, stop, task, vm_task = await unregistered_session()
        try:
            return await sessions.session_exists(session, "side-1")
        finally:
            await close(session, stop, task, vm_task)

    assert run(scenario()) is True


def test_exists_against_fake_vm_missing():
    async def scenario():
        session, vm, stop, task, vm_task = await unregistered_session(
            subscribe_404_once=True
        )
        try:
            return await sessions.session_exists(session, "fresh-chat")
        finally:
            await close(session, stop, task, vm_task)

    assert run(scenario()) is False


# -- local API endpoints -------------------------------------------------------

def test_api_sessions_endpoints(tmp_path):
    seed_history(
        tmp_path,
        [("main", "user", "hello main", "2026-12-27T00:00:00Z"),
         ("side-1", "user", "side chat", "2026-12-27T00:01:00Z")],
    )
    fake = fake_connection(
        FakeProbeSession(
            {
                ("GET", "/api/session/list"): _ok_response(
                    [{"id": "r1", "title": "Remote"}]
                ),
                ("POST", "/api/session/list"): _not_found(),
                ("GET", "/chat/history?limit=20"): _not_found(),
            }
        )
    )
    # exists answers from the probe stub's sibling: reuse the same fake
    # connection object for exists by swapping its session.
    exists_conn = fake_connection(FakeExistsSession({"side-1"}))

    server = RunningApi(tmp_path, probe_connection=fake)
    try:
        status, payload = server.call("GET", "/api/sessions")
        assert status == 200
        assert [s["id"] for s in payload["sessions"]] == ["main", "side-1"]
        assert payload["sessions"][1]["title"] == "side chat"

        status, payload = server.call("POST", "/api/sessions", {"title": "New one"})
        assert status == 200
        assert payload["source"] == "local"
        assert payload["title"] == "New one"
        new_id = payload["id"]

        status, payload = server.call("POST", "/api/sessions", {})
        assert status == 200
        assert payload["title"] == "新しいチャット"

        status, payload = server.call(
            "POST", f"/api/sessions/{new_id}/rename", {"title": "Renamed"}
        )
        assert (status, payload) == (200, {"id": new_id, "title": "Renamed"})
        assert server.call("POST", f"/api/sessions/{new_id}/rename", {})[0] == 400
        assert server.call("POST", "/api/sessions/nope/rename", {"title": 1})[0] == 400

        status, payload = server.call("POST", "/api/sessions/probe", {})
        assert status == 200
        assert payload["cached"] is True
        assert [r["id"] for r in payload["remote_sessions"]] == ["r1"]
        # The probe cached the remote row, so the list now shows it.
        ids = [s["id"] for s in server.call("GET", "/api/sessions")[1]["sessions"]]
        assert "r1" in ids
    finally:
        server.close()

    # exists uses its own injected connection.
    server = RunningApi(tmp_path, probe_connection=exists_conn)
    try:
        status, payload = server.call("GET", "/api/sessions/side-1/exists")
        assert (status, payload) == (200, {"id": "side-1", "exists": True})
        status, payload = server.call("GET", "/api/sessions/ghost/exists")
        assert (status, payload) == (200, {"id": "ghost", "exists": False})
    finally:
        server.close()


# -- CLI -----------------------------------------------------------------------

def test_sessions_cli_parses(tmp_path):
    base = ["sessions"]
    args = cli.build_parser().parse_args(
        [*base, "list", "--json", "--credentials-dir", str(tmp_path)]
    )
    assert args.sessions_command == "list" and args.json is True
    args = cli.build_parser().parse_args(
        [*base, "new", "--title", "T", "--credentials-dir", str(tmp_path)]
    )
    assert args.sessions_command == "new" and args.title == "T"
    args = cli.build_parser().parse_args(
        [*base, "rename", "abc", "New name", "--credentials-dir", str(tmp_path)]
    )
    assert (args.sessions_command, args.id, args.title) == ("rename", "abc", "New name")
    args = cli.build_parser().parse_args(
        [*base, "check", "abc", "--credentials-dir", str(tmp_path)]
    )
    assert (args.sessions_command, args.id) == ("check", "abc")
    args = cli.build_parser().parse_args(
        [*base, "probe", "--session-id", "abc", "--credentials-dir", str(tmp_path)]
    )
    assert (args.sessions_command, args.session_id) == ("probe", "abc")


def test_sessions_cli_list_new_rename(tmp_path, capsys):
    seed_history(tmp_path, [("main", "user", "hello", "2026-12-27T00:00:00Z")])
    args = cli.build_parser().parse_args(
        ["sessions", "list", "--credentials-dir", str(tmp_path)]
    )
    assert cli.cmd_sessions(args) == 0
    out = capsys.readouterr().out
    assert "main" in out and "hello" in out

    args = cli.build_parser().parse_args(
        ["sessions", "new", "--title", "CLI chat", "--credentials-dir", str(tmp_path)]
    )
    assert cli.cmd_sessions(args) == 0
    new_id = capsys.readouterr().out.split()[0]
    args = cli.build_parser().parse_args(
        ["sessions", "rename", new_id, "Renamed CLI",
         "--credentials-dir", str(tmp_path)]
    )
    assert cli.cmd_sessions(args) == 0
    assert "Renamed CLI" in capsys.readouterr().out
    found = sessions.SessionRegistry(tmp_path).list()
    assert [e for e in found if e["id"] == new_id][0]["title"] == "Renamed CLI"
