"""service.py: register + invoke against the fake VM.

The fake VM answers link.register; the test drives link.invoke itself
(the fake only auto-answers the register) and reads the link.result the
device sends back.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from fake_vm import FakeVm, make_pipes
from muse_windows_harness import chat, commands, service

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "node_id": "gadget-abcdef",
    "api_url_v2": "https://api.muse.ai",
}
VM = {"vm_id": "vm-1", "vm_auth_token": "tok"}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


async def connected_session(*, yolo: bool):
    """A registered harness session talking to a fake VM.

    The fake VM's own ``serve()`` swallows link.result messages, so this
    drives the VM loop inline instead: it accepts the control stream,
    answers /api/gadget/me, acks link.register, and queues link.results.
    """
    device_ws, vm_ws = make_pipes()

    async def connect(url, headers):
        return device_ws

    session = service.build_session(PAIRING, VM, yolo=yolo, connect=connect)
    vm = FakeVm(vm_ws)
    results: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()

    async def vm_loop():
        await vm._handshook.wait()
        while True:
            try:
                _, frame = await vm.next_request()
            except (ConnectionError, ValueError):
                return
            if frame.kind == "request":
                path = frame.value.path
                if path == "/api/gadget/me":
                    await vm.answer_me(frame)
                elif path == "/api/gadget/control":
                    await vm._accept_control(frame)
            elif frame.kind == "body_chunk":
                for message in vm.messages.feed(frame.value.data):
                    if message.get("method") == "link.register":
                        await vm.send_message(
                            {"type": "res", "id": message["id"], "ok": True}
                        )
                    elif message.get("method") == "link.result":
                        await results.put(message)

    task = asyncio.ensure_future(session.run(stop))
    vm_task = asyncio.ensure_future(vm_loop())
    await vm.handshake()
    await asyncio.wait_for(session.wait_transport_ready(5), 5)
    await asyncio.wait_for(session.wait_registered(5), 5)
    assert session.registered_at is not None
    return session, vm, stop, task, vm_task, results


async def close(session, stop, task, vm_task):
    stop.set()
    assert await asyncio.wait_for(task, 5) is not None
    vm_task.cancel()
    await asyncio.gather(vm_task, return_exceptions=True)


async def invoke(vm, results, command, params, timeout=10):
    """Send one link.invoke from the VM side; return the link.result."""
    await vm.send_message({
        "type": "req", "id": str(uuid.uuid4()),
        "method": "link.invoke", "command": command, "params": params,
    })
    return await asyncio.wait_for(results.get(), timeout)


def test_register_lists_the_harness_commands():
    session = service.build_session(PAIRING, VM, yolo=False, connect=lambda *a: None)
    assert set(session._device.commands) == set(commands.COMMANDS)
    params = session._device.register_params()
    assert params["commands_v2"]["file.read"]["description"]
    assert "file.write" in params["commands_v2"]


def test_read_succeeds_in_confirm_mode(tmp_path):
    async def scenario():
        session, vm, stop, task, vm_task, results = await connected_session(yolo=False)
        try:
            target = tmp_path / "note.txt"
            # Bytes, not text: write_text() translates "\n" to "\r\n" on
            # Windows, so the file on disk would not contain what the
            # test asserts file.read returns.
            target.write_bytes(b"hello from disk\n")
            result = await invoke(vm, results, "file.read", {"path": str(target)})
            assert result["ok"] is True
            assert result["payload"]["content"] == "hello from disk\n"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_write_refused_in_confirm_mode(tmp_path):
    async def scenario():
        session, vm, stop, task, vm_task, results = await connected_session(yolo=False)
        try:
            target = tmp_path / "note.txt"
            result = await invoke(
                vm, results, "file.write", {"path": str(target), "content": "nope\n"}
            )
            assert result["ok"] is False
            assert "requires --yolo" in result["error"]
            assert not target.exists()
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_write_succeeds_in_yolo_mode(tmp_path):
    async def scenario():
        session, vm, stop, task, vm_task, results = await connected_session(yolo=True)
        try:
            target = tmp_path / "note.txt"
            result = await invoke(
                vm, results, "file.write", {"path": str(target), "content": "written\n"}
            )
            assert result["ok"] is True
            assert target.read_text(encoding="utf-8") == "written\n"
            read = await invoke(vm, results, "file.read", {"path": str(target)})
            assert read["payload"]["content"] == "written\n"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_shell_run_in_yolo_mode():
    async def scenario():
        session, vm, stop, task, vm_task, results = await connected_session(yolo=True)
        try:
            result = await invoke(vm, results, "shell.run", {"command": "echo hello"})
            assert result["ok"] is True
            assert result["payload"]["exit_code"] == 0
            assert "hello" in result["payload"]["stdout"]
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_serve_runs_until_stop(tmp_path, monkeypatch):
    async def scenario():
        device_ws, vm_ws = make_pipes()

        async def connect(url, headers):
            return device_ws

        vm = FakeVm(vm_ws)
        vm_task = asyncio.ensure_future(vm.serve())
        monkeypatch.setattr(chat, "load_pairing", lambda directory: PAIRING)
        monkeypatch.setattr(chat, "refresh_tokens", lambda *a, **k: PAIRING)
        monkeypatch.setattr(chat, "fetch_vms", lambda pairing: ([VM], 200))
        stop = asyncio.Event()

        async def stop_soon():
            await asyncio.sleep(1)
            stop.set()

        asyncio.ensure_future(stop_soon())
        serve_task = asyncio.ensure_future(
            service.serve(
                yolo=False, credentials_dir=tmp_path, connect=connect, stop=stop
            )
        )
        try:
            await vm.handshake()
            result = await serve_task
        finally:
            vm_task.cancel()
            await asyncio.gather(vm_task, return_exceptions=True)
        assert result == 0

    run(scenario())
