"""The YOLO gate: flag parsing and the read-only / destructive table."""

from __future__ import annotations

import pytest
from pathlib import Path

from muse_windows_harness import cli, commands, service

READ_ONLY = ["file.read", "file.search", "dir.list"]
DESTRUCTIVE = ["file.write", "file.edit", "file.delete", "shell.run"]


def test_serve_defaults_to_confirm_mode():
    args = cli.build_parser().parse_args(["serve"])
    assert args.yolo is False
    assert args.session is None
    assert args.credentials_dir is None


def test_serve_parses_yolo_session_and_credentials_dir():
    args = cli.build_parser().parse_args(
        ["serve", "--yolo", "--session", "side-1", "--credentials-dir", "C:\\state"]
    )
    assert args.yolo is True
    assert args.session == "side-1"
    assert args.credentials_dir == "C:\\state"


def test_serve_wiring(monkeypatch, capsys):
    seen = {}

    async def fake_serve(*, yolo=False, session_id=None, credentials_dir=None, **kwargs):
        seen.update(yolo=yolo, session_id=session_id, credentials_dir=credentials_dir)
        return 0

    monkeypatch.setattr(service, "serve", fake_serve)
    args = cli.build_parser().parse_args(
        ["serve", "--yolo", "--session", "s1", "--credentials-dir", "/tmp/state"]
    )
    assert cli.cmd_serve(args) == 0
    assert seen == {"yolo": True, "session_id": "s1", "credentials_dir": Path("/tmp/state")}


def _params(tmp_path, name):
    target = tmp_path / "t.txt"
    if name == "file.read":
        target.write_text("hello\n", encoding="utf-8")
        return {"path": str(target)}
    if name == "file.write":
        return {"path": str(target), "content": "new\n"}
    if name == "file.edit":
        target.write_text("old\n", encoding="utf-8")
        return {"path": str(target), "old_text": "old", "new_text": "new"}
    if name == "file.delete":
        target.write_text("x", encoding="utf-8")
        return {"path": str(target)}
    if name == "file.search":
        target.write_text("hello\n", encoding="utf-8")
        return {"pattern": "hello", "root": str(tmp_path)}
    if name == "dir.list":
        return {"path": str(tmp_path)}
    if name == "shell.run":
        return {"command": "echo hi"}
    raise AssertionError(name)


@pytest.mark.parametrize("name", READ_ONLY)
def test_read_only_commands_run_without_yolo(tmp_path, name):
    assert commands.run_command(name, _params(tmp_path, name))["ok"] is True


@pytest.mark.parametrize("name", DESTRUCTIVE)
def test_destructive_commands_refused_without_yolo(tmp_path, name):
    result = commands.run_command(name, _params(tmp_path, name))
    assert result == {
        "ok": False,
        "error": f"{name} requires --yolo (destructive commands are refused in confirm mode)",
    }
    assert "requires --yolo" in result["error"]


@pytest.mark.parametrize("name", DESTRUCTIVE)
def test_destructive_commands_run_with_yolo(tmp_path, name):
    assert commands.run_command(name, _params(tmp_path, name), yolo=True)["ok"] is True


@pytest.mark.parametrize("name", READ_ONLY + DESTRUCTIVE)
def test_gate_table(tmp_path, name):
    """The full gate table: read-only always, destructive only with yolo."""
    params = _params(tmp_path, name)
    without = commands.run_command(name, params)
    with_yolo = commands.run_command(name, _params(tmp_path, name), yolo=True)
    if name in READ_ONLY:
        assert without["ok"] is True
    else:
        assert without["ok"] is False
        assert "requires --yolo" in without["error"]
    assert with_yolo["ok"] is True


def test_refused_write_leaves_no_file(tmp_path):
    target = tmp_path / "t.txt"
    commands.run_command("file.write", {"path": str(target), "content": "x"})
    assert not target.exists()


def test_refused_shell_run_does_not_execute(tmp_path):
    target = tmp_path / "made.txt"
    touch = f"echo hi > {target}" if target.drive else f"touch {target}"
    result = commands.run_command("shell.run", {"command": touch})
    assert result["ok"] is False
    assert not target.exists()
