"""wakeword.py: Hey Muse listening, detection handoff to a voice call, and
the native-library check — all without a microphone or the native library.

What is NOT covered here (real hardware only, on the user's PC): the real
``WakeWordDetector`` against a live microphone, the acoustic accuracy of
the model, and the actual VM's voice endpoints. The detector is replaced
by a fake that fires on its Nth fed frame; the call is replaced by a fake
``run_call`` (or the real ``run_call`` against the fakes from test_call).
"""

from __future__ import annotations

import asyncio
import io

import pytest

from muse_windows_harness import call, chat, cli, wakeword
from muse_windows_harness._vendor.voice_call import FRAME_BYTES
from muse_windows_harness._vendor.wakeword import WakeWordUnavailableError
from muse_windows_harness._vendor.wakeword_input import WakeWordInput
from test_call import (
    FakeCallConn,
    FakeVoiceCall,
    fake_open_for,
    saved_pairing,
    write_silent_wav,
)

SILENCE = b"\0" * FRAME_BYTES
MARKER = b"\x01" * FRAME_BYTES


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


class FakeDetector:
    """A WakeWordDetector stand-in: fires on its Nth fed frame after reset."""

    def __init__(self, *, fire_on: int = 3) -> None:
        self.fire_on = fire_on
        self.fed = 0
        self.closed = False

    def reset(self) -> None:
        self.fed = 0

    def feed(self, pcm: bytes) -> bool:
        self.fed += 1
        return self.fed >= self.fire_on

    def close(self) -> None:
        self.closed = True


class FailingDetector(FakeDetector):
    def feed(self, pcm: bytes) -> bool:
        raise RuntimeError("native inference failed")


class FakeAudio:
    """LiveAudio/WavAudio stand-in: frames() is fresh on every call.

    ``frames`` is a list of frames, or an async iterable (for an endless
    microphone-like source).
    """

    def __init__(self, frames) -> None:
        self.frames_list = frames
        self.closed = False

    async def frames(self):
        if hasattr(self.frames_list, "__aiter__"):
            async for frame in self.frames_list:
                yield frame
                await asyncio.sleep(0)
            return
        for frame in self.frames_list:
            yield frame
            await asyncio.sleep(0)

    def write(self, pcm: bytes):
        return None

    def flush(self):
        pass

    def close(self):
        self.closed = True


async def _silent_forever():
    while True:
        yield SILENCE
        await asyncio.sleep(0)


async def _empty_lines():
    if False:
        yield


class FakeRunCall:
    """A run_call stand-in: records calls, drains the source, returns scripted codes."""

    def __init__(self, codes=(0,)) -> None:
        self.codes = list(codes)
        self.calls: list[dict] = []
        self.drained: list[bytes] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        source = kwargs.get("source")
        if source is not None:
            async for frame in source:
                self.drained.append(frame)
                await asyncio.sleep(0)
        return self.codes.pop(0) if self.codes else 0


# -- --check ---------------------------------------------------------------

def test_check_detector_ok(monkeypatch, capsys):
    detector = FakeDetector()
    monkeypatch.setattr(wakeword, "make_detector", lambda *a, **k: detector)
    assert wakeword.check_detector() == 0
    assert "Wake-word detector loaded." in capsys.readouterr().out


def test_check_detector_unavailable(monkeypatch, capsys):
    def missing(*args, **kwargs):
        raise WakeWordUnavailableError("Hey Muse library unavailable.")

    monkeypatch.setattr(wakeword, "make_detector", missing)
    assert wakeword.check_detector() == 1
    err = capsys.readouterr().err
    assert "Wake word unavailable" in err
    assert "MUSE_WAKEWORD_LIBRARY" in err


# -- WAV mode: listen once --------------------------------------------------

def test_wav_no_wake_returns_0_without_call(capsys):
    fake_call = FakeRunCall()
    result = run(
        wakeword.run_wakeword(
            live=False,
            in_wav="in.wav",
            out_wav="out.wav",
            detector=FakeDetector(fire_on=99),
            audio=FakeAudio([SILENCE] * 4),
            run_call_fn=fake_call,
        )
    )
    assert result == 0
    assert fake_call.calls == []
    assert "No wake word detected" in capsys.readouterr().out


def test_wav_wake_starts_call_with_preroll_guard(capsys):
    fake_call = FakeRunCall()
    frames = [SILENCE, SILENCE, MARKER, SILENCE, SILENCE]
    result = run(
        wakeword.run_wakeword(
            live=False,
            in_wav="in.wav",
            out_wav="out.wav",
            detector=FakeDetector(fire_on=3),
            audio=FakeAudio(frames),
            run_call_fn=fake_call,
        )
    )
    assert result == 0
    assert len(fake_call.calls) == 1
    made = fake_call.calls[0]
    assert made["video"] is False
    assert made["speech_timeout"] == wakeword.WAKE_SPEECH_TIMEOUT
    # The pre-roll (the wake word itself) goes to the call, not the void.
    assert made["speech_after_bytes"] == 3 * FRAME_BYTES
    assert isinstance(made["source"], WakeWordInput)
    assert made["audio"] is not None
    assert MARKER in fake_call.drained
    out = capsys.readouterr().out
    assert "Hey Muse detected; starting voice call." in out


