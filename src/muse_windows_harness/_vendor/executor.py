# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The commands a Muse can invoke on this device, adapted from the Muse
Gadget SDK's ``musegadget.executor`` for Windows.

Windows changes from the SDK version (Linux):

* No ``run_as`` account: Windows has no separate unprivileged command
  account here, so commands run as the signed-in user the harness runs as.
  The ``pwd`` / setuid / ``drop-in commands`` machinery is gone; there is
  no privilege separation to preserve, and the YOLO gate in ``commands.py``
  is the control instead.
* Shell commands run through ``cmd.exe /c`` (``/bin/sh -c`` on non-Windows,
  so the same code is testable on Linux) instead of bash, with a new
  process group; a timeout kills the whole tree (``taskkill /F /T`` on
  Windows, the process group on POSIX).
* File operations delegate to the vendored :mod:`fileops` (chunked,
  atomic-publish writes) instead of a child process.
* The chunked-upload bookkeeping (``ADMITTED`` generation, ``UPLOAD``
  table, ``_settle``/``_drop``) lives in ``fileops`` in simplified form;
  this executor keeps only the per-command timeout / output clipping.

Public API: :func:`ok`, :func:`error`, :class:`Executor` with
:meth:`Executor.specs`, :meth:`Executor.run`, :meth:`Executor.system_run`,
:meth:`Executor.file_op`, and :func:`device_health`.
"""

from __future__ import annotations

import logging
import os
import platform
import subprocess
import sys
import time
from typing import Iterable

from muse_windows_harness import __version__
from muse_windows_harness._vendor import fileops

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
# How long to wait for output after killing a timed-out command.
KILL_GRACE_S = 2
# The control stream accepts at most 256 KiB per message from the device;
# leave room for the JSON envelope and escaping.
MAX_OUTPUT_BYTES = 96 * 1024
SAFE_PATH = r"C:\Windows\System32;C:\Windows" if os.name == "nt" else "/usr/bin:/bin"


def ok(payload: dict) -> dict:
    return {"ok": True, "payload": payload}


def error(message: str) -> dict:
    return {"ok": False, "error": message}


def _clip(data: bytes) -> tuple[str, bool]:
    """Decode output, clipping at MAX_OUTPUT_BYTES (UTF-8, lossy tail)."""
    if len(data) > MAX_OUTPUT_BYTES:
        return data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"), True
    return data.decode("utf-8", errors="replace"), False


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a timed-out command and its children, best effort."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _shell_argv(command: str) -> list[str]:
    if os.name == "nt":
        return ["cmd.exe", "/c", command]
    return ["/bin/sh", "-c", command]


COMMAND_SPECS = {
    "shell.run": {
        "description": (
            "Run a shell command on this Windows device with cmd.exe and return "
            "its stdout, stderr and exit code. Output over 96 KiB per stream is "
            "truncated."
        ),
        "required": {
            "command": {"type": "string", "description": "Shell command line to run."},
        },
        "optional": {
            "cwd": {"type": "string", "description": "Working directory. Default: the harness working directory."},
            "timeout_s": {"type": "integer", "description": "Kill the command after this long. Default 120, max 600."},
        },
        "timeout_ms": MAX_TIMEOUT_S * 1000 + 5000,
    },
    "file.read": {
        "description": "Read up to 64 KiB of a file, base64-encoded. Call again with next_offset until eof.",
        "required": {
            "path": {"type": "string", "description": "Absolute path."},
        },
        "optional": {
            "offset": {"type": "integer", "description": "Byte offset. Default 0."},
            "limit": {"type": "integer", "description": "Max bytes, up to 65536."},
        },
    },
    "file.write": {
        "description": (
            "Write a file in chunks of up to 64 KiB (base64). Start at offset 0, "
            "send chunks in order, and set final=true on the last one; the file "
            "is published atomically once the final chunk arrives."
        ),
        "required": {
            "path": {"type": "string", "description": "Absolute path."},
            "data_base64": {"type": "string", "description": "Base64 chunk."},
        },
        "optional": {
            "offset": {"type": "integer", "description": "Byte offset. Default 0."},
            "final": {"type": "boolean", "description": "Last chunk; publish the file. Default false."},
            "sha256": {"type": "string", "description": "Hex SHA-256 the whole file must match (final chunk)."},
        },
    },
    "file.delete": {
        "description": "Delete a file.",
        "required": {
            "path": {"type": "string", "description": "Absolute path."},
        },
    },
}


class Executor:
    """Runs shell commands and file operations as the harness user."""

    def __init__(self, *, cwd: str | None = None) -> None:
        self.cwd = cwd

    def specs(self, *, node_id: str = "", display_name: str = "",
              version: str = __version__) -> dict:
        """The command specs for link.register (commands_v2)."""
        return dict(COMMAND_SPECS)

    def run(self, command: str, params: dict, timeout_ms: int | None = None, *,
            yolo: bool = True) -> dict:
        """Run one registered command; unknown names fail, never raise."""
        try:
            if command in ("shell.run", "system.run"):
                return self.system_run(params, timeout_ms)
            if command in ("file.read", "file.write", "file.delete"):
                return self.file_op(command.split(".", 1)[1], params)
            return error(f"unknown command: {command}")
        except Exception as exc:  # noqa: BLE001 - invoke boundary: never raise
            log.warning("command %s failed: %s", command, type(exc).__name__)
            return error("command failed")

    def system_run(self, params: dict, timeout_ms: int | None = None) -> dict:
        """Run ``params["command"]`` via cmd.exe; stdout/stderr/exit code."""
        command = params.get("command")
        if not isinstance(command, str) or not command.strip():
            return error("command must be a non-empty string")
        cwd = params.get("cwd", self.cwd)
        if cwd is not None and not isinstance(cwd, str):
            return error("cwd must be a string")
        timeout_s = DEFAULT_TIMEOUT_S
        if timeout_ms is not None:
            try:
                timeout_s = float(timeout_ms) / 1000
            except (TypeError, ValueError):
                return error("timeout_ms must be a number")
            if timeout_s <= 0:
                return error("timeout_ms must be positive")
            timeout_s = min(timeout_s, MAX_TIMEOUT_S)
        if isinstance(params.get("timeout_s"), (int, float)) and not isinstance(params.get("timeout_s"), bool):
            timeout_s = min(max(float(params["timeout_s"]), 1), MAX_TIMEOUT_S)
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(
                _shell_argv(command),
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
        except (OSError, ValueError) as exc:
            return error(f"could not start the command: {exc.strerror or exc}")
        timed_out = False
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
        stdout, trunc_out = _clip(out or b"")
        stderr, trunc_err = _clip(err or b"")
        return ok({
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": proc.returncode if proc.returncode is not None else -1,
            "timed_out": timed_out,
            "truncated": trunc_out or trunc_err,
        })

    def file_op(self, op: str, params: dict, options: dict | None = None,
                gate=None) -> dict:
        """A file operation via the vendored fileops (read / write / delete)."""
        if op == "read":
            return fileops.read(params)
        if op == "write":
            return fileops.write(params)
        if op == "delete":
            path = params.get("path")
            try:
                path = fileops._require_absolute(path)
            except fileops.FileOpError as exc:
                return error(str(exc))
            if os.path.islink(path):
                return error("refusing to delete through a symlink")
            try:
                os.unlink(path)
            except FileNotFoundError:
                return error(f"no such file: {path}")
            except IsADirectoryError:
                return error(f"not a file: {path}")
            except OSError as exc:
                return error(f"cannot delete {path}: {exc.strerror or exc}")
            return ok({"deleted": True, "path": path})
        return error(f"unknown file operation: {op}")


def device_health() -> dict:
    """This PC at a glance (no secrets, no paths)."""
    return {
        "platform": sys.platform,
        "os": platform.system(),
        "os_version": platform.version(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "harness_version": __version__,
    }
