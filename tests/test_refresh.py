"""Token refresh: rotate when due, never lose the refresh token on failure."""

from __future__ import annotations

import time

import pytest

from muse_windows_harness import chat, state
from muse_windows_harness._vendor import muse_api

PAIRING = {
    "access_token": "AT-OLD",
    "refresh_token": "RT-OLD",
    "token_type": "device",
    "api_url_v2": "https://api.muse.ai",
    "access_token_saved_at": int(time.time()),
    "sdk_token_hint": "mgst_ABCDEFGH",
    "node_id": "gadget-777870",
}


def fresh_pairing(**overrides):
    record = dict(PAIRING)
    record.update(overrides)
    return record


def save(pairing, directory):
    state.save_json(state.PAIRING_FILE, pairing, directory)


def test_fresh_tokens_are_not_rotated(tmp_path, monkeypatch):
    pairing = fresh_pairing()
    save(pairing, tmp_path)

    def fail_refresh(*args, **kwargs):
        raise AssertionError("refresh must not be called for fresh tokens")

    monkeypatch.setattr(muse_api, "refresh_device_token", fail_refresh)
    assert chat.refresh_tokens(pairing, tmp_path) == pairing
    assert state.load_json(state.PAIRING_FILE, tmp_path) == pairing


def test_due_tokens_rotate_and_save(tmp_path, monkeypatch):
    pairing = fresh_pairing(access_token_saved_at=int(time.time()) - 4 * 3600)
    save(pairing, tmp_path)

    def fake_refresh(refresh_token, device_id, root, sdk_token):
        assert refresh_token == "RT-OLD"
        assert device_id == "gadget-777870"
        return {"access_token": "AT-NEW", "refresh_token": "RT-NEW"}, 200

    monkeypatch.setattr(muse_api, "refresh_device_token", fake_refresh)
    rotated = chat.refresh_tokens(pairing, tmp_path)
    assert rotated["access_token"] == "AT-NEW"
    assert rotated["refresh_token"] == "RT-NEW"
    assert rotated["node_id"] == "gadget-777870"
    assert rotated["access_token_saved_at"] > pairing["access_token_saved_at"]
    saved = state.load_json(state.PAIRING_FILE, tmp_path)
    assert saved == rotated
    assert not state.rotation_journaled(rotated, tmp_path)


def test_refresh_refused_means_pair_again_and_keeps_old_tokens(tmp_path, monkeypatch):
    pairing = fresh_pairing(access_token_saved_at=0)
    save(pairing, tmp_path)
    monkeypatch.setattr(
        muse_api, "refresh_device_token", lambda *a, **k: (None, 401)
    )
    with pytest.raises(chat.ChatError, match="Pair again"):
        chat.refresh_tokens(pairing, tmp_path)
    assert state.load_json(state.PAIRING_FILE, tmp_path) == pairing


def test_unanswered_rotation_keeps_old_tokens_and_holds_retries(tmp_path, monkeypatch):
    pairing = fresh_pairing(access_token_saved_at=0)
    save(pairing, tmp_path)
    calls = []

    def fake_refresh(*args, **kwargs):
        calls.append(1)
        return None, muse_api.NO_ANSWER

    monkeypatch.setattr(muse_api, "refresh_device_token", fake_refresh)
    with pytest.raises(chat.ChatError, match="Wait 5 minutes"):
        chat.refresh_tokens(pairing, tmp_path)
    assert state.load_json(state.PAIRING_FILE, tmp_path) == pairing
    # A retry inside the hold is refused without calling the API again:
    # the server takes a refresh token one rotation behind, never two.
    with pytest.raises(chat.ChatError, match="Wait 5 minutes"):
        chat.refresh_tokens(pairing, tmp_path)
    assert len(calls) == 1


def test_unreached_api_keeps_old_tokens_and_allows_retry(tmp_path, monkeypatch):
    pairing = fresh_pairing(access_token_saved_at=0)
    save(pairing, tmp_path)
    calls = []

    def fake_refresh(*args, **kwargs):
        calls.append(1)
        return None, None  # the request never reached the API whole

    monkeypatch.setattr(muse_api, "refresh_device_token", fake_refresh)
    assert chat.refresh_tokens(pairing, tmp_path) == pairing
    assert state.load_json(state.PAIRING_FILE, tmp_path) == pairing
    assert not state.rotation_journaled(pairing, tmp_path)
    assert chat.refresh_tokens(pairing, tmp_path) == pairing
    assert len(calls) == 2


def test_failed_save_keeps_old_tokens(tmp_path, monkeypatch):
    pairing = fresh_pairing(access_token_saved_at=0)
    save(pairing, tmp_path)
    monkeypatch.setattr(
        muse_api,
        "refresh_device_token",
        lambda *a, **k: ({"access_token": "AT-NEW", "refresh_token": "RT-NEW"}, 200),
    )

    orig_save = state.save_json

    def fail_save(name, data, directory=None):
        if name == state.PAIRING_FILE:
            raise OSError("disk full")
        return orig_save(name, data, directory)

    monkeypatch.setattr(state, "save_json", fail_save)
    with pytest.raises(chat.ChatError, match="could not be saved"):
        chat.refresh_tokens(pairing, tmp_path)
    assert state.load_json(state.PAIRING_FILE, tmp_path) == pairing


def test_select_vm_prefers_the_paired_vm_then_default_then_first():
    vms = [
        {"vm_id": "a", "vm_url": "wss://a.example", "is_default": False},
        {"vm_id": "b", "vm_url": "wss://b.example", "is_default": True},
        {"vm_id": "c", "vm_url": "wss://c.example", "is_default": False},
    ]
    assert chat.select_vm(vms, "c")["vm_id"] == "c"
    assert chat.select_vm(vms, "gone")["vm_id"] == "b"
    assert chat.select_vm(vms, None)["vm_id"] == "b"
    assert chat.select_vm(vms[:1], None)["vm_id"] == "a"
    assert chat.select_vm([], None) is None


def test_load_pairing_without_one_says_how_to_pair(tmp_path):
    with pytest.raises(chat.ChatError, match="Not paired yet"):
        chat.load_pairing(tmp_path)
