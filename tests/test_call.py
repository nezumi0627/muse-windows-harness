"""call.py: voice/video CLI wiring, end conditions, and the real VoiceCall
against a fake stream session (no VM, no microphone).

What is NOT covered here (real hardware only, on the user's PC): live
microphone/speaker audio, libopus/media transport, video players, and
the actual VM's /voice/realtime and /voice/end-call endpoints.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
import wave

import pytest

from fake_vm import FakeVm, make_pipes
from muse_windows_harness import call, chat, cli, state
from muse_windows_harness._vendor.voice_call import (
    FRAME_BYTES,
    TranscriptDelta,
    TranscriptDone,
    VoiceCall,
)

PAIRING = {
    "access_token": "AT",
    "refresh_token": "RT",
    "token_type": "device",
    "api_url_v2": "https://api.muse.ai",
    "access_token_saved_at": int(time.time()),
    "sdk_token_hint": "mgst_ABCDEFGH",
    "node_id": "gadget-777870",
}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


def saved_pairing(tmp_path):
    state.save_json(state.PAIRING_FILE, PAIRING, tmp_path)
    return tmp_path


# -- fake stream session: the real VoiceCall, no VM ------------------------

class FakeVoiceStream:
    """A StreamingRequest stand-in: records sends, yields one readiness."""

    def __init__(self, *, hold_open: bool = False) -> None:
        self.sent: list[bytes] = []
        self.started = asyncio.Event()
        self.hold_open = hold_open
        self._consumed = False

    async def send_body(self, data, check=None):
        self.sent.append(data)
        if check is not None:
            check()  # the send lock: marks the input admissible, as the real stream does
        if len(self.sent) == 1:
            self.started.set()

    async def wait_response(self):
        return None

    async def half_close(self):
        return None

    async def aclose(self):
        return None

    async def __aiter__(self):
        if self._consumed:
            return
        self._consumed = True
        await self.started.wait()
        start = json.loads(self.sent[0])
        line = (
            json.dumps(
                {
                    "type": "hatch.voice.session",
                    "call_id": start["call_id"],
                    "session_id": "sess-1",
                    "thread_id": "thread-1",
                }
            )
            + "\n"
        ).encode()
        yield line
        if self.hold_open:
            # Stream stays open: the call only ends by cancellation.
            await asyncio.Event().wait()
        # Stream ends: the call ends as remote_end.


class FakeCallSession:
    """A LinkSession stand-in with stream_request/request only."""

    def __init__(self, *, hold_open: bool = False) -> None:
        self.stream = FakeVoiceStream(hold_open=hold_open)
        self.requests: list[tuple[str, str, dict | None]] = []

    async def stream_request(self, method, path, headers=None):
        self.requests.append((method, path, None))
        return self.stream

    async def request(self, method, path, body=b"", **kwargs):
        parsed = json.loads(body) if body else None
        self.requests.append((method, path, parsed))
        return {
            "ok": True,
            "status": 200,
            "response": {"ok": True, "result": {"ok": True}},
        }

    def owned(self):
        return True


class FakeAudio:
    """A call audio output that keeps what it was given."""

    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.flushed = 0

    def write(self, pcm: bytes):
        self.written.append(pcm)

    def flush(self):
        self.flushed += 1

    def close(self):
        pass


async def silent_source(frames: int = 1):
    for _ in range(frames):
        yield b"\0" * FRAME_BYTES


def test_voice_call_start_readiness_and_end_call():
    async def scenario():
        session = FakeCallSession()
        seen = []

        def on_event(event):
            seen.append(event)

        voice = VoiceCall(
            session,
            device_id="gadget-777870",
            thread_id="thread-1",
            idle_timeout=5,
            overall_timeout=30,
            ready_timeout=5,
            cleanup_timeout=5,
            on_event=on_event,
        )
        reason = await voice.run(silent_source(), FakeAudio())
        assert reason == "remote_end"
        assert voice.end_call_acknowledged is True
        assert voice.cleanup_error is None
        start = json.loads(session.stream.sent[0])
        assert start["type"] == "hatch.voice.call.start"
        assert start["call_media_type"] == "audio"
        assert start["device_id"] == "gadget-777870"
        assert start["thread_id"] == "thread-1"
        assert voice.session_id == "sess-1"
        end_calls = [
            body
            for method, path, body in session.requests
            if path == "/voice/end-call"
        ]
        assert len(end_calls) == 1
        assert end_calls[0]["call_id"] == voice.call_id
        assert end_calls[0]["thread_id"] == "thread-1"
        assert end_calls[0]["call_started_at"] <= end_calls[0]["call_ended_at"]

    run(scenario())


def test_voice_call_cancel_sends_end_call():
    async def scenario():
        session = FakeCallSession(hold_open=True)

        async def endless():
            while True:
                yield b"\0" * FRAME_BYTES

        voice = VoiceCall(
            session,
            device_id="gadget-777870",
            idle_timeout=60,
            overall_timeout=300,
            ready_timeout=5,
            cleanup_timeout=5,
        )
        task = asyncio.ensure_future(voice.run(endless(), FakeAudio()))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert voice.end_call_acknowledged is True
        assert voice.cleanup_error is None
        assert any(path == "/voice/end-call" for _, path, _ in session.requests)

    run(scenario())


# -- transcript printer -----------------------------------------------------

def test_transcript_printer_streams_deltas_and_closes_line():
    out = io.StringIO()
    printer = call._TranscriptPrinter(out)
    printer(TranscriptDelta("r1", "hello "))
    printer(TranscriptDelta("r1", "there"))
    printer(TranscriptDone("r1", "hello there"))
    assert out.getvalue() == "Muse: hello there\n"


def test_transcript_printer_done_without_deltas_prints_full_text():
    out = io.StringIO()
    printer = call._TranscriptPrinter(out)
    printer(TranscriptDone("r1", "full answer"))
    assert out.getvalue() == "Muse: full answer\n"


# -- video output helpers ---------------------------------------------------

def test_null_video_output_accepts_units():
    output = call._NullVideoOutput()
    output.write_unit(b"\x00\x00\x00\x01\x65\x00")
    output.close()


def test_video_outputs_to_file(tmp_path):
    target = tmp_path / "call.h264"
    outputs = call._video_outputs(video_out=str(target), video_player=None)
    try:
        assert target.exists()
    finally:
        outputs.close()


def test_video_outputs_rejects_bad_player_command():
    with pytest.raises((OSError, ValueError)):
        call._video_outputs(video_out=None, video_player="definitely-not-a-player-xyz")


# -- run_call wiring (fake call classes, fake connection) -------------------

class FakeCall:
    """A VoiceCall/VideoCall stand-in that records how it was run."""

    instances: list["FakeCall"] = []
    default_behaviour = "return"  # or "wait": consume input, run until cancelled

    def __init__(self, session, **kwargs) -> None:
        self.session = session
        self.kwargs = kwargs
        self.cancelled = False
        self.end_call_acknowledged = True
        self.cleanup_error = None
        self.mic_stats = None
        self.behaviour = type(self).default_behaviour
        FakeCall.instances.append(self)

    async def run(self, source, output, *, realtime_input=False):
        self.source = source
        self.output = output
        self.realtime_input = realtime_input
        if self.behaviour == "wait":
            # Like a real call, consume the input until cancelled. The
            # sleep(0) yields to the loop each frame: a tight async-for
            # over an instant source would otherwise starve the watchers
            # that end the call.
            async def drain():
                async for _ in source:
                    await asyncio.sleep(0)

            drain_task = asyncio.create_task(drain())
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            finally:
                drain_task.cancel()
                await asyncio.gather(drain_task, return_exceptions=True)
            return "cancelled"
        return "remote_end"

    def summary(self):
        return {
            "frames": 0,
            "size": None,
            "fps": 0.0,
            "kbit_per_s": 0,
            "transport": "",
            "stopped": False,
        }


class FakeVoiceCall(FakeCall):
    pass


class FakeVideoCall(FakeCall):
    pass


class FakeLiveAudio:
    def __init__(self) -> None:
        self.closed = False

    async def frames(self):
        while True:
            yield b"\0" * FRAME_BYTES

    def write(self, pcm):
        return None

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeCallConn:
    def __init__(self, session=None) -> None:
        self.session = session or object()
        self.open_register_device = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def fake_open_for(fake):
    async def fake_open(pairing, directory=None, *, vm_id=None, wake=True, connect=None,
                        register_device=True):
        fake.open_register_device = register_device
        return fake

    return fake_open


def write_silent_wav(path, frames: int = 3):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * FRAME_BYTES * frames)


def test_run_call_wav_mode_returns_0(tmp_path, monkeypatch, capsys):
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    write_silent_wav(in_wav)
    result = run(
        call.run_call(
            video=False,
            live=False,
            in_wav=str(in_wav),
            out_wav=str(out_wav),
            session_id="side-1",
            mic_threshold=100,
            directory=tmp_path,
        )
    )
    assert result == 0
    assert len(FakeCall.instances) == 1
    made = FakeCall.instances[0]
    assert isinstance(made, FakeVoiceCall)
    assert made.kwargs["device_id"] == PAIRING["node_id"]
    assert made.kwargs["thread_id"] == "side-1"
    assert made.kwargs["mic_threshold"] == 100
    assert made.kwargs["half_duplex"] is True
    assert made.realtime_input is False
    assert "Voice call ended: remote_end." in capsys.readouterr().out


def test_run_call_opens_without_registering_device(tmp_path, monkeypatch):
    """call takes its own non-registering session, so serve keeps its own."""
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    write_silent_wav(in_wav)
    result = run(
        call.run_call(
            video=False,
            live=False,
            in_wav=str(in_wav),
            out_wav=str(out_wav),
            directory=tmp_path,
        )
    )
    assert result == 0
    assert fake.open_register_device is False


# -- a real VoiceCall over a non-registering session (fake VM) --------------

VM = {"vm_id": "vm-1", "vm_auth_token": "tok"}


def test_run_call_voice_over_unregistered_session(tmp_path, monkeypatch, capsys):
    """A real VoiceCall over a ChatConnection that never sent link.register.

    Opens against the fake VM with register_device=False (the call's own
    session, so serve keeps its registration), then the VM answers the
    call with a transcript and closes the stream: the call ends remotely,
    the transcript prints, and /voice/end-call is acknowledged.
    """

    async def scenario():
        device_ws, vm_ws = make_pipes()
        vm = FakeVm(vm_ws)
        vm_task = asyncio.ensure_future(vm.serve())
        handshake_task = asyncio.ensure_future(vm.handshake())

        async def connect(url, headers):
            return device_ws

        monkeypatch.setattr(chat, "load_pairing", lambda directory: PAIRING)
        monkeypatch.setattr(chat, "refresh_tokens", lambda *a, **k: PAIRING)
        monkeypatch.setattr(chat, "fetch_vms", lambda pairing: ([VM], 200))
        in_wav = tmp_path / "in.wav"
        out_wav = tmp_path / "out.wav"
        write_silent_wav(in_wav)
        try:
            result = await call.run_call(
                video=False,
                live=False,
                in_wav=str(in_wav),
                out_wav=str(out_wav),
                directory=tmp_path,
                connect=connect,
                idle_timeout=10,
                overall_timeout=30,
            )
        finally:
            await asyncio.sleep(0.2)  # let any stray register arrive
            handshake_done = handshake_task.done()
            for task in (vm_task, handshake_task):
                task.cancel()
            await asyncio.gather(vm_task, handshake_task, return_exceptions=True)
        assert handshake_done, "VM handshake never finished"
        return result, vm

    result, vm = run(scenario())
    assert result == 0
    assert vm.register_received is False
    assert len(vm.voice_end_calls) == 1
    assert vm.voice_end_calls[0]["call_id"]
    out = capsys.readouterr().out
    assert "Muse: Hello there." in out
    assert "Voice call ended: remote_end." in out


def test_run_call_wav_eof_ends_call(tmp_path, monkeypatch):
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    monkeypatch.setattr(FakeVoiceCall, "default_behaviour", "wait")
    monkeypatch.setattr(call, "EOF_GRACE_S", 0.05)
    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    write_silent_wav(in_wav, frames=1)
    started = time.monotonic()
    result = run(
        call.run_call(
            video=False,
            live=False,
            in_wav=str(in_wav),
            out_wav=str(out_wav),
            directory=tmp_path,
        )
    )
    elapsed = time.monotonic() - started
    assert result == 130
    assert FakeCall.instances[0].cancelled is True
    assert elapsed < 5


def test_run_call_quit_on_stdin_ends_call(tmp_path, monkeypatch):
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    monkeypatch.setattr(FakeVoiceCall, "default_behaviour", "wait")
    monkeypatch.setattr(call, "LiveAudio", FakeLiveAudio)

    async def lines():
        yield "/quit\n"

    result = run(
        call.run_call(
            video=False,
            live=True,
            directory=tmp_path,
            input_lines=lines(),
        )
    )
    assert result == 130
    assert FakeCall.instances[0].cancelled is True


def test_run_call_stdin_eof_ends_call(tmp_path, monkeypatch):
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    monkeypatch.setattr(FakeVoiceCall, "default_behaviour", "wait")
    monkeypatch.setattr(call, "LiveAudio", FakeLiveAudio)

    async def lines():
        if False:
            yield ""

    result = run(
        call.run_call(
            video=False,
            live=True,
            directory=tmp_path,
            input_lines=lines(),
        )
    )
    assert result == 130
    assert FakeCall.instances[0].cancelled is True


def test_run_call_video_uses_null_output_without_player(tmp_path, monkeypatch, capsys):
    FakeCall.instances.clear()
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VideoCall", FakeVideoCall)
    monkeypatch.setattr(
        "muse_windows_harness._vendor.rtc.opus.ensure_available", lambda: None
    )
    monkeypatch.setattr(call, "LiveAudio", FakeLiveAudio)
    result = run(
        call.run_call(video=True, live=True, directory=tmp_path)
    )
    assert result == 0
    made = FakeCall.instances[0]
    assert isinstance(made, FakeVideoCall)
    assert isinstance(made.kwargs["video_output"], call._NullVideoOutput)
    out = capsys.readouterr().out
    assert "Video call ended: remote_end." in out
    assert "Muse sent no video on this call." in out


def test_run_call_video_player_missing_returns_2(tmp_path, monkeypatch, capsys):
    saved_pairing(tmp_path)
    monkeypatch.setattr(
        "muse_windows_harness._vendor.rtc.opus.ensure_available", lambda: None
    )
    result = run(
        call.run_call(
            video=True,
            live=True,
            directory=tmp_path,
            video_player="definitely-not-a-player-xyz",
        )
    )
    assert result == 2
    assert "Video output failed" in capsys.readouterr().err


def test_run_call_audio_failure_returns_2(tmp_path, monkeypatch, capsys):
    saved_pairing(tmp_path)
    result = run(
        call.run_call(
            video=False,
            live=False,
            in_wav=str(tmp_path / "missing.wav"),
            out_wav=str(tmp_path / "out.wav"),
            directory=tmp_path,
        )
    )
    assert result == 2
    assert "Audio failed" in capsys.readouterr().err


# -- cmd_call validation ------------------------------------------------------

def test_call_parses_voice_and_video_flags():
    args = cli.build_parser().parse_args(["call", "--voice"])
    assert args.voice is True and args.video is False
    args = cli.build_parser().parse_args(["call", "--video", "--video-player"])
    assert args.video is True and args.video_player == "auto"
    args = cli.build_parser().parse_args(["call"])
    assert args.video is False and args.voice is False
    assert args.idle_timeout == 45
    assert args.overall_timeout == 300
    assert args.live is None


def test_call_voice_and_video_conflict_exits_2():
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["call", "--voice", "--video"])
    assert exc.value.code == 2


def test_call_bad_mic_threshold_exits_2():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["call", "--mic-threshold", "40000"])


def test_call_zero_idle_timeout_exits_2():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["call", "--idle-timeout", "0"])


def test_cmd_call_video_out_without_video_exits_2(capsys):
    args = cli.build_parser().parse_args(["call", "--video-out", "x.h264"])
    assert cli.cmd_call(args) == 2
    assert "--video-out/--video-player need --video" in capsys.readouterr().err


def test_cmd_call_live_and_wav_conflict_exits_2(capsys):
    args = cli.build_parser().parse_args(
        ["call", "--live", "--in-wav", "a.wav", "--out-wav", "b.wav"]
    )
    assert cli.cmd_call(args) == 2
    assert "choose --live or both --in-wav and --out-wav" in capsys.readouterr().err


def test_cmd_call_wav_needs_both_files_exits_2(capsys):
    args = cli.build_parser().parse_args(["call", "--in-wav", "a.wav"])
    assert cli.cmd_call(args) == 2
    assert "WAV mode requires --in-wav and --out-wav" in capsys.readouterr().err


def test_cmd_call_mic_stats_with_video_exits_2(capsys):
    args = cli.build_parser().parse_args(["call", "--video", "--mic-stats"])
    assert cli.cmd_call(args) == 2
    assert "--mic-stats is only available for voice-only calls" in capsys.readouterr().err


def test_cmd_call_without_pairing_exits_1(tmp_path, capsys):
    args = cli.build_parser().parse_args(
        ["call", "--voice", "--credentials-dir", str(tmp_path)]
    )
    assert cli.cmd_call(args) == 1
    assert "Not paired yet" in capsys.readouterr().err
