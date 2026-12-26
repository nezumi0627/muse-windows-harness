"""Interactive chat against a fake Muse VM."""

from __future__ import annotations

import asyncio
import io

from fake_vm import FakeVm, make_pipes
from muse_windows_harness import chat, chat_interactive
from muse_windows_harness._vendor.link_client import (
    DeviceDescription,
    LinkSession,
    Outcome,
)
from test_chat_flow import ANSWER, NOTE

DEVICE = DeviceDescription(
    node_id="gadget-abcdef",
    display_name="test-pc",
    version="0.1.0",
    commands={},
)


async def lines(*items):
    for item in items:
        yield item


async def connected(vm_events, *, ack=None):
    device_ws, vm_ws = make_pipes()

    async def connect(url, headers):
        return device_ws

    session = LinkSession(
        noise_host="gw.example",
        vm_id="vm-1",
        vm_auth_token="tok",
        device=DEVICE,
        run_command=lambda *args: {"ok": False, "error": "no commands"},
        connect=connect,
    )
    vm = FakeVm(vm_ws, ack=ack, events=vm_events)
    stop = asyncio.Event()
    task = asyncio.ensure_future(session.run(stop))
    vm_task = asyncio.ensure_future(vm.serve())
    await vm.handshake()
    await asyncio.wait_for(session.wait_transport_ready(5), 5)
    await asyncio.wait_for(session.wait_registered(5), 5)
    return chat.ChatConnection(session, stop, task), vm, vm_task


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


def test_interactive_sends_and_prints_the_reply():
    async def scenario():
        conn, vm, vm_task = await connected(ANSWER)
        try:
            out = io.StringIO()
            code = await chat_interactive.run_interactive(
                conn, output=out, input_lines=lines("what is 2 + 2?", "/quit")
            )
            assert code == 0
            assert "Muse: Four." in out.getvalue()
            assert [p for _, p, _ in vm.chat_requests] == [
                "/chat/subscribe",
                "/chat/stream",
            ]
        finally:
            await conn.close()
            vm_task.cancel()
            await asyncio.gather(vm_task, return_exceptions=True)

    run(scenario())


def test_interactive_quit_first_sends_nothing():
    async def scenario():
        conn, vm, vm_task = await connected([])
        try:
            out = io.StringIO()
            code = await chat_interactive.run_interactive(
                conn, output=out, input_lines=lines("/quit")
            )
            assert code == 0
            assert vm.chat_requests == []
            assert "Chatting with your Muse" in out.getvalue()
        finally:
            await conn.close()
            vm_task.cancel()
            await asyncio.gather(vm_task, return_exceptions=True)

    run(scenario())


def test_interactive_skips_empty_lines_and_uses_the_session():
    async def scenario():
        side_answer = [
            {**NOTE, "payload": {**NOTE["payload"], "session_id": "side-1"}},
            *[
                {**e, "payload": {**e["payload"], "session_id": "side-1"}}
                for e in ANSWER[1:]
            ],
        ]
        conn, vm, vm_task = await connected(
            side_answer, ack={"message_id": "u1", "session_id": "side-1"}
        )
        try:
            out = io.StringIO()
            code = await chat_interactive.run_interactive(
                conn,
                "side-1",
                output=out,
                input_lines=lines("", "  ", "what is 2 + 2?", "/exit"),
            )
            assert code == 0
            assert "Four." in out.getvalue()
            _, _, sub = vm.chat_requests[0]
            assert sub == {"session_id": "side-1"}
        finally:
            await conn.close()
            vm_task.cancel()
            await asyncio.gather(vm_task, return_exceptions=True)

    run(scenario())
