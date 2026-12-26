#!/usr/bin/env python3
"""Re-vendor the Muse Gadget SDK into muse-windows-harness.

Fetches ``facebookincubator/muse-gadget-sdk`` at pinned commit 1c26f96
(``linux/src/musegadget/``) via ``gh api`` and copies it into
``src/muse_windows_harness/_vendor/``, applying only the import rewrites
listed in VENDORING.md. Run from the repo root:

    python vendor.py [--stage DIR]

With ``--stage DIR`` (or ``MUSE_VENDOR_STAGE``), files are copied from a
local staging directory instead of being fetched from GitHub; each staged
file is still verified against its pinned git blob SHA below.

Files this script deliberately does NOT touch:
  * ``executor.py`` / ``fileops.py`` / ``service.py`` / ``commands.py`` --
    owned by another assignee (Windows adaptation in progress).
  * ``tls.py`` -- the package-level ``muse_windows_harness/tls.py``
    (Windows) already exists.
  * ``config.py`` -- replaced by ``muse_windows_harness/state.py``.
  * The already-vendored, Windows-applied files (``link_client.py``,
    ``muse_api.py``, ``muse_turn.py``, ``streaming.py``,
    ``device_guide.py``, ``server_hosts.py``, ``noise/*`` and
    ``_vendor/__init__.py``) -- overwriting them would destroy the
    Windows adaptations. Their originals are fetched only to diff
    against, never written.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMMIT = "1c26f96"
REPO = "facebookincubator/muse-gadget-sdk"
BASE = "linux/src/musegadget"
ROOT = Path(__file__).resolve().parent
DEST = ROOT / "src" / "muse_windows_harness" / "_vendor"

# relpath -> git blob SHA at COMMIT. Verified with `gh api .../git/blobs/<sha>`
# (SHA-1 of "blob <len>\\0" + content). SHA-256 of each file is in VENDORING.md.
BLOBS = {
    "__main__.py": "b8c34959da117984f08fca171f004dcb73114d93",
    "ble_framing.py": "770d759ff56c09c043eed5cf5831773621cdf2e0",
    "ble_server.py": "c05321dd7fcb044b23e30a44973312de6ae32b01",
    "ble_setup.py": "47ed155a0013604b0bed18a7e6ac7d3993f6883a",
    "cli.py": "7f5ea73b3cdc14cc369c49395c839ae309f1c03d",
    "data/guide.md": "73fe603987340b5bc4dceace51b3b24086dabae9",
    "data/musegadget.dinit": "40a7d7d544378ddb3ba8637649d9408fa6073d24",
    "data/musegadget.openrc": "e54c372df739ce0f1acc05c2716d43c1bf3c3a1a",
    "data/musegadget.service": "5b3090132f6a8266ca489946ec7e988022b396fd",
    "data/requirements.lock": "a515dfee15f70ed8e5b0fbc361858f3edec7fa1e",
    "doctor.py": "5ec8207997bc561d9298b3fadf3f906dc1d051fb",
    "error_report.py": "4e5b11380497eafa12305efed9d8bca30d2cedfd",
    "identity.py": "6f5da0be51db88debfb73d577fa3b0bacdaeccb2",
    "network.py": "d2f60bb6d934da29f7e015345108575483584037",
    "pair.py": "045d74baec30525aeccf09b0167ff35822fe4d41",
    "pairing.py": "78a57363b9979289ebc129cb587d3aed7bfa5627",
    "reaper.py": "9679f73faeac10df2ceb5dd46b871199f6ff3056",
    "terminal_chat.py": "91d96a9eada136a15c5eaa6ad8f9417252797c53",
    "terminal_chat_ui.py": "a8357597faf8636eed447b0436c41ec316aa31ee",
    "video_call.py": "3a59f6a8b33ad332cd38112f9601be9c8b57ef6d",
    "voice_audio.py": "a82a9286e252ff3d7f491305f78e6b13b6e9c972",
    "voice_call.py": "77e964a80c63d496b2a2002c23c28d5ca1873738",
    "voice_gate.py": "22d4e4927d3a2c9c2ae9b94f2ef79c579f6ca7e6",
    "voice_video.py": "cc4de30c67231327bbb8bf540fdb076644ede3ce",
    "wakeword.py": "cd98628bfc79bdddfc7390cfa81392e1b87705e6",
    "wakeword_check.py": "9017d41521a6923aa4eb17615d6832ebe38fced6",
    "wakeword_input.py": "fb8b798cd467bd565f29703f6d26512875828026",
    "rtc/__init__.py": "aebbd11a81f83bf25f768c80c2f9b363ecfbf365",
    "rtc/join.py": "6d320c925ea496115a77c8e1684bca492c367525",
    "rtc/media.py": "513804a5ee42d94b5c26bd281cb86c3dc42d8115",
    "rtc/opus.py": "aca85acf1826ffd00295cf5b35d85161bd9fe3c1",
    "rtc/rtp.py": "cbdfcc4d7426ca5fafa3a0731f9f1a5b3bf4221f",
    "rtc/srtp.py": "6f372a06595a30c145da1a0b7a147024bc19df12",
    "rtc/stun.py": "9dff1d8f15673bcb62679fca209898a51f9e87f3",
}

# Originals of the already-vendored files, fetched for diffing only.
REFERENCE_BLOBS = {
    "device_guide.py": "464d247a30b614b6ac2cb0d2bf0c417fc02c7a2a",
    "link_client.py": "a40d3be5ecc5342ed753f671a127a7c52b9a68ce",
    "muse_api.py": "528abc6c59d43c1da743a0fe434980b94ad0b594",
    "muse_turn.py": "2f2855e725574c44a76047c51d10ff13704d9862",
    "server_hosts.py": "b7a09428546ddcd75f2beea3589099dd1cd9d11d",
    "streaming.py": "0f6edb6b0154bbb99e8003a7bbdd63e41a27d655",
    "noise/__init__.py": "1729d5fff777705212fadfb3ca12031573222569",
    "noise/_proto.py": "831c17ccc939024ed6069c77e25baa40628ee581",
    "noise/envelope.py": "6a7083002d3cddbcfc4f918876d864dbac578b06",
    "noise/framing.py": "d6b320446830905d746720abff8152e59cccfb01",
    "noise/noise_xx.py": "eba2664154fa1e3d4ca4372e52357148f605e45e",
    "noise/transport.py": "18f6b995a4783d2bf1ee347a6179b2425ea75ae2",
}

EXCLUDED = {
    # Other assignee's files (Windows adaptation in progress).
    "commands.py": "5c86bc4a7956b5e926c156bc699efec60ee4ef73",
    "executor.py": "06984b85b37c3ee63415b91d38b8234532837a32",
    "fileops.py": "fece7d01dc844ddcfc2605a21e39f6dadf716e4c",
    "service.py": "1675cdb8f5d61d28e8aae52e2355f2f505568bdb",
    # Replaced in this package (see VENDORING.md).
    "config.py": "c94e569de01c251027b1d28e4f7f87624c2885e7",
    "tls.py": "5dc1c6652c1622ed525917d3edc4589fa06faa3b",
}

PKG = "muse_windows_harness"
VENDOR_PKG = "muse_windows_harness._vendor"

# Lines that import __version__/tls from the SDK package: those names live
# in the harness package itself (muse_windows_harness/__init__.py and
# muse_windows_harness/tls.py), matching the already-vendored muse_api.py /
# link_client.py. `config` stays on the _vendor import: there is no
# _vendor/config.py by design (state.py replaces it), so files importing it
# are not importable on Windows until a Windows adaptation lands.
SPECIAL_IMPORTS = {
    "from musegadget import __version__, config, doctor, identity, tls": (
        f"from {PKG} import __version__, tls\n"
        f"from {VENDOR_PKG} import config, doctor, identity"
    ),
    "from musegadget import config, network, tls": (
        f"from {PKG} import tls\n"
        f"from {VENDOR_PKG} import config, network"
    ),
    "from musegadget import __version__, config, identity, muse_api, network, tls": (
        f"from {PKG} import __version__, tls\n"
        f"from {VENDOR_PKG} import config, identity, muse_api, network"
    ),
}


def gh_blob(sha: str) -> bytes:
    out = subprocess.run(
        ["gh", "api", f"repos/{REPO}/git/blobs/{sha}"],
        check=True, capture_output=True, text=True,
    )
    data = json.loads(out.stdout)
    assert data.get("encoding") == "base64", data
    raw = base64.b64decode(data["content"])
    git_sha = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
    assert git_sha == sha, f"blob sha mismatch {sha} != {git_sha}"
    return raw


def rewrite_imports(text: str, rel: str) -> str:
    for old, new in SPECIAL_IMPORTS.items():
        if old in text:
            text = text.replace(old, new)
    text = re.sub(r"\bfrom musegadget\.", f"from {VENDOR_PKG}.", text)
    text = re.sub(r"\bfrom musegadget import ", f"from {VENDOR_PKG} import ", text)
    text = re.sub(r"\bimport musegadget\b", f"import {VENDOR_PKG} as musegadget", text)
    assert not re.search(r"\bfrom musegadget\b|\bimport musegadget\b", text), \
        f"{rel}: unrewritten musegadget import remains"
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", default=os.environ.get("MUSE_VENDOR_STAGE"),
                        help="local staging dir holding the SDK files (default: fetch via gh)")
    args = parser.parse_args()

    stage = Path(args.stage) if args.stage else None
    manifest = {}
    for rel, sha in sorted(BLOBS.items()):
        if stage is not None:
            raw = (stage / rel).read_bytes()
            git_sha = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
            assert git_sha == sha, f"{rel}: staged blob sha mismatch {git_sha} != {sha}"
        else:
            raw = gh_blob(sha)
        dst = DEST / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".py"):
            text = rewrite_imports(raw.decode("utf-8"), rel)
            dst.write_text(text, encoding="utf-8")
        else:  # data/ files: copied byte-for-byte, no rewrites.
            dst.write_bytes(raw)
        manifest[rel] = hashlib.sha256(dst.read_bytes()).hexdigest()
        print(f"vendored {rel}")

    # Reference-only check: report whether the Windows-applied files still
    # differ from their SDK originals (expected: link_client, muse_api,
    # server_hosts differ; the rest are identical). Never writes them.
    for rel, sha in sorted(REFERENCE_BLOBS.items()):
        raw = (stage / rel).read_bytes() if stage is not None else gh_blob(sha)
        current = (DEST / rel).read_bytes()
        print(f"reference {rel}: {'identical to SDK' if raw == current else 'Windows-applied (differs from SDK)'}")

    # Compile-check every vendored .py file.
    py_files = sorted(DEST.rglob("*.py"))
    subprocess.run(
        [sys.executable, "-m", "py_compile", *[str(p) for p in py_files]],
        check=True,
    )
    print(f"py_compile OK: {len(py_files)} files")

    print(f"\nDone: {len(manifest)} files vendored from {REPO}@{COMMIT}.")
    print("SHA-256 manifest (for VENDORING.md):")
    for rel, digest in manifest.items():
        print(f"  {digest}  {rel}")


if __name__ == "__main__":
    main()
