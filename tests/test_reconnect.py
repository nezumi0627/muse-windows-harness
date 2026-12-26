"""service.py reconnect: backoff math, the retry loop, and one real
reconnect against the fake VM (first VM drops, second VM answers)."""

from __future__ import annotations

import asyncio
import time

import pytest

from fake_vm import FakeVm, make_pipes
from muse_windows_harness import chat, service
from muse_windows_harness._vendor.link_client import Outcome

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "node_id": "gadget-abcdef",
    "api_url_v2": "https://api.muse.ai",
}
VM = {"vm_id": "vm-1", "vm_auth_token": "tok"}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


def test_backoff_delay_doubles_then_caps():
    assert service.backoff_delay(1, 1.0, 60.0) == 1.0
    assert service.backoff_delay(2, 1.0, 60.0) == 2.0
    assert service.backoff_delay(3, 1.0, 60.0) == 4.0
    assert service.backoff_delay(6, 1.0, 60.0) == 32.0
    assert service.backoff_delay(7, 1.0, 60.0) == 60.0
    assert service.backoff_delay(10, 1.0, 60.0) == 60.0
    assert service.backoff_delay(1, 5.0, 10.0) == 5.0
    assert service.backoff_delay(3, 5.0, 10.0) == 10.0


def _stubbed_service(tmp_path, monkeypatch, *, outcomes, open_error=None,
                     **kwargs):
    """A HarnessService whose transport is scripted by ``outcomes``."""
    monkeypatch.setattr(chat, "load_pairing", lambda directory: PAIRING)
    svc = service.HarnessService(credentials_dir=tmp_path, **kwargs)
    calls = {"open": 0, "sessions": 0}

    def open_session(pairing):
        calls["open"] += 1
        if open_error is not None:
            raise open_error
        return object()

    async def serve_session(session, stop):
        calls["sessions"] += 1
        return outcomes.pop(0)

    monkeypatch.setattr(svc, "_open_session", open_session)
    monkeypatch.setattr(svc, "serve_session", serve_session)
    return svc, calls


def test_serve_reconnects_after_closed_then_stops(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[Outcome.CLOSED, Outcome.STOPPED],
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )
    assert run(svc.serve()) == 0
    assert calls == {"open": 2, "sessions": 2}


def test_serve_reconnects_after_connect_failure(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[Outcome.STOPPED],
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )

    # The first open fails (retryable); the second succeeds and stops.
    attempts = {"n": 0}

    def flaky_open(pairing):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise chat.ChatError("Could not reach api.muse.ai.")
        return object()

    monkeypatch.setattr(svc, "_open_session", flaky_open)
    assert run(svc.serve()) == 0
    assert attempts["n"] == 2
    assert calls["sessions"] == 1


def test_serve_gives_up_after_reconnect_attempts(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[Outcome.CLOSED] * 10,
        reconnect_attempts=2,
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )
    assert run(svc.serve()) == 1
    # Initial session + 2 reconnects, then it stops.
    assert calls["sessions"] == 3


def test_serve_terminal_error_does_not_retry(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[],
        open_error=chat.TerminalChatError("Not paired yet."),
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )
    with pytest.raises(chat.TerminalChatError):
        run(svc.serve())
    assert calls["open"] == 1


def test_serve_unpaired_does_not_retry(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[Outcome.UNPAIRED],
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )
    with pytest.raises(chat.ChatError, match="removed this device"):
        run(svc.serve())
    assert calls["sessions"] == 1


def test_serve_stop_during_backoff_returns_0(tmp_path, monkeypatch):
    svc, calls = _stubbed_service(
        tmp_path,
        monkeypatch,
        outcomes=[Outcome.CLOSED],
        reconnect_delay=60.0,
        reconnect_max_delay=60.0,
    )

    async def scenario():
        stop = asyncio.Event()

        async def stop_soon():
            await asyncio.sleep(0.05)
            stop.set()

        asyncio.ensure_future(stop_soon())
        started = time.monotonic()
        result = await svc.serve(stop=stop)
        return result, time.monotonic() - started

    result, elapsed = run(scenario())
    assert result == 0
    assert elapsed < 5
    assert calls["sessions"] == 1


def test_serve_reconnects_against_fake_vm(tmp_path, monkeypatch):
    """A real drop: the first VM closes, serve reconnects to a second VM."""

    async def scenario():
        vms: list[FakeVm] = []
        vm_tasks: list[asyncio.Task] = []

        async def connect(url, headers):
            device_ws, vm_ws = make_pipes()
            vm = FakeVm(vm_ws)
            vms.append(vm)
            vm_tasks.append(asyncio.ensure_future(vm.serve()))
            return device_ws

        monkeypatch.setattr(chat, "load_pairing", lambda directory: PAIRING)
        monkeypatch.setattr(chat, "refresh_tokens", lambda *a, **k: PAIRING)
        monkeypatch.setattr(chat, "fetch_vms", lambda pairing: ([VM], 200))
        stop = asyncio.Event()
        serve_task = asyncio.ensure_future(
            service.serve(
                yolo=False,
                credentials_dir=tmp_path,
                connect=connect,
                stop=stop,
                reconnect_delay=0.05,
                reconnect_max_delay=0.05,
            )
        )

        async def handshaker():
            seen = 0
            while not serve_task.done():
                while len(vms) > seen:
                    vm = vms[seen]
                    seen += 1
                    await vm.handshake()
                await asyncio.sleep(0.05)

        shake_task = asyncio.ensure_future(handshaker())
        try:
            # Wait for the first VM to be up and registered.
            for _ in range(100):
                if vms and vms[0]._handshook.is_set():
                    break
                await asyncio.sleep(0.05)
            assert vms, "serve never connected to the first VM"
            await asyncio.sleep(1)  # let link.register complete
            await vms[0].ws.close()  # the drop
            for _ in range(200):
                if len(vms) >= 2:
                    break
                await asyncio.sleep(0.05)
            assert len(vms) >= 2, "serve did not reconnect to a second VM"
            stop.set()
            result = await asyncio.wait_for(serve_task, 10)
            return result, len(vms)
        finally:
            shake_task.cancel()
            await asyncio.gather(shake_task, return_exceptions=True)
            for task in vm_tasks:
                task.cancel()
            await asyncio.gather(*vm_tasks, return_exceptions=True)

    result, vm_count = run(scenario())
    assert result == 0
    assert vm_count == 2


def test_serve_cli_flags_parse():
    from muse_windows_harness import cli

    args = cli.build_parser().parse_args(
        [
            "serve",
            "--reconnect-attempts",
            "3",
            "--reconnect-delay",
            "2",
            "--reconnect-max-delay",
            "30",
        ]
    )
    assert args.reconnect_attempts == 3
    assert args.reconnect_delay == 2
    assert args.reconnect_max_delay == 30
    args = cli.build_parser().parse_args(["serve"])
    assert args.reconnect_attempts == 0  # unlimited
    assert args.reconnect_delay == 1.0
    assert args.reconnect_max_delay == 60.0


def test_serve_negative_reconnect_attempts_exits_2():
    from muse_windows_harness import cli

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["serve", "--reconnect-attempts", "-1"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["serve", "--reconnect-delay", "0"])
