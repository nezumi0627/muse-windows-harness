"""VM history (GET /chat/history): extraction, fetch, API endpoint.

The extraction tests model the event shape the vendored parsers read
(ESP32 ``muse_apps_chat.c`` + ``muse_turn.py``) and the live probe
reply (``{"ok": true, "result": {"channel": "all", "chat_events":
[...]}}`` with ``agent_id`` / ``chat_context`` extras).
"""

from __future__ import annotations

import asyncio

import pytest

from test_api import RunningApi
from test_chat_flow import run
from test_sessions import FakeProbeSession, _not_found, _ok_response, fake_connection
from muse_windows_harness import chat, vm_history


def _live_response(events):
    """The shape the 2026-12-27 live probe returned."""
    return {
        "ok": True,
        "result": {
            "channel": "all",
            "chat_events": events,
        },
    }


def _user_event(message_id, text, seq=None, **extra):
    event = {
        "event": "message.user",
        "payload": {"role": "user", "message_id": message_id, "text": text},
    }
    if seq is not None:
        event["seq"] = seq
    event.update(extra)
    return event


def _muse_event(message_id, seq=None, **payload_extra):
    payload = {"role": "assistant", "message_id": message_id}
    payload.update(payload_extra)
    event = {"event": "message.assistant", "payload": payload}
    if seq is not None:
        event["seq"] = seq
    return event


# -- extraction ---------------------------------------------------------------

def test_extract_live_shape_user_and_muse():
    messages, channel = vm_history.extract_messages(
        _live_response(
            [
                _user_event("u1", "こんにちは", seq=1),
                _muse_event(
                    "assistant-msg-a1",
                    seq=2,
                    display_text="こんにちは。調子はいいよ。",
                ),
            ]
        )
    )
    assert channel == "all"
    assert messages == [
        {"id": "u1", "role": "user", "text": "こんにちは", "ts": "", "session_id": None},
        {
            "id": "a1",
            "role": "muse",
            "text": "こんにちは。調子はいいよ。",
            "ts": "",
            "session_id": None,
        },
    ]


def test_extract_bare_chat_events_shape():
    messages, channel = vm_history.extract_messages(
        {"chat_events": [_user_event("u1", "hi")]}
    )
    assert channel is None
    assert len(messages) == 1 and messages[0]["id"] == "u1"


def test_extract_text_precedence_display_then_transcript_then_content():
    # display_text wins over the transcript and content.
    messages, _ = vm_history.extract_messages(
        _live_response(
            [
                _muse_event(
                    "a1",
                    display_text="表示テキスト",
                    content="コンテンツ",
                    transcript={
                        "messages": [
                            {
                                "role": "assistant",
                                "id": "assistant-msg-a1",
                                "content": [
                                    {"type": "text", "text": "トランスクリプト"}
                                ],
                            }
                        ]
                    },
                )
            ]
        )
    )
    assert messages[0]["text"] == "表示テキスト"
    # Without display_text, the message's own transcript row wins.
    messages, _ = vm_history.extract_messages(
        _live_response(
            [
                _muse_event(
                    "a2",
                    content="コンテンツ",
                    transcript={
                        "messages": [
                            {
                                "role": "assistant",
                                "id": "assistant-msg-a2",
                                "content": [
                                    {"type": "text", "text": "トランスクリプト"}
                                ],
                            }
                        ]
                    },
                )
            ]
        )
    )
    assert messages[0]["text"] == "トランスクリプト"
    # Without either, content stands in.
    messages, _ = vm_history.extract_messages(
        _live_response([_muse_event("a3", content="コンテンツ")])
    )
    assert messages[0]["text"] == "コンテンツ"


def test_extract_repeated_id_keeps_last_and_sorts_by_seq():
    # Newest-first from the daemon, with a delta before the final row.
    messages, _ = vm_history.extract_messages(
        _live_response(
            [
                _muse_event("a1", seq=2, display_text="完成した返信"),
                {
                    "event": "delta.text_append",
                    "seq": 1,
                    "payload": {
                        "role": "assistant",
                        "message_id": "a1",
                        "text": "途中",
                    },
                },
                _user_event("u1", "こんにちは", seq=0),
            ]
        )
    )
    assert [(m["id"], m["text"]) for m in messages] == [
        ("u1", "こんにちは"),
        ("a1", "完成した返信"),
    ]


def test_extract_skips_showable_nothing():
    messages, _ = vm_history.extract_messages(
        _live_response(
            [
                # No role and no recognisable event name.
                {"event": "agent.status", "payload": {"activity_code": "thinking"}},
                # Muse row with no text anywhere.
                _muse_event("a9"),
                # Not a dict at all.
                "nonsense",
                # No id and no seq: cannot be named stably.
                {
                    "event": "message.user",
                    "payload": {"role": "user", "text": "名無し"},
                },
            ]
        )
    )
    assert messages == []


