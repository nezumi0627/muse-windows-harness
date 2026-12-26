"""commands.py: every command against a temporary directory."""

from __future__ import annotations

import os

import pytest

from muse_windows_harness import commands



def _path(tmp_path, name="a.txt"):
    return str(tmp_path / name)


def test_file_write_then_read(tmp_path):
    path = _path(tmp_path)
    assert commands.run_command("file.write", {"path": path, "content": "hello\n"}, yolo=True)["ok"]
    result = commands.run_command("file.read", {"path": path})
    assert result == {"ok": True, "payload": {"content": "hello\n", "path": path}}


def test_file_write_creates_parent_dirs(tmp_path):
    path = str(tmp_path / "deep" / "down" / "b.txt")
    assert commands.run_command("file.write", {"path": path, "content": "x"}, yolo=True)["ok"]
    assert open(path, encoding="utf-8").read() == "x"


def test_file_write_is_atomic_no_temp_left(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "x"}, yolo=True)
    assert list(tmp_path.glob(".*.tmp")) == []
    assert list(tmp_path.glob(".musegadget-*")) == []


def test_file_read_missing_file_fails(tmp_path):
    result = commands.run_command("file.read", {"path": _path(tmp_path, "nope.txt")})
    assert result["ok"] is False
    assert "cannot read" in result["error"]


def test_file_read_refuses_binary(tmp_path):
    path = _path(tmp_path, "bin.dat")
    open(path, "wb").write(b"\x00\x01\x02binary")
    result = commands.run_command("file.read", {"path": path})
    assert result["ok"] is False
    assert "binary" in result["error"]


def test_file_read_requires_absolute_path(tmp_path):
    result = commands.run_command("file.read", {"path": "relative.txt"})
    assert result["ok"] is False
    assert "absolute" in result["error"]


def test_file_edit_replaces_once(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "one two one\n"}, yolo=True)
    # "two" occurs once; "one" occurs twice.
    assert commands.run_command(
        "file.edit", {"path": path, "old_text": "two", "new_text": "2"}, yolo=True
    )["ok"]
    assert open(path, encoding="utf-8").read() == "one 2 one\n"


def test_file_edit_not_found_fails(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "abc\n"}, yolo=True)
    result = commands.run_command(
        "file.edit", {"path": path, "old_text": "zzz", "new_text": "q"}, yolo=True
    )
    assert result["ok"] is False
    assert "not found" in result["error"]
    assert open(path, encoding="utf-8").read() == "abc\n"


def test_file_edit_ambiguous_fails(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "a a a\n"}, yolo=True)
    result = commands.run_command(
        "file.edit", {"path": path, "old_text": "a", "new_text": "b"}, yolo=True
    )
    assert result["ok"] is False
    assert "3 times" in result["error"]
    assert open(path, encoding="utf-8").read() == "a a a\n"


def test_file_delete(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "x"}, yolo=True)
    assert commands.run_command("file.delete", {"path": path}, yolo=True) == {
        "ok": True, "payload": {"deleted": True, "path": path},
    }
    assert not os.path.exists(path)
    assert commands.run_command("file.delete", {"path": path}, yolo=True)["ok"] is False


def test_file_search_finds_matches(tmp_path):
    (tmp_path / "one.py").write_text("hello world\nbye\n", encoding="utf-8")
    (tmp_path / "two.txt").write_text("hello again\n", encoding="utf-8")
    (tmp_path / "three.py").write_text("nothing here\n", encoding="utf-8")
    result = commands.run_command(
        "file.search",
        {"pattern": "hello", "root": str(tmp_path), "glob": "*.py"},
    )
    assert result["ok"] is True
    hits = result["payload"]["results"]
    assert len(hits) == 1
    assert hits[0]["path"].endswith("one.py")
    assert hits[0]["line"] == 1
    assert hits[0]["text"] == "hello world"


def test_file_search_missing_root_fails(tmp_path):
    result = commands.run_command(
        "file.search", {"pattern": "x", "root": str(tmp_path / "nope")}
    )
    assert result["ok"] is False


def test_dir_list(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    result = commands.run_command("dir.list", {"path": str(tmp_path)})
    assert result["ok"] is True
    entries = result["payload"]["entries"]
    assert entries[0] == {"name": "sub", "type": "dir"}
    assert {"name": "f.txt", "type": "file"} in entries


def test_dir_list_not_a_directory(tmp_path):
    path = _path(tmp_path)
    commands.run_command("file.write", {"path": path, "content": "x"}, yolo=True)
    result = commands.run_command("dir.list", {"path": path})
    assert result["ok"] is False
    assert "not a directory" in result["error"]


def test_shell_run_echo():
    result = commands.run_command("shell.run", {"command": "echo hello"}, yolo=True)
    assert result["ok"] is True
    assert result["payload"]["exit_code"] == 0
    assert "hello" in result["payload"]["stdout"]
    assert result["payload"]["timed_out"] is False


def test_shell_run_exit_code():
    command = "exit 3" if os.name == "nt" else "exit 3"
    result = commands.run_command("shell.run", {"command": command}, yolo=True)
    assert result["ok"] is True
    assert result["payload"]["exit_code"] == 3


def test_shell_run_timeout_kills_the_process():
    result = commands.run_command(
        "shell.run", {"command": "ping -n 30 127.0.0.1" if os.name == "nt" else "sleep 30", "timeout_s": 1},
        yolo=True,
    )
    assert result["ok"] is True
    assert result["payload"]["timed_out"] is True


def test_unknown_command_fails():
    result = commands.run_command("nope.nope", {}, yolo=True)
    assert result["ok"] is False
    assert "unknown command" in result["error"]


def test_specs_match_commands():
    specs = commands.specs()
    assert set(specs) == set(commands.COMMANDS)
    for name, spec in specs.items():
        assert spec["description"]
        assert set(spec["required"]) == set(commands.COMMANDS[name]["required"])
