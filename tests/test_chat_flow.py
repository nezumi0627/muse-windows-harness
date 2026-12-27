"""End-to-end: the minimal send/receive path against a fake Muse VM.

fetch_vms is stubbed (the VM has no network here); the Noise handshake,
``/chat/stream`` send and ``/chat/subscribe`` reply all run for real, over
the vendored Noise transport and the fake VM in ``fake_vm.py``.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from fake_vm import FakeVm, make_pipes
from muse_windows_harness import chat
from muse_windows_harness._vendor.link_client import (
    DeviceDescription,
    LinkSession,
    Outcome,
)

DEVICE = DeviceDescription(
    node_id="gadget-abcdef",
    display_name="test-pc",
    version="0.1.0",
    commands={},
)

NOTE = {
    "type": "event",
    "event": "message.user",
    "payload": {
        "session_id": "main",
        "message_id": "u1",
        "role": "user",
        "text": "what is 2 + 2?",
    },
}
ANSWER = [
    NOTE,
    {"type": "event", "event": "agent.status", "payload": {"activity_code": "thinking"}},
    {
        "type": "event",
        "event": "delta.message_start",
        "payload": {"message_id": "r1"},
    },
    {
        "type": "event",
        "event": "delta.text_append",
        "payload": {"message_id": "r1", "parent_message_id": "r1", "text": "Four"},
    },
    {
        "type": "event",
        "event": "delta.text_append",
        "payload": {"message_id": "r1", "parent_message_id": "r1", "text": "."},
    },
    {
        "type": "event",
        "event": "delta.message_done",
        "payload": {"message_id": "r1", "display_text": "Four."},
    },
    {"type": "event", "event": "task.status", "payload": {"status": "completed"}},
    {"type": "event", "event": "agent.status", "payload": {"activity_code": "idle"}},
]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


async def connected_session(vm_events, *, ack=None, ack_bare=False,
                            subscribe_status=200,
                            subscribe_404_once=False, chat_status=200):
    """A registered LinkSession talking to a fake VM, plus its stop/task."""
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
    vm = FakeVm(
        vm_ws,
        ack=ack,
        ack_bare=ack_bare,
        events=vm_events,
        subscribe_status=subscribe_status,
        subscribe_404_once=subscribe_404_once,
        chat_status=chat_status,
    )
    stop = asyncio.Event()
    task = asyncio.ensure_future(session.run(stop))
    vm_task = asyncio.ensure_future(vm.serve())
    await vm.handshake()
    await asyncio.wait_for(session.wait_transport_ready(5), 5)
    await asyncio.wait_for(session.wait_registered(5), 5)
    assert session.registered_at is not None
    return session, vm, stop, task, vm_task


async def close(session, stop, task, vm_task):
    stop.set()
    assert await asyncio.wait_for(task, 5) is Outcome.STOPPED
    vm_task.cancel()
    await asyncio.gather(vm_task, return_exceptions=True)


def test_send_and_wait_returns_the_answer():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(ANSWER)
        try:
            streamed = []
            outcome = await chat.send_and_wait(
                session, "what is 2 + 2?", wait_s=10, emit=streamed.append
            )
            assert outcome == chat.SendOutcome("Four.", False, "")
            assert any(
                event.text == "Four." and event.done for event in streamed
            ), streamed
            # Subscribed first, then sent; the send body names the device.
            kinds = [(m, p) for m, p, _ in vm.chat_requests]
            assert kinds == [("POST", "/chat/subscribe"), ("POST", "/chat/stream")]
            _, _, sent = vm.chat_requests[1]
            assert sent["message"] == "what is 2 + 2?"
            assert sent["output_modality"] == "text"
            assert sent["device_id"] == "gadget-abcdef"
            assert "session_id" not in sent
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_and_wait_targets_a_side_chat():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [
                {**NOTE, "payload": {**NOTE["payload"], "session_id": "side-1"}},
                *[
                    {
                        **e,
                        "payload": {**e["payload"], "session_id": "side-1"},
                    }
                    for e in ANSWER[1:]
                ],
            ],
            ack={"message_id": "u1", "session_id": "side-1"},
        )
        try:
            outcome = await chat.send_and_wait(
                session, "what is 2 + 2?", "side-1", wait_s=10
            )
            assert outcome.reply == "Four."
            _, _, sub = vm.chat_requests[0]
            assert sub == {"session_id": "side-1"}
            _, _, sent = vm.chat_requests[1]
            assert sent["session_id"] == "side-1"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_returns_the_ack_message_id():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session([])
        try:
            ack = await chat.send_only(session, "hello")
            assert ack["message_id"] == "u1"
            # No subscription was opened for a send-only: only the send itself.
            assert [path for _, path, _ in vm.chat_requests] == ["/chat/stream"]
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_opens_subscribe_first_for_a_fresh_side_chat():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [],
            ack={"message_id": "u1", "session_id": "fresh-chat"},
            subscribe_404_once=True,
        )
        try:
            # The first subscription 404s (Muse doesn't know the chat yet);
            # the message creates it, and the send still goes ahead.
            ack = await chat.send_only(session, "hello", "fresh-chat")
            assert ack["message_id"] == "u1"
            assert ack["session_id"] == "fresh-chat"
            kinds = [(m, p) for m, p, _ in vm.chat_requests]
            assert kinds == [("POST", "/chat/subscribe"), ("POST", "/chat/stream")]
            _, _, sent = vm.chat_requests[1]
            assert sent["session_id"] == "fresh-chat"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_to_an_existing_side_chat_subscribes_first():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [], ack={"message_id": "u1", "session_id": "side-1"}
        )
        try:
            ack = await chat.send_only(session, "hello", "side-1")
            assert ack["message_id"] == "u1"
            kinds = [(m, p) for m, p, _ in vm.chat_requests]
            assert kinds == [("POST", "/chat/subscribe"), ("POST", "/chat/stream")]
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_subscription_failure_means_the_message_was_not_sent():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [], subscribe_status=403
        )
        try:
            with pytest.raises(chat.ChatError, match="could not follow"):
                await chat.send_only(session, "hello", "side-1")
            assert vm.chat_requests == [("POST", "/chat/subscribe", {"session_id": "side-1"})]
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_accepts_reply_to_message_id_as_the_ack_id():
    """A side-chat ack naming the message only via reply_to_message_id.

    The real VM's side-chat ack carries the user message id that way; the
    CLI's reader accepts it, so send_only must too. The returned dict is
    normalized to message_id for callers that read ["message_id"].
    """
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [], ack={"reply_to_message_id": "u9", "session_id": "side-1"}
        )
        try:
            ack = await chat.send_only(session, "hello", "side-1")
            assert ack["message_id"] == "u9"
            assert ack["session_id"] == "side-1"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_accepts_an_ack_without_a_result_wrapper():
    """An ack with the id at the top level, no {"result": ...} wrapper."""
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [],
            ack={"reply_to_message_id": "u9", "session_id": "side-1"},
            ack_bare=True,
        )
        try:
            ack = await chat.send_only(session, "hello", "side-1")
            assert ack["message_id"] == "u9"
            assert ack["session_id"] == "side-1"
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_send_only_still_rejects_an_ack_with_no_message_id():
    """An ack naming no user message id at all is still a failure."""
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [], ack={"session_id": "side-1"}
        )
        try:
            with pytest.raises(chat.ChatError, match="without an acknowledgement"):
                await chat.send_only(session, "hello", "side-1")
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_fresh_side_chat_is_created_by_the_message():
    async def scenario():
        fresh_answer = [
            {**NOTE, "payload": {**NOTE["payload"], "session_id": "fresh-chat"}},
            *[
                {**e, "payload": {**e["payload"], "session_id": "fresh-chat"}}
                for e in ANSWER[1:]
            ],
        ]
        session, vm, stop, task, vm_task = await connected_session(
            fresh_answer,
            ack={"message_id": "u1", "session_id": "fresh-chat"},
            subscribe_404_once=True,
        )
        try:
            # The first subscription 404s (Muse doesn't know the chat yet);
            # the message creates it, and the re-opened subscription answers.
            outcome = await chat.send_and_wait(
                session, "what is 2 + 2?", "fresh-chat", wait_s=10
            )
            assert outcome.reply == "Four."
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_subscription_failure_means_the_message_was_not_sent():
    async def scenario():
        session, vm, stop, task, vm_task = await connected_session(
            [], subscribe_status=403
        )
        try:
            with pytest.raises(chat.ChatError, match="could not follow"):
                await chat.send_and_wait(session, "hello", wait_s=5)
            assert vm.chat_requests == [("POST", "/chat/subscribe", {})]
        finally:
            await close(session, stop, task, vm_task)

    run(scenario())


def test_registration_names_the_windows_device():
    params = DEVICE.register_params()
    assert params["platform"] == "windows"
    assert params["device_family"] == "gadget"
    assert params["model_id"] == "muse-gadget-windows"
    assert params["metadata"] == {"model_name": "Windows gadget"}
    assert params["node_id"] == "gadget-abcdef"