def test_extract_session_id_and_timestamp():
    messages, _ = vm_history.extract_messages(
        _live_response(
            [
                {
                    "event": "message.user",
                    "timestamp": "2026-12-27T08:50:00Z",
                    "payload": {
                        "role": "user",
                        "message_id": "u1",
                        "text": "hi",
                        "session_id": "side-1",
                    },
                }
            ]
        )
    )
    assert messages[0]["session_id"] == "side-1"
    assert messages[0]["ts"] == "2026-12-27T08:50:00Z"


def test_extract_empty_and_malformed():
    assert vm_history.extract_messages({}) == ([], None)
    assert vm_history.extract_messages({"ok": True}) == ([], None)
    assert vm_history.extract_messages({"result": {"chat_events": "nope"}}) == ([], None)
    assert vm_history.extract_messages(None) == ([], None)


# -- fetch -------------------------------------------------------------------

def test_fetch_vm_history_from_stub(tmp_path):
    stub = FakeProbeSession(
        {
            ("GET", "/chat/history?limit=20"): _ok_response(
                _live_response(
                    [
                        _user_event("u1", "こんにちは", seq=1),
                        _muse_event("a1", seq=2, display_text="こんにちは"),
                    ]
                )
            )
        }
    )

    async def scenario():
        return await vm_history.fetch_vm_history(
            tmp_path, connection=fake_connection(stub)
        )

    result = run(scenario())
    assert result["status"] == 200
    assert result["channel"] == "all"
    assert [m["id"] for m in result["messages"]] == ["u1", "a1"]
    assert stub.requests == [("GET", "/chat/history?limit=20", b"")]


def test_fetch_vm_history_limit_clamped(tmp_path):
    stub = FakeProbeSession(
        {("GET", "/chat/history?limit=100"): _ok_response(_live_response([]))}
    )

    async def scenario():
        return await vm_history.fetch_vm_history(
            tmp_path, limit=500, connection=fake_connection(stub)
        )

    assert run(scenario())["messages"] == []


def test_fetch_vm_history_refusal_raises(tmp_path):
    stub = FakeProbeSession(
        {("GET", "/chat/history?limit=20"): _not_found()}
    )

    async def scenario():
        return await vm_history.fetch_vm_history(
            tmp_path, connection=fake_connection(stub)
        )

    with pytest.raises(chat.ChatError, match="HTTP 404"):
        run(scenario())


def test_fetch_vm_history_against_fake_vm(tmp_path):
    from test_chat_flow import close
    from test_sessions import unregistered_session

    async def scenario():
        session, vm, stop, task, vm_task = await unregistered_session(
            probe_responses={
                "/chat/history?limit=20": (
                    200,
                    _live_response(
                        [
                            _user_event("u1", "こんにちは", seq=1),
                            _muse_event("a1", seq=2, display_text="こんにちは"),
                        ]
                    ),
                ),
            }
        )
        try:
            return await vm_history.fetch_vm_history(
                tmp_path, connection=fake_connection(session)
            )
        finally:
            await close(session, stop, task, vm_task)

    result = run(scenario())
    assert result["status"] == 200
    assert [m["id"] for m in result["messages"]] == ["u1", "a1"]


# -- API endpoint ------------------------------------------------------------

def test_api_vm_history_endpoint(tmp_path):
    fake = fake_connection(
        FakeProbeSession(
            {
                ("GET", "/chat/history?limit=20"): _ok_response(
                    _live_response(
                        [
                            _user_event("u1", "こんにちは", seq=1),
                            _muse_event("a1", seq=2, display_text="こんにちは"),
                        ]
                    )
                ),
                ("GET", "/chat/history?limit=5"): _ok_response(
                    _live_response([_user_event("u1", "こんにちは", seq=1)])
                ),
            }
        )
    )
    server = RunningApi(tmp_path, probe_connection=fake)
    try:
        status, payload = server.call("GET", "/api/vm-history")
        assert status == 200
        assert payload["channel"] == "all"
        assert [m["id"] for m in payload["messages"]] == ["u1", "a1"]
        assert payload["messages"][0]["role"] == "user"
        status, payload = server.call("GET", "/api/vm-history?limit=5")
        assert status == 200
        status, payload = server.call("GET", "/api/vm-history?limit=abc")
        assert status == 400
    finally:
        server.close()


def test_api_vm_history_refusal_is_502(tmp_path):
    fake = fake_connection(
        FakeProbeSession(
            {
                ("GET", "/chat/history?limit=20"): {
                    "ok": False,
                    "status": 403,
                    "response": "route not allowed for this credential's scopes",
                }
            }
        )
    )
    server = RunningApi(tmp_path, probe_connection=fake)
    try:
        status, payload = server.call("GET", "/api/vm-history")
        assert status == 502
        assert "403" in payload["error"]
    finally:
        server.close()
