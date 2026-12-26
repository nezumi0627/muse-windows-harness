"""Saved pairing handling: load/save, validation, rotation journal."""

from __future__ import annotations

import json
import os
import time

import pytest

from muse_windows_harness import state

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "token_type": "device",
    "username": "user",
    "api_url": "",
    "api_url_v2": "https://api.muse.ai",
    "noise_host": "hatch.metaaivm.com",
    "access_token_saved_at": int(time.time()),
    "sdk_token_hint": "mgst_ABCDEFGH",
    "node_id": "gadget-777870",
}


def test_save_and_reload_round_trip(tmp_path):
    state.save_json(state.PAIRING_FILE, PAIRING, tmp_path)
    assert state.pairing_state(tmp_path) == (state.VALID, PAIRING)
    assert state.load_json(state.PAIRING_FILE, tmp_path) == PAIRING


def test_save_is_atomic_and_private(tmp_path):
    state.save_json(state.PAIRING_FILE, PAIRING, tmp_path)
    path = tmp_path / state.PAIRING_FILE
    assert path.read_text(encoding="utf-8").startswith("{")
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert list(tmp_path.glob(".*.tmp")) == []  # no temp file left behind


def test_missing_pairing_is_gone(tmp_path):
    assert state.pairing_state(tmp_path) == (state.GONE, None)


def test_corrupt_pairing_is_invalid(tmp_path):
    (tmp_path / state.PAIRING_FILE).write_text("{not json", encoding="utf-8")
    assert state.pairing_state(tmp_path)[0] == state.INVALID


def test_pairing_without_tokens_is_invalid(tmp_path):
    state.save_json(state.PAIRING_FILE, {"node_id": "gadget-777870"}, tmp_path)
    assert state.pairing_state(tmp_path)[0] == state.INVALID


def test_pairing_without_node_id_is_invalid(tmp_path):
    record = {k: v for k, v in PAIRING.items() if k != "node_id"}
    state.save_json(state.PAIRING_FILE, record, tmp_path)
    assert state.pairing_state(tmp_path)[0] == state.INVALID


def test_token_fingerprint_never_contains_the_token():
    token = "mgst_" + "A" * 47
    printed = state.sdk_token_fingerprint(token)
    assert token not in printed
    assert "A" * 8 not in printed
    assert printed.startswith("52 chars, sha256 ")


def test_rotation_journal_holds_then_releases(tmp_path):
    assert not state.rotation_held(PAIRING, tmp_path)
    assert not state.begin_rotation(PAIRING, tmp_path)
    assert state.rotation_journaled(PAIRING, tmp_path)
    assert state.rotation_held(PAIRING, tmp_path)
    assert state.begin_rotation(PAIRING, tmp_path)  # already journalled
    state.end_rotation(tmp_path)
    assert not state.rotation_journaled(PAIRING, tmp_path)
    assert not state.rotation_held(PAIRING, tmp_path)


def test_rotation_journal_names_another_token_not_this_one(tmp_path):
    state.begin_rotation(PAIRING, tmp_path)
    other = {**PAIRING, "refresh_token": "OTHER"}
    assert not state.rotation_journaled(other, tmp_path)
    assert not state.rotation_held(other, tmp_path)


def test_old_journal_no_longer_holds(tmp_path):
    state.save_json(
        state.ROTATION_FILE,
        {
            "refresh_token_hash": state.token_hash(PAIRING["refresh_token"]),
            "started_at": int(time.time()) - state.ROTATION_HOLD_S - 60,
        },
        tmp_path,
    )
    assert not state.rotation_held(PAIRING, tmp_path)


def test_state_dir_from_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("MUSEGADGET_STATE_DIR", raising=False)
    assert state.state_dir() == tmp_path / "MuseGadgetPair"


def test_state_dir_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "custom"))
    assert state.state_dir() == tmp_path / "custom"
