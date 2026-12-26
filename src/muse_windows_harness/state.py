"""Saved device state: the pairing ``muse-win-pair pair`` made.

This tool never pairs: it only reads (and, when the device tokens rotate,
rewrites) ``pairing.json`` in the state directory. The default directory is
``%LOCALAPPDATA%\\MuseGadgetPair``; override it with ``MUSEGADGET_STATE_DIR``
(or ``--credentials-dir`` on the CLI).

Files in the state directory (0600 where the platform allows it):

- ``pairing.json`` — the device tokens from pairing, plus the node id they
  were issued for.
- ``sdk_token`` — the SDK token, if the pairing tool saved one here. It is
  only sent with a token refresh, never with chat traffic.
- ``rotation.json`` — the journal of a token rotation that went unanswered:
  the refresh token it presented (as a SHA-256 prefix, never the token) and
  when. A rotation of the same token is held for 5 minutes after that, so a
  retry can't spend the server's one-token grace.
- ``api-token.txt`` — the local API token for ``muse-win-harness api``
  (the desktop app sends it as ``X-Harness-Token``). Random on first use;
  the file is never printed or logged.

Token values are never printed or logged. Only the first 12 characters
(the hint gadgets.muse.ai shows) are stored in ``pairing.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

STATE_DIR_ENV = "MUSEGADGET_STATE_DIR"
SDK_TOKEN_ENV = "MUSEGADGET_SDK_TOKEN"
CUSTOM_SERVER_HOSTS_ENV = "MUSEGADGET_CUSTOM_SERVER_HOSTS"

PAIRING_FILE = "pairing.json"
SDK_TOKEN_FILE = "sdk_token"
ROTATION_FILE = "rotation.json"
API_TOKEN_FILE = "api-token.txt"

# A rotation that may have reached the API with no answer kept holds its
# refresh token this long: the server takes a refresh token one rotation
# behind, never two.
ROTATION_HOLD_S = 300

NODE_ID_RE = re.compile(r"[a-z]+-[0-9a-f]{6}")
_SDK_TOKEN = re.compile(r"^mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")


def custom_server_hosts() -> bool:
    """Whether any server host is accepted (development only)."""
    return os.environ.get(CUSTOM_SERVER_HOSTS_ENV) == "1"


def default_state_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "MuseGadgetPair"
    app_data = os.environ.get("APPDATA")
    if app_data:
        return Path(app_data) / "MuseGadgetPair"
    return Path.home() / ".muse-gadget-pair"


def state_dir() -> Path:
    return Path(os.environ.get(STATE_DIR_ENV) or default_state_dir())


def _make_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass  # Windows ACLs don't map to POSIX modes; the profile dir is private.


def token_hash(token: object) -> str:
    """What names a token in the device's own records: a SHA-256 prefix, never any of its characters."""
    return hashlib.sha256(token.encode()).hexdigest()[:32] if isinstance(token, str) and token else ""


def sdk_token_hint(token: str | None) -> str:
    """The part of an SDK token gadgets.muse.ai shows, or "none" without one."""
    return token[:12] if token else "none"


def sdk_token_fingerprint(token: str | None) -> str:
    """What output may show of an SDK token: its length and a SHA-256 prefix.

    Never any of its characters.
    """
    if not token:
        return "none"
    return f"{len(token)} chars, sha256 {hashlib.sha256(token.encode()).hexdigest()[:8]}"


def is_valid_sdk_token(token: str | None) -> bool:
    return bool(token) and bool(_SDK_TOKEN.fullmatch(token.strip()))


def sdk_token(directory: Path | None = None) -> str | None:
    """The SDK token from $MUSEGADGET_SDK_TOKEN or the state dir, if any.

    Raises ValueError for a token that gadgets.muse.ai could not have issued.
    None when there is none: a refresh goes without it.
    """
    token = os.environ.get(SDK_TOKEN_ENV)
    if not token:
        try:
            token = ((directory or state_dir()) / SDK_TOKEN_FILE).read_text(
                encoding="utf-8"
            ).strip()
        except OSError:
            return None
    if not token:
        return None
    if not _SDK_TOKEN.fullmatch(token):
        raise ValueError(
            "the SDK token is not valid; copy it again from gadgets.muse.ai"
        )
    return token


def load_json(name: str, directory: Path | None = None) -> dict | None:
    path = (directory or state_dir()) / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except PermissionError:
        raise
    except (OSError, ValueError):  # ValueError covers bad JSON and bad UTF-8
        return None
    return data if isinstance(data, dict) else None


