"""CLI: argument handling, the no-pairing path, and flag wiring."""

from __future__ import annotations

import time

import pytest

from muse_windows_harness import chat, chat_interactive, cli, state

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "token_type": "device",
    "api_url_v2": "https://api.muse.ai",
    "access_token_saved_at": int(time.time()),
    "sdk_token_hint": "mgst_ABCDEFGH",
    "node_id": "gadget-777870",
}


class FakeConn:
    """A ChatConnection stand-in that records what the CLI asked for."""

    def __init__(self) -> None:
        self.calls: list = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send_only(self, message, session_id=None):
        self.calls.append(("send_only", message, session_id))
        return {"message_id": "u1"}

    async def send_and_wait(self, message, session_id=None, *, wait_s=300, emit=None):
        self.calls.append(("send_and_wait", message, session_id, wait_s))
        return chat.SendOutcome("hi there")


def fake_open_for(fake):
    async def fake_open(pairing, directory=None, *, vm_id=None, wake=True, connect=None):
        return fake

    return fake_open


def saved_pairing(tmp_path):
    state.save_json(state.PAIRING_FILE, PAIRING, tmp_path)
    return tmp_path


def test_chat_parses_message_session_and_send_only():
    args = cli.build_parser().parse_args(
        ["chat", "--message", "hi", "--session", "side-1", "--send-only", "--wait", "60"]
    )
    assert args.message == "hi"
    assert args.session == "side-1"
    assert args.send_only is True
    assert args.wait == 60


def test_chat_without_message_is_interactive():
    args = cli.build_parser().parse_args(["chat"])
    assert args.message is None
    assert args.session is None
    assert args.send_only is False


def test_chat_without_pairing_exits_1(tmp_path, capsys):
    args = cli.build_parser().parse_args(
        ["chat", "--message", "hi", "--credentials-dir", str(tmp_path)]
    )
    assert cli.cmd_chat(args) == 1
    assert "Not paired yet" in capsys.readouterr().err


def test_send_only_without_message_exits_2(capsys):
    args = cli.build_parser().parse_args(["chat", "--send-only"])
    assert cli.cmd_chat(args) == 2
    assert "--send-only needs --message" in capsys.readouterr().err


def test_send_only_wiring(tmp_path, monkeypatch, capsys):
    fake = FakeConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    args = cli.build_parser().parse_args(
        [
            "chat",
            "--message",
            "hello",
            "--session",
            "side-1",
            "--send-only",
            "--credentials-dir",
            str(saved_pairing(tmp_path)),
        ]
    )
    assert cli.cmd_chat(args) == 0
    assert fake.calls == [("send_only", "hello", "side-1")]
    assert "message_id: u1" in capsys.readouterr().out


def test_one_shot_wiring(tmp_path, monkeypatch, capsys):
    fake = FakeConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    args = cli.build_parser().parse_args(
        [
            "chat",
            "--message",
            "hello",
            "--session",
            "side-1",
            "--wait",
            "45",
            "--credentials-dir",
            str(saved_pairing(tmp_path)),
        ]
    )
    assert cli.cmd_chat(args) == 0
    assert fake.calls == [("send_and_wait", "hello", "side-1", 45)]
    assert "hi there" in capsys.readouterr().out


def test_interactive_wiring(tmp_path, monkeypatch):
    fake = FakeConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    seen = {}

    async def fake_interactive(conn, session_id=None, **kwargs):
        seen["conn"] = conn
        seen["session_id"] = session_id
        return 0

    monkeypatch.setattr(chat_interactive, "run_interactive", fake_interactive)
    args = cli.build_parser().parse_args(
        ["chat", "--session", "side-1", "--credentials-dir", str(saved_pairing(tmp_path))]
    )
    assert cli.cmd_chat(args) == 0
    assert seen["conn"] is fake
    assert seen["session_id"] == "side-1"
