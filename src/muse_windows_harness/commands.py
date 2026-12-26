"""The commands a Muse can invoke on this Windows PC.

The registry (``COMMANDS``) and the runner (:func:`run_command`) are the
harness's whole command surface. ``specs()`` turns the registry into the
``commands_v2`` map ``link.register`` takes; ``service.py`` registers
exactly these, nothing else.

YOLO gate (enforced here, in :func:`run_command`, so no caller can skip
it): with ``yolo=False`` (the default) only the read-only commands run —
``file.read``, ``file.search`` and ``dir.list``. The destructive ones —
``file.write``, ``file.edit``, ``file.delete`` and ``shell.run`` — are
refused with ``{"ok": False, "error": "...requires --yolo..."}``. With
``yolo=True`` everything runs. The gate is per call, not per process: the
service reads a shared flag at each invoke, so the local API can flip
the mode while the service runs and the flip applies to the next invoke.

File reads/writes go through the vendored ``fileops`` (atomic publish,
absolute-path and symlink checks); ``file.edit``, ``file.search`` and
``dir.list`` are plain implementations here, and ``shell.run`` goes
through the vendored ``Executor`` (``cmd.exe /c`` on Windows).
"""

from __future__ import annotations

import base64
import fnmatch
import glob as globmod
import logging
import os
from pathlib import Path

from muse_windows_harness._vendor import executor as _executor_mod
from muse_windows_harness._vendor import fileops

log = logging.getLogger(__name__)

MAX_READ_BYTES = 64 * 1024
MAX_SEARCH_RESULTS = 100
MAX_LIST_ENTRIES = 1000
MAX_SEARCH_FILE_BYTES = 1024 * 1024
YOLO_REQUIRED = "requires --yolo"

READ_ONLY = frozenset({"file.read", "file.search", "dir.list"})
DESTRUCTIVE = frozenset({"file.write", "file.edit", "file.delete", "shell.run"})

COMMANDS: dict[str, dict] = {
    "file.read": {
        "description": "Read a text file (up to 64 KiB). Binary files are refused.",
        "params": {
            "path": {"type": "string", "description": "Absolute path to read."},
        },
        "required": ["path"],
    },
    "file.write": {
        "description": "Write a text file atomically (temp file + replace). Creates parent directories.",
        "params": {
            "path": {"type": "string", "description": "Absolute path to write."},
            "content": {"type": "string", "description": "Text content to write."},
        },
        "required": ["path", "content"],
    },
    "file.edit": {
        "description": "Replace old_text with new_text in a text file. The match must occur exactly once.",
        "params": {
            "path": {"type": "string", "description": "Absolute path to edit."},
            "old_text": {"type": "string", "description": "Text to find (exact match)."},
            "new_text": {"type": "string", "description": "Replacement text."},
        },
        "required": ["path", "old_text", "new_text"],
    },
    "file.delete": {
        "description": "Delete a file.",
        "params": {
            "path": {"type": "string", "description": "Absolute path to delete."},
        },
        "required": ["path"],
    },
    "file.search": {
        "description": "Find files by name (glob) under root and grep their contents for pattern.",
        "params": {
            "pattern": {"type": "string", "description": "Text to search for in file contents."},
            "root": {"type": "string", "description": "Absolute directory to search under."},
            "glob": {"type": "string", "description": "Filename glob, e.g. *.py. Default: *."},
        },
        "required": ["pattern", "root"],
    },
    "dir.list": {
        "description": "List the entries of a directory.",
        "params": {
            "path": {"type": "string", "description": "Absolute directory path."},
        },
        "required": ["path"],
    },
    "shell.run": {
        "description": (
            "Run a shell command on this Windows device with cmd.exe and return "
            "its stdout, stderr and exit code. Output over 96 KiB per stream is truncated."
        ),
        "params": {
            "command": {"type": "string", "description": "Shell command line to run."},
            "timeout_s": {"type": "number", "description": "Kill the command after this long. Default 120, max 600."},
        },
        "required": ["command"],
    },
}


def specs() -> dict[str, dict]:
    """The command specs for link.register (commands_v2)."""
    out = {}
    for name, spec in COMMANDS.items():
        entry = {"description": spec["description"], "required": {}, "optional": {}}
        for param, detail in spec["params"].items():
            slot = "required" if param in spec.get("required", []) else "optional"
            entry[slot][param] = detail
        out[name] = entry
    return out


_EXECUTOR = _executor_mod.Executor()


def _need(params: dict, *names: str) -> str | None:
    for name in names:
        value = params.get(name)
        if not isinstance(value, str) or not value:
            return f"{name} must be a non-empty string"
    return None


def _read_text(path: str) -> tuple[str | None, str | None]:
    """(text, error): read a file as UTF-8 text, refusing binary content."""
    try:
        data, _size, _eof = fileops.read_bytes(path, limit=MAX_READ_BYTES)
    except fileops.FileOpError as exc:
        return None, str(exc)
    if b"\x00" in data:
        return None, f"refusing to read a binary file: {path}"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"refusing to read a non-UTF-8 file: {path}"


def _cmd_file_read(params: dict) -> dict:
    if (err := _need(params, "path")) is not None:
        return {"ok": False, "error": err}
    text, err = _read_text(params["path"])
    if err is not None:
        return {"ok": False, "error": err}
    return {"ok": True, "payload": {"content": text, "path": params["path"]}}


