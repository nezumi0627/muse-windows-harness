"""A fake Muse VM for tests: Noise responder plus the chat paths.

Follows the SDK's own test fake (FakeVm in its test_link_client.py): an
in-memory WebSocket pair, a real Noise XX responder, and just enough of the
VM to register a device, answer ``/chat/stream`` with an acknowledgement,
and stream NDJSON chat events on ``/chat/subscribe``.
"""

from __future__ import annotations

import asyncio
import json

from muse_windows_harness._vendor.link_client import MessageDecoder, encode_message
from muse_windows_harness._vendor.noise import (
    ApplicationResponse,
    BodyChunk,
    Header,
    NoiseFrameDecoder,
    NoiseXXResponder,
    ServiceFrame,
    encode_noise_frames,
)
from muse_windows_harness._vendor.noise.envelope import (
    decode_service_frame,
    decode_service_request,
)
from muse_windows_harness._vendor.noise.transport import encode_response_envelope


class Pipe:
    """One end of an in-memory WebSocket."""

    def __init__(self, inbox: asyncio.Queue, outbox: asyncio.Queue) -> None:
        self._inbox, self._outbox = inbox, outbox

    async def send(self, data) -> None:
        await self._outbox.put(data)

    async def recv(self):
        data = await self._inbox.get()
        if data is None:
            raise ConnectionError("closed")
        return data

    async def close(self) -> None:
        await self._outbox.put(None)


def make_pipes() -> tuple[Pipe, Pipe]:
    to_device, to_vm = asyncio.Queue(), asyncio.Queue()
    return Pipe(to_device, to_vm), Pipe(to_vm, to_device)