def test_wav_detector_error_returns_1(capsys):
    fake_call = FakeRunCall()
    result = run(
        wakeword.run_wakeword(
            live=False,
            in_wav="in.wav",
            out_wav="out.wav",
            detector=FailingDetector(),
            audio=FakeAudio([SILENCE] * 2),
            run_call_fn=fake_call,
        )
    )
    assert result == 1
    assert fake_call.calls == []
    assert "listening failed" in capsys.readouterr().err


def test_run_wakeword_detector_unavailable_returns_1(monkeypatch, capsys):
    def missing(*args, **kwargs):
        raise WakeWordUnavailableError("Hey Muse library unavailable.")

    monkeypatch.setattr(wakeword, "make_detector", missing)
    result = run(
        wakeword.run_wakeword(
            live=False,
            in_wav="in.wav",
            out_wav="out.wav",
            audio=FakeAudio([SILENCE]),
            run_call_fn=FakeRunCall(),
        )
    )
    assert result == 1
    assert "MUSE_WAKEWORD_LIBRARY" in capsys.readouterr().err


# -- live mode: loop, --once, timeout --------------------------------------

def test_live_loop_listens_again_after_call(capsys):
    fake_call = FakeRunCall(codes=[0, 130])
    result = run(
        wakeword.run_wakeword(
            live=True,
            detector=FakeDetector(fire_on=2),
            audio=FakeAudio([SILENCE, MARKER]),
            run_call_fn=fake_call,
            input_lines=_empty_lines(),
        )
    )
    assert result == 130
    assert len(fake_call.calls) == 2
    assert "Returning to wake-word listening." in capsys.readouterr().out


def test_live_once_stops_after_first_call():
    fake_call = FakeRunCall(codes=[0])
    result = run(
        wakeword.run_wakeword(
            live=True,
            once=True,
            detector=FakeDetector(fire_on=2),
            audio=FakeAudio([SILENCE, MARKER]),
            run_call_fn=fake_call,
            input_lines=_empty_lines(),
        )
    )
    assert result == 0
    assert len(fake_call.calls) == 1


def test_live_failed_call_stops_listening():
    fake_call = FakeRunCall(codes=[1])
    result = run(
        wakeword.run_wakeword(
            live=True,
            detector=FakeDetector(fire_on=2),
            audio=FakeAudio([SILENCE, MARKER]),
            run_call_fn=fake_call,
            input_lines=_empty_lines(),
        )
    )
    assert result == 1
    assert len(fake_call.calls) == 1


def test_live_wake_timeout_returns_0_without_call(capsys):
    fake_call = FakeRunCall()
    result = run(
        wakeword.run_wakeword(
            live=True,
            wake_timeout=0.05,
            detector=FakeDetector(fire_on=99),
            audio=FakeAudio(_silent_forever()),
            run_call_fn=fake_call,
            input_lines=_empty_lines(),
        )
    )
    assert result == 0
    assert fake_call.calls == []
    assert "No wake word within 0.05 s" in capsys.readouterr().out


# -- run_call accepts the injected listener ---------------------------------

def test_run_call_injected_source_and_guard(tmp_path, monkeypatch, capsys):
    saved_pairing(tmp_path)
    fake = FakeCallConn()
    monkeypatch.setattr(chat.ChatConnection, "open", fake_open_for(fake))
    monkeypatch.setattr(call, "VoiceCall", FakeVoiceCall)
    FakeVoiceCall.instances.clear()
    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    write_silent_wav(in_wav)
    audio = FakeAudio([SILENCE, SILENCE])

    async def source():
        async for frame in audio.frames():
            yield frame

    result = run(
        call.run_call(
            video=False,
            live=False,
            in_wav=str(in_wav),
            out_wav=str(out_wav),
            audio=audio,
            source=source(),
            speech_timeout=5.0,
            speech_after_bytes=FRAME_BYTES,
            directory=tmp_path,
            input_lines=_empty_lines(),
        )
    )
    assert result == 0
    assert len(FakeVoiceCall.instances) == 1
    made = FakeVoiceCall.instances[0]
    assert made.kwargs["speech_timeout"] == 5.0
    assert made.kwargs["speech_after_bytes"] == FRAME_BYTES
    assert made.realtime_input is False
    # Injected audio is owned by the caller: run_call must not close it.
    assert audio.closed is False


# -- CLI --------------------------------------------------------------------

def test_cli_wakeword_check(monkeypatch):
    seen = {}

    def fake_check(**kwargs):
        seen["called"] = True
        return 0

    monkeypatch.setattr(wakeword, "check_detector", fake_check)
    args = cli.build_parser().parse_args(["wakeword", "--check"])
    assert args.func(args) == 0
    assert seen["called"] is True


def test_cli_wakeword_wav_requires_both(capsys):
    args = cli.build_parser().parse_args(
        ["wakeword", "--in-wav", "in.wav"]
    )
    assert args.func(args) == 2
    assert "WAV mode requires" in capsys.readouterr().err


def test_cli_wakeword_live_and_wav_conflict(capsys):
    args = cli.build_parser().parse_args(
        ["wakeword", "--live", "--in-wav", "in.wav", "--out-wav", "out.wav"]
    )
    assert args.func(args) == 2
    assert "choose --live or both" in capsys.readouterr().err


def test_cli_wakeword_bad_sensitivity():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["wakeword", "--sensitivity", "ultra"])