def _cmd_file_write(params: dict) -> dict:
    if (err := _need(params, "path", "content")) is not None:
        return {"ok": False, "error": err}
    data = params["content"].encode("utf-8")
    result = fileops.write({
        "path": params["path"],
        "offset": 0,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "final": True,
    })
    if not result.get("ok"):
        return result
    return {"ok": True, "payload": {"path": params["path"], "bytes": len(data)}}


def _cmd_file_edit(params: dict) -> dict:
    if (err := _need(params, "path", "old_text", "new_text")) is not None:
        return {"ok": False, "error": err}
    text, err = _read_text(params["path"])
    if err is not None:
        return {"ok": False, "error": err}
    count = text.count(params["old_text"])
    if count == 0:
        return {"ok": False, "error": "old_text not found in the file"}
    if count > 1:
        return {"ok": False, "error": f"old_text occurs {count} times; refusing an ambiguous edit"}
    new_text = text.replace(params["old_text"], params["new_text"], 1)
    return _cmd_file_write({"path": params["path"], "content": new_text})


def _cmd_file_delete(params: dict) -> dict:
    if (err := _need(params, "path")) is not None:
        return {"ok": False, "error": err}
    return _EXECUTOR.file_op("delete", params)


def _cmd_file_search(params: dict) -> dict:
    if (err := _need(params, "pattern", "root")) is not None:
        return {"ok": False, "error": err}
    pattern = params["pattern"]
    root = params["root"]
    pattern_glob = params.get("glob") or "*"
    if not isinstance(pattern_glob, str):
        return {"ok": False, "error": "glob must be a string"}
    if not os.path.isabs(root):
        return {"ok": False, "error": "root must be an absolute path"}
    if not os.path.isdir(root):
        return {"ok": False, "error": f"no such directory: {root}"}
    results: list[dict] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".venv", "node_modules")]
        for filename in filenames:
            if not fnmatch.fnmatch(filename, pattern_glob):
                continue
            full = os.path.join(dirpath, filename)
            try:
                if os.path.getsize(full) > MAX_SEARCH_FILE_BYTES:
                    continue
                with open(full, "rb") as fh:
                    data = fh.read(MAX_SEARCH_FILE_BYTES)
            except OSError:
                continue
            if b"\x00" in data[:4096]:
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern in line:
                    results.append({"path": full, "line": lineno, "text": line.strip()[:500]})
                    if len(results) >= MAX_SEARCH_RESULTS:
                        truncated = True
                        break
            if truncated:
                break
        if truncated:
            break
    return {"ok": True, "payload": {"results": results, "truncated": truncated}}


def _cmd_dir_list(params: dict) -> dict:
    if (err := _need(params, "path")) is not None:
        return {"ok": False, "error": err}
    path = params["path"]
    if not os.path.isabs(path):
        return {"ok": False, "error": "path must be an absolute path"}
    try:
        entries = []
        with os.scandir(path) as it:
            for entry in it:
                entries.append({
                    "name": entry.name,
                    "type": "dir" if entry.is_dir(follow_symlinks=False) else "file",
                })
                if len(entries) >= MAX_LIST_ENTRIES:
                    break
    except FileNotFoundError:
        return {"ok": False, "error": f"no such directory: {path}"}
    except NotADirectoryError:
        return {"ok": False, "error": f"not a directory: {path}"}
    except OSError as exc:
        return {"ok": False, "error": f"cannot list {path}: {exc.strerror or exc}"}
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"ok": True, "payload": {"path": path, "entries": entries}}


def _cmd_shell_run(params: dict) -> dict:
    command = params.get("command")
    if not isinstance(command, str) or not command.strip():
        return {"ok": False, "error": "command must be a non-empty string"}
    timeout_s = params.get("timeout_s")
    timeout_ms = None
    if timeout_s is not None:
        if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool):
            return {"ok": False, "error": "timeout_s must be a number"}
        timeout_ms = int(timeout_s * 1000)
    return _EXECUTOR.system_run(params, timeout_ms)


_HANDLERS = {
    "file.read": _cmd_file_read,
    "file.write": _cmd_file_write,
    "file.edit": _cmd_file_edit,
    "file.delete": _cmd_file_delete,
    "file.search": _cmd_file_search,
    "dir.list": _cmd_dir_list,
    "shell.run": _cmd_shell_run,
}


def run_command(name: str, params: dict, *, yolo: bool = False) -> dict:
    """Run one registered command.

    Unknown names fail. With ``yolo=False`` only the read-only commands
    run; destructive ones are refused with an error naming ``--yolo``.
    Never raises for a bad command or bad params.
    """
    if not isinstance(params, dict):
        return {"ok": False, "error": "params must be an object"}
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"ok": False, "error": f"unknown command: {name}"}
    if not yolo and name in DESTRUCTIVE:
        return {
            "ok": False,
            "error": f"{name} requires --yolo (destructive commands are refused in confirm mode)",
        }
    try:
        return handler(params)
    except Exception as exc:  # noqa: BLE001 - invoke boundary: never raise
        log.warning("command %s failed: %s", name, type(exc).__name__)
        return {"ok": False, "error": "command failed"}