class FakeVm:
    """Just enough of the Muse VM for the chat path."""

    def __init__(
        self,
        ws: Pipe,
        *,
        ack: dict | None = None,
        ack_bare: bool = False,
        events: list[dict] | None = None,
        subscribe_status: int = 200,
        subscribe_404_once: bool = False,
        chat_status: int = 200,
        probe_responses: dict[str, tuple[int, object]] | None = None,
    ) -> None:
        self.ws = ws
        self.decoder = NoiseFrameDecoder()
        self.messages = MessageDecoder()
        self.stream_id = 0  # the control stream's id
        self.control_stream_id: int | None = None  # set once the device opens it
        self.muse_name = "Muse"
        # (method, path, body dict) of every /chat/* request, in arrival order.
        self.chat_requests: list[tuple[str, str, dict]] = []
        # True once a link.register arrived on the control stream.
        self.register_received = False
        # (call_id, thread_id, started_at, ended_at) of every /voice/end-call.
        self.voice_end_calls: list[dict] = []
        self.ack = ack or {"message_id": "u1", "session_id": "main"}
        # When True the ack goes out bare, with no {"result": ...} wrapper,
        # like some real VM acks do.
        self.ack_bare = ack_bare
        self.events = list(events or [])
        self.subscribe_status = subscribe_status
        self.subscribe_404_once = subscribe_404_once
        self.chat_status = chat_status
        # path -> (status, JSON body) for LinkSession.request() probes
        # (e.g. "/api/session/list"); paths not listed get no answer.
        self.probe_responses = dict(probe_responses or {})
        self._subscribes = 0
        self._handshook = asyncio.Event()

    async def handshake(self) -> None:
        responder = NoiseXXResponder()
        responder.initialize()
        await self.ws.send(responder.read_message1_and_write_message2(await self.ws.recv()))
        responder.read_message3(await self.ws.recv())
        self.send_cipher, self.recv_cipher = responder.split()
        self._handshook.set()

    async def next_request(self):
        """The next frame the device sent, with the service it addressed."""
        while True:
            plain = self.recv_cipher.decrypt_with_ad(b"", await self.ws.recv())
            assembled = self.decoder.decode(plain)
            if assembled is not None:
                request = decode_service_request(assembled)
                return request.service, decode_service_frame(request.payload)

    async def next_frame(self):
        while True:
            _, frame = await self.next_request()
            if frame.kind == "request" and frame.value.path == "/api/gadget/me":
                await self.answer_me(frame)
                continue
            return frame

    async def answer_me(self, request, status: int = 200) -> None:
        body = (
            json.dumps(
                {
                    "ok": True,
                    "result": {
                        "api_version": 1,
                        "device_node_id": "gadget-abcdef",
                        "muse_name": self.muse_name,
                    },
                }
            ).encode()
            if status == 200
            else b'{"ok":false}'
        )
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(status=status, body=body, end_body=True),
            )
        )

    async def send_frame(self, frame: ServiceFrame) -> None:
        for chunk in encode_noise_frames(encode_response_envelope(frame)):
            await self.ws.send(self.send_cipher.encrypt_with_ad(b"", chunk))

    async def send_message(self, message: dict) -> None:
        await self.send_frame(
            ServiceFrame.body_chunk(
                self.stream_id, BodyChunk(data=encode_message(message))
            )
        )

    async def _accept_control(self, request) -> None:
        self.stream_id = request.stream_id
        self.control_stream_id = request.stream_id
        await self.send_frame(
            ServiceFrame.response(
                self.stream_id,
                ApplicationResponse(status=200, end_body=False),
            )
        )

    async def _answer_chat(self, request) -> None:
        body = json.loads(request.value.body) if request.value.body else {}
        self.chat_requests.append(("POST", "/chat/stream", body))
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(
                    status=self.chat_status,
                    body=json.dumps(
                        self.ack if self.ack_bare else {"result": self.ack}
                    ).encode(),
                    end_body=True,
                ),
            )
        )

    async def _answer_subscribe(self, request) -> None:
        body = json.loads(request.value.body) if request.value.body else {}
        self.chat_requests.append(("POST", "/chat/subscribe", body))
        self._subscribes += 1
        status = self.subscribe_status
        if self.subscribe_404_once and self._subscribes == 1:
            status = 404  # Muse doesn't know this side chat yet; the message creates it
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(
                    status=status,
                    headers=[Header("Content-Type", "application/x-ndjson")],
                    end_body=False,
                ),
            )
        )
        if status != 200:
            return
        for event in self.events:
            line = (json.dumps(event) + "\n").encode()
            await self.send_frame(
                ServiceFrame.body_chunk(request.stream_id, BodyChunk(data=line))
            )
        await self.send_frame(
            ServiceFrame.body_chunk(request.stream_id, BodyChunk(data=b"", end_body=True))
        )

    async def _answer_voice_realtime(self, request) -> None:
        """Answer one voice call: readiness, a transcript, then remote end.

        The client sends its start event as the first body chunk on the
        stream; the call id (and thread id) come from it.
        """
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(
                    status=200,
                    headers=[Header("Content-Type", "application/x-ndjson")],
                    end_body=False,
                ),
            )
        )
        call_id = None
        thread_id = None
        buffer = b""
        while call_id is None:
            _, frame = await self.next_request()
            if frame.kind != "body_chunk" or frame.stream_id != request.stream_id:
                continue
            buffer += frame.value.data
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "hatch.voice.call.start":
                    call_id = event["call_id"]
                    thread_id = event.get("thread_id")
        lines = [
            {"type": "hatch.voice.session", "call_id": call_id,
             "session_id": "sess-1", "thread_id": thread_id or "thread-1"},
            {"type": "response.created", "response": {"id": "resp-1"}},
            {"type": "response.output_audio_transcript.delta", "delta": "Hello "},
            {"type": "response.output_audio_transcript.delta", "delta": "there."},
            {"type": "response.output_audio_transcript.done",
             "transcript": "Hello there."},
        ]
        for event in lines:
            await self.send_frame(
                ServiceFrame.body_chunk(
                    request.stream_id,
                    BodyChunk(data=(json.dumps(event) + "\n").encode()),
                )
            )
        await self.send_frame(
            ServiceFrame.body_chunk(
                request.stream_id, BodyChunk(data=b"", end_body=True)
            )
        )

    async def _answer_probe(self, request) -> None:
        status, payload = self.probe_responses[request.value.path]
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(
                    status=status,
                    body=json.dumps(payload).encode(),
                    end_body=True,
                ),
            )
        )

    async def _answer_voice_end_call(self, request) -> None:
        body = json.loads(request.value.body) if request.value.body else {}
        self.voice_end_calls.append(body)
        await self.send_frame(
            ServiceFrame.response(
                request.stream_id,
                ApplicationResponse(
                    status=200,
                    body=json.dumps({"ok": True, "result": {"ok": True}}).encode(),
                    end_body=True,
                ),
            )
        )

    async def serve(self) -> None:
        """Answer requests until the device closes the connection."""
        await self._handshook.wait()
        while True:
            try:
                _, frame = await self.next_request()
            except (ConnectionError, ValueError):
                return
            if frame.kind == "request":
                path = frame.value.path
                if path == "/api/gadget/me":
                    await self.answer_me(frame)
                elif path == "/api/gadget/control":
                    await self._accept_control(frame)
                elif path == "/chat/stream":
                    await self._answer_chat(frame)
                elif path == "/chat/subscribe":
                    await self._answer_subscribe(frame)
                elif path in self.probe_responses:
                    await self._answer_probe(frame)
                elif path.startswith("/voice/realtime"):
                    await self._answer_voice_realtime(frame)
                elif path == "/voice/end-call":
                    await self._answer_voice_end_call(frame)
            elif frame.kind == "body_chunk":
                # Only the control stream carries length-prefixed JSON
                # messages; other streams (voice, subscribe) carry NDJSON,
                # which must never reach the MessageDecoder.
                if (
                    self.control_stream_id is not None
                    and frame.stream_id == self.control_stream_id
                ):
                    for message in self.messages.feed(frame.value.data):
                        if message.get("method") == "link.register":
                            self.register_received = True
                            await self.send_message(
                                {"type": "res", "id": message["id"], "ok": True}
                            )
