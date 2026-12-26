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

"""File reads and chunked writes, adapted from the Muse Gadget SDK's
``musegadget.fileops`` for Windows.

The SDK version runs in a child process started as an unprivileged command
account, and guards every step against shared-directory races with POSIX
ownership, ACL and link checks. This harness runs as the signed-in Windows
user instead (there is no separate command account on Windows), so:

* access is bounded by that user's own permissions, not by a service
  account's;
* the POSIX private-directory / ACL / setgid checks have no Windows
  equivalent and are skipped — the checks that *do* carry over are kept:
  the target must be an absolute path, a write never follows a symlink at
  the target, chunks are written to a fresh temp file in the target
  directory and published atomically with ``os.replace`` once the final
  chunk arrives and its SHA-256 (when given) matches.

Public API (same request/response shape as the SDK, minus the POSIX-only
fields): :func:`read`, :func:`write`, :func:`drop`, plus the plain helpers
:func:`read_bytes` and :func:`atomic_write` used by ``commands.py``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys

MAX_CHUNK_BYTES = 64 * 1024
UPLOAD = "_upload"   # the write's file between chunks, kept by the service: {"dir", "name", "file", "sub"}
NAME = "_name"       # the name a first chunk makes its file under, chosen by the service
LEFT = "_left"       # in a completed result: the write's own name couldn't be removed
MAYBE = "_maybe"     # in a failed result: whether the file was published couldn't be told
NO_WRITE = "no write in progress; start at offset 0"

_PREFIX = ".musegadget-"


class FileOpError(Exception):
    """A file operation failed; the message is safe to show to the caller."""


class NotWritten(FileOpError):
    """The write was refused or failed before anything was published."""


class MaybePublished(FileOpError):
    """The write may have been published; the caller cannot safely retry it."""

    def __init__(self, record: dict) -> None:
        super().__init__("the write may already have been published")
        self.record = record


class _Unsure(Exception):
    pass


# -- paths -------------------------------------------------------------------

def _require_absolute(path: object) -> str:
    if not isinstance(path, str) or not path:
        raise NotWritten("path must be a non-empty string")
    if not os.path.isabs(path):
        raise NotWritten("path must be absolute")
    return path


def _norm(path: str) -> str:
    """One spelling per path: repeated separators and ``.`` parts folded away."""
    return os.path.normpath(path)


def new_name() -> str:
    return _PREFIX + secrets.token_hex(8)


# In-progress chunked writes, keyed by normalised target path. Each record
# is {"dir": target dir, "name": temp name, "file": temp path,
# "offset": next byte offset, "sha256": hasher or None}.
_UPLOADS: dict[str, dict] = {}


def _check_target(path: str) -> None:
    """Refuse to publish through a symlink at the target itself."""
    if os.path.islink(path):
        raise NotWritten("refusing to write through a symlink")


def _temp_path(directory: str) -> str:
    return os.path.join(directory, new_name())


# -- plain helpers (used by commands.py) -------------------------------------

def read_bytes(path: str, *, offset: int = 0, limit: int | None = None) -> tuple[bytes, int, bool]:
    """(data, file size, eof) for ``path`` starting at ``offset``."""
    path = _require_absolute(path)
    if offset < 0:
        raise FileOpError("offset must not be negative")
    if limit is not None and limit < 0:
        raise FileOpError("limit must not be negative")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(MAX_CHUNK_BYTES if limit is None else limit)
    except OSError as exc:
        raise FileOpError(f"cannot read {path}: {exc.strerror or exc}") from None
    return data, size, offset + len(data) >= size


def atomic_write(path: str, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (temp file + os.replace)."""
    path = _require_absolute(path)
    _check_target(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp = _temp_path(directory)
    try:
        with open(temp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass  # Windows ACLs don't map to POSIX modes; the profile dir is private.
        os.replace(temp, path)
    except OSError as exc:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise NotWritten(f"cannot write {path}: {exc.strerror or exc}") from None


# -- JSON request API (SDK-compatible shape) ---------------------------------

def read(request: dict) -> dict:
    """Read a chunk: {"path", "offset"?, "limit"?} -> base64 data + eof."""
    try:
        path = _require_absolute(request.get("path"))
        offset = request.get("offset", 0)
        limit = request.get("limit", MAX_CHUNK_BYTES)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise FileOpError("offset must be a non-negative integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 0 < limit <= MAX_CHUNK_BYTES:
            raise FileOpError(f"limit must be 1..{MAX_CHUNK_BYTES}")
        data, size, eof = read_bytes(path, offset=offset, limit=limit)
        return {
            "ok": True,
            "payload": {
                "data_base64": base64.b64encode(data).decode("ascii"),
                "offset": offset,
                "size": size,
                "eof": eof,
            },
        }
    except FileOpError as exc:
        return {"ok": False, "error": str(exc)}


def write(request: dict) -> dict:
    """Write a chunk: {"path", "offset", "data_base64", "final"?, "sha256"?}.

    Chunks must arrive in order from offset 0. The final chunk publishes
    the temp file atomically with ``os.replace``; when ``sha256`` is given
    it must match the whole file or nothing is published.
    """
    try:
        path = _require_absolute(request.get("path"))
        _check_target(path)
        offset = request.get("offset", 0)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise FileOpError("offset must be a non-negative integer")
        raw = request.get("data_base64", "")
        if not isinstance(raw, str):
            raise FileOpError("data_base64 must be a string")
        try:
            data = base64.b64decode(raw, validate=True)
        except ValueError:
            raise FileOpError("data_base64 is not valid base64") from None
        if len(data) > MAX_CHUNK_BYTES:
            raise FileOpError(f"chunk must be at most {MAX_CHUNK_BYTES} bytes")
        final = bool(request.get("final", False))
        want_sha = request.get("sha256")
        if want_sha is not None and not isinstance(want_sha, str):
            raise FileOpError("sha256 must be a hex string")

        key = _norm(path)
        upload = _UPLOADS.get(key)
        if upload is None:
            if offset != 0:
                return {"ok": False, "error": NO_WRITE}
            directory = os.path.dirname(path)
            os.makedirs(directory, exist_ok=True)
            temp = _temp_path(directory)
            upload = {
                "dir": directory, "name": os.path.basename(temp), "file": temp,
                "offset": 0, "sha256": hashlib.sha256(),
            }
            _UPLOADS[key] = upload
            # Create the temp file at once so a later chunk finds it.
            open(temp, "wb").close()
        if offset != upload["offset"]:
            return {
                "ok": False, "error": f"expected offset {upload['offset']}",
                "retry": True,
            }
        try:
            with open(upload["file"], "ab") as fh:
                fh.write(data)
        except OSError as exc:
            raise NotWritten(f"cannot write {path}: {exc.strerror or exc}") from None
        upload["offset"] += len(data)
        upload["sha256"].update(data)
        if not final:
            return {"ok": True, "payload": {"offset": upload["offset"], "published": False}}
        digest = upload["sha256"].hexdigest()
        if want_sha is not None and want_sha.lower() != digest:
            _drop_upload(key, upload)
            raise NotWritten("sha256 mismatch; nothing was published")
        try:
            os.replace(upload["file"], path)
        except OSError as exc:
            raise MaybePublished({"path": path, "offset": upload["offset"]}) from None
        finally:
            _UPLOADS.pop(key, None)
        return {
            "ok": True,
            "payload": {"offset": upload["offset"], "published": True, "sha256": digest},
        }
    except NotWritten as exc:
        return {"ok": False, "error": str(exc)}
    except MaybePublished as exc:
        return {"ok": False, "error": str(exc), MAYBE: True}
    except FileOpError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "error": f"cannot write: {exc.strerror or exc}"}


def _drop_upload(key: str, upload: dict) -> None:
    _UPLOADS.pop(key, None)
    try:
        os.unlink(upload["file"])
    except OSError:
        pass


def drop(request: dict) -> dict:
    """Abandon an in-progress chunked write and remove its temp file."""
    try:
        path = _require_absolute(request.get("path"))
    except FileOpError as exc:
        return {"ok": False, "error": str(exc)}
    upload = _UPLOADS.pop(_norm(path), None)
    if upload is None:
        return {"ok": False, "error": NO_WRITE}
    try:
        os.unlink(upload["file"])
    except OSError:
        pass
    return {"ok": True, "payload": {"dropped": True}}


def main() -> int:
    """JSON request on stdin, JSON result on stdout (SDK fileops child mode)."""
    try:
        request = json.load(sys.stdin)
    except ValueError:
        print(json.dumps({"ok": False, "error": "request is not JSON"}))
        return 1
    if not isinstance(request, dict):
        print(json.dumps({"ok": False, "error": "request must be an object"}))
        return 1
    op = request.get("op")
    result = {"read": read, "write": write, "drop": drop}.get(op)
    if result is None:
        print(json.dumps({"ok": False, "error": f"unknown op: {op!r}"}))
        return 1
    print(json.dumps(result(request)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
