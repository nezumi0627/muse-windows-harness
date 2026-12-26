"""Wake word: ``muse-win-harness wakeword``.

Listens locally for "Hey Muse" and starts a voice call on detection — the
SDK's own pattern (:class:`~muse_windows_harness._vendor.wakeword_input.WakeWordInput`
in front of the 24 kHz voice call): only the detector sees waiting audio;
the call gets the wake word's 1-second pre-roll plus the capture that
follows, and the detector is paused for the whole call. In live mode the
command returns to listening after the call ends; in WAV mode it runs once
and stops.

A false wake still opens a call, but one that hears no speech after the
pre-roll ends within ``WAKE_SPEECH_TIMEOUT`` seconds (the SDK's guard), so
a stray detection does not leave an open microphone.

The detector is the vendored SDK's native runner
(:class:`~muse_windows_harness._vendor.wakeword.WakeWordDetector`), which
needs its native library (``libmuse_wakeword.so``). That library is built
for Linux by the SDK's ``linux/wakeword/setup.sh``; there is no Windows
build bundled with this harness, and the runner itself is built on the
ESP32 TFLite Micro stack, so a Windows build is a port, not a recompile.
Until one exists, ``wakeword`` on Windows fails fast with instructions
(see :func:`check_detector`); the listening loop, detection handoff and
call start are wired and covered by tests with a fake detector instead.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import AsyncIterator

from muse_windows_harness import call, chat
from muse_windows_harness._vendor.voice_audio import LiveAudio, WavAudio
from muse_windows_harness._vendor.wakeword import (
    WakeWordDetector,
    WakeWordUnavailableError,
)
from muse_windows_harness._vendor.wakeword_input import WakeWordInput

# Seconds a call started by a wake word waits for the caller to speak
# (the SDK's WAKE_SPEECH_TIMEOUT in its CLI).
WAKE_SPEECH_TIMEOUT = 5.0

_LIBRARY_HELP = (
    "The Hey Muse detector needs its native library (libmuse_wakeword.so), "
    "built with linux/wakeword/setup.sh from the Muse Gadget SDK. There is "
    "no Windows build bundled with this harness, and the runner is built on "
    "the ESP32 TFLite Micro stack, so a Windows build would be a port, not "
    "a recompile. Point MUSE_WAKEWORD_LIBRARY at a compatible library if "
    "one becomes available, and re-check with "
    "`muse-win-harness wakeword --check`."
)


def make_detector(model_path: str | None = None, sensitivity: str = "default"):
    """Build the native Hey Muse detector (raises WakeWordUnavailableError
    when the library or model is missing)."""
    return WakeWordDetector(model_path=model_path, sensitivity=sensitivity)


def check_detector(*, model_path: str | None = None, sensitivity: str = "default") -> int:
    """``--check``: load the native detector without opening a microphone.

    Returns 0 when the detector loads, 1 when the library or model is
    unusable. This is the fastest way to see whether ``wakeword`` can run
    on this machine at all.
    """
    try:
        detector = make_detector(model_path, sensitivity)
    except WakeWordUnavailableError as exc:
        print(f"Wake word unavailable: {exc}", file=sys.stderr)
        print(_LIBRARY_HELP, file=sys.stderr)
        return 1
    detector.close()
    print("Wake-word detector loaded.")
    return 0


async def run_wakeword(
    *,
    live: bool = True,
    in_wav: str | None = None,
    out_wav: str | None = None,
    model_path: str | None = None,
    sensitivity: str = "default",
    wake_timeout: float | None = None,
    once: bool = False,
    session_id: str | None = None,
    directory: Path | None = None,
    vm_id: str | None = None,
    wake: bool = True,
    idle_timeout: float = 45,
    overall_timeout: float = 300,
    input_lines: AsyncIterator[str] | None = None,
    connect=None,
    report=None,
    # Tests inject these; the real command builds them.
    detector=None,
    audio=None,
    run_call_fn=None,
) -> int:
    """Listen for Hey Muse and start a voice call on each detection.

    Returns 0 when listening ended cleanly (input EOF, timeout, or one
    call in ``--once``/WAV mode), 1 when it failed, 2 for bad audio, and
    130 when stopped. A call that ends with a non-zero code stops the
    loop: a failed call must not silently send the command back to
    listening.
    """
    report = report if report is not None else sys.stdout
    run_call_fn = run_call_fn if run_call_fn is not None else call.run_call
    own_audio = audio is None
    try:
        if audio is None:
            audio = LiveAudio() if live else WavAudio(in_wav, out_wav)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Audio failed: {exc}", file=sys.stderr)
        return 2
    own_detector = detector is None
    try:
        if detector is None:
            detector = make_detector(model_path, sensitivity)
    except WakeWordUnavailableError as exc:
        print(f"Wake word unavailable: {exc}", file=sys.stderr)
        print(_LIBRARY_HELP, file=sys.stderr)
        return 1
    if live and input_lines is None:
        input_lines = call.live_stdin_lines()
    try:
        while True:
            listener = WakeWordInput(audio.frames(), detector, realtime=live)
            try:
                print("Listening locally for Hey Muse (Ctrl-C to stop).", file=report)
                try:
                    if wake_timeout:
                        detected = await asyncio.wait_for(
                            listener.wait(), wake_timeout
                        )
                    else:
                        detected = await listener.wait()
                except asyncio.TimeoutError:
                    print(
                        f"No wake word within {wake_timeout:g} s; stopping.",
                        file=report,
                    )
                    return 0
                except Exception as exc:
                    print(
                        f"Wake-word listening failed ({type(exc).__name__}).",
                        file=sys.stderr,
                    )
                    return 1
                if not detected:
                    print("No wake word detected (input ended).", file=report)
                    return 0
                print("Hey Muse detected; starting voice call.", file=report)
                rc = await run_call_fn(
                    video=False,
                    live=live,
                    in_wav=in_wav,
                    out_wav=out_wav,
                    idle_timeout=idle_timeout,
                    overall_timeout=overall_timeout,
                    session_id=session_id,
                    directory=directory,
                    vm_id=vm_id,
                    wake=wake,
                    input_lines=input_lines,
                    connect=connect,
                    report=report,
                    audio=audio,
                    source=listener,
                    speech_timeout=WAKE_SPEECH_TIMEOUT,
                    speech_after_bytes=listener.preroll_bytes,
                )
            finally:
                await listener.aclose()
            if not live or once:
                return rc
            if rc != 0:
                return rc
            print("Returning to wake-word listening.", file=report)
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopped listening.", file=report)
        return 130
    except chat.ChatError:
        raise
    except Exception as exc:
        # Exception bodies from network/device libraries may echo credentials
        # or user data. Keep CLI diagnostics limited to the failure class.
        print(f"Wake word failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        if own_detector and detector is not None:
            try:
                detector.close()
            except Exception:
                pass
        if own_audio and audio is not None:
            try:
                audio.close()
            except Exception:
                pass