def _write_private(path: Path, text: str) -> None:
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_json(name: str, data: dict, directory: Path | None = None) -> None:
    """Atomically write ``data`` as JSON, readable only by the owner.

    A crash or a power cut leaves either the old file or the new one, never a
    partial file. The old pairing therefore stays whole until the rotated
    pair is confirmed valid and saved.
    """
    directory = directory or state_dir()
    _make_dir(directory)
    _write_private(directory / name, json.dumps(data, indent=2))


def delete_json(name: str, directory: Path | None = None) -> bool:
    try:
        os.unlink((directory or state_dir()) / name)
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True


# -- saved pairing ------------------------------------------------------

GONE, VALID, INVALID, UNCLEAR = "gone", "valid", "invalid", "unclear"


def pairing_problem(saved: object) -> str | None:
    """Describe an invalid saved pairing without including credential values."""
    if not isinstance(saved, dict) or not all(
        isinstance(saved.get(key), str) and saved[key].strip()
        for key in ("access_token", "refresh_token")
    ):
        return "Saved pairing lacks device tokens."
    stamp = saved.get("access_token_saved_at", 0)
    if type(stamp) not in (int, float) or not 0 <= stamp < float("inf"):
        return "Saved pairing has an invalid token timestamp."
    node_id = saved.get("node_id")
    if not isinstance(node_id, str) or not NODE_ID_RE.fullmatch(node_id):
        return "Saved pairing names no node id."
    return None


def pairing_state(directory: Path | None = None) -> tuple[str, dict | None]:
    """The saved pairing as every reader takes it: (VALID, pairing);
    (GONE, None) when it is confirmed absent; (INVALID, record) for one the
    service doesn't use; (UNCLEAR, record or None) when it can't be told.
    """
    directory = directory or state_dir()
    try:
        pairing = load_json(PAIRING_FILE, directory)
    except OSError:
        return UNCLEAR, None
    if pairing is None:
        try:
            raw = (directory / PAIRING_FILE).read_bytes()
        except FileNotFoundError:
            return GONE, None
        except OSError:
            return UNCLEAR, None
        try:
            record = json.loads(raw.decode("utf-8"))
        except ValueError:
            return INVALID, None
        return (UNCLEAR if isinstance(record, dict) else INVALID), None
    return (VALID if pairing_problem(pairing) is None else INVALID), pairing


# -- rotation journal ---------------------------------------------------

def begin_rotation(pairing: dict, directory: Path | None = None) -> bool:
    """Journal a token rotation before its request goes.

    Returns whether this pairing's refresh token was journalled already (an
    earlier rotation of it was cut short, or had no answer). Raises OSError
    when the journal can't be saved: a rotation that can't journal couldn't
    save its pair either, so it doesn't start.
    """
    directory = directory or state_dir()
    if rotation_journaled(pairing, directory):
        return True
    save_json(
        ROTATION_FILE,
        {
            "refresh_token_hash": token_hash(pairing.get("refresh_token")),
            "started_at": int(time.time()),
        },
        directory,
    )
    return False


def rotation_journaled(pairing: object, directory: Path | None = None) -> bool:
    """Whether a rotation that presented this pairing's refresh token was cut
    short or had no answer: the journal names that token. One that can't be
    read names none."""
    record = load_json(ROTATION_FILE, directory)
    token = pairing.get("refresh_token") if isinstance(pairing, dict) else None
    return bool(record and token and record.get("refresh_token_hash") == token_hash(token))


def rotation_held(pairing: dict, directory: Path | None = None) -> bool:
    """Whether the journal still holds this pairing's refresh token: a
    rotation of it went unanswered less than ROTATION_HOLD_S ago."""
    record = load_json(ROTATION_FILE, directory)
    if not record or not isinstance(record, dict):
        return False
    if record.get("refresh_token_hash") != token_hash(pairing.get("refresh_token")):
        return False
    started = record.get("started_at")
    if type(started) not in (int, float):
        return True
    return time.time() - started < ROTATION_HOLD_S


def end_rotation(directory: Path | None = None) -> None:
    """Close the journal: the rotated pair is saved, or the request provably
    never used the token."""
    delete_json(ROTATION_FILE, directory)


# -- local API token ------------------------------------------------------

def api_token(directory: Path | None = None) -> str | None:
    """The saved local API token, or None when there is none yet."""
    try:
        token = ((directory or state_dir()) / API_TOKEN_FILE).read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return None
    return token or None


def get_or_create_api_token(directory: Path | None = None) -> str:
    """The local API token, creating and saving a random one on first use.

    The token is the only thing that guards the local API (it binds to
    127.0.0.1 only), so it is written 0600 like the pairing. The value is
    never logged; the caller decides whether to show it to the user.
    """
    directory = directory or state_dir()
    token = api_token(directory)
    if token:
        return token
    token = secrets.token_urlsafe(32)
    _make_dir(directory)
    _write_private(directory / API_TOKEN_FILE, token + "\n")
    return token
