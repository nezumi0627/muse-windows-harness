"""Voice and video calls: ``muse-win-harness call``.

Wires the vendored SDK's :class:`~muse_windows_harness._vendor.voice_call.VoiceCall`
and :class:`~muse_windows_harness._vendor.video_call.VideoCall` to the
harness's own connection (:class:`~muse_windows_harness.chat.ChatConnection`,
so token refresh, VM pick and wake behave exactly like ``chat``) — but on
its own dedicated session that never registers the device
(``register_device=False``, the SDK voice-call's pattern). A call therefore
runs alongside ``serve`` without stealing the registration ``serve`` holds,
and ``chat`` and ``serve`` keep their registering sessions unchanged.

Audio comes from the microphone and speaker by default (``--live``), or from
a pair of WAV files (``--in-wav`` / ``--out-wav``, PCM16LE mono 24 kHz) for
testing without hardware. A video call shows Muse's H.264 video with
``--video-player`` (mpv/ffplay, or any command reading raw H.264 on stdin),
writes it to a file with ``--video-out``, or — with neither — receives it
without showing it (frames are still counted in the closing summary).

Ending a call: Ctrl-C, ``/quit`` (or ``/exit``) on stdin in live mode, or
EOF — the end of the input WAV in WAV mode (after a short drain so the
reply can finish), or EOF on stdin in live mode. However the call ends,
the run's cleanup sends ``/voice/end-call`` and the command reports
whether the VM acknowledged it (``end_call_acknowledged``).

Real calls are untested here: the VM, microphone, speaker and video
player only exist on the user's PC. See ``tests/test_call.py`` for what
is covered with fakes instead.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sys
import threading
from pathlib import Path
from typing import AsyncIterator

from muse_windows_harness import chat
from muse_windows_harness._vendor.video_call import VideoCall
from muse_windows_harness._vendor.voice_audio import LiveAudio, WavAudio
from muse_windows_harness._vendor.voice_call import (
    TranscriptDelta,
    TranscriptDone,
    VoiceCall,
)

log = logging.getLogger(__name__)

# After WAV input ends, let Muse's reply finish before hanging up.
EOF_GRACE_S = 2.0


class _NullVideoOutput:
    """A video sink that receives frames and shows nothing.

    Used when ``--video`` is given without ``--video-out`` or
    ``--video-player``: the call still carries video, and the closing
    summary still counts the frames Muse sent.
    """

    dropped = 0
    needs_keyframe = False

    def write_unit(self, unit: bytes) -> None:
        pass

    def close(self) -> None:
        pass


class _TranscriptPrinter:
    """Print what Muse says, as its transcript events arrive (voice only)."""

    def __init__(self, out) -> None:
        self._out = out
        self._open = False

    def __call__(self, event) -> None:
        try:
            if isinstance(event, TranscriptDelta):
                if not self._open:
                    self._out.write("Muse: ")
                    self._open = True
                self._out.write(event.text)
                self._out.flush()
            elif isinstance(event, TranscriptDone):
                if self._open:
                    self._out.write("\n")
                    self._open = False
                elif event.text:
                    self._out.write(f"Muse: {event.text}\n")
                self._out.flush()
        except Exception:
            log.warning("could not print call transcript")


def _video_outputs(*, video_out: str | None, video_player: str | None):
    """Muse's video outputs, or a null sink when none were asked for."""
    from muse_windows_harness._vendor.voice_video import (
        VideoOutputs,
        VideoPlayer,
        VideoStream,
        player_command,
    )

    outputs: list = []
    try:
        if video_out == "-":
            if sys.stdout.isatty():
                raise ValueError("--video-out - writes video data; redirect standard output")
            # A private descriptor: the writer thread never holds sys.stdout's lock.
            outputs.append(VideoStream(os.dup(sys.stdout.fileno()), close_fd=True))
        elif video_out:
            target = Path(video_out)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            outputs.append(VideoStream(fd, close_fd=True))
        if video_player:
            command = (
                player_command(video_player)
                if video_player in ("auto", "mpv", "ffplay")
                else shlex.split(video_player)
            )
            if not command:
                raise ValueError("the video player command is empty")
            outputs.append(VideoPlayer(command))
    except BaseException:
        VideoOutputs(outputs).close()
        raise
    if not outputs:
        return _NullVideoOutput()
    return VideoOutputs(outputs)


def _stdin_lines(queue: asyncio.Queue, loop: asyncio.AbstractEventLoop) -> None:
    """Feed stdin lines into ``queue`` (daemon thread); None on EOF."""
    while True:
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError):
            line = ""
        if line == "":
            loop.call_soon_threadsafe(queue.put_nowait, None)
            return
        loop.call_soon_threadsafe(queue.put_nowait, line)


def live_stdin_lines() -> AsyncIterator[str]:
    """One stdin line iterator, shared across calls in a listening loop.

    A wake-word loop starts a new call after each detection; sharing one
    iterator (and its single reader thread) keeps /quit working past the
    first call instead of stranding lines in an orphaned thread's queue.
    """
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    threading.Thread(target=_stdin_lines, args=(queue, loop), daemon=True).start()

    async def stdin_iter() -> AsyncIterator[str]:
        while True:
            line = await queue.get()
            if line is None:
                return
            yield line

    return stdin_iter()


async def _watch_stdin(lines: AsyncIterator[str], task: asyncio.Task) -> None:
    """/quit, /exit or EOF on stdin ends the call."""
    async for raw in lines:
        if raw.strip() in ("/quit", "/exit"):
            task.cancel()
            return
    task.cancel()  # EOF


async def _watching_source(source, eof: asyncio.Event):
    """Yield the source's frames, then mark it exhausted."""
    async for frame in source:
        yield frame
    eof.set()


async def _watch_eof(eof: asyncio.Event, task: asyncio.Task, grace: float) -> None:
    """End the call a short while after the input runs out."""
    await eof.wait()
    await asyncio.sleep(grace)
    task.cancel()


async def run_call(
    *,
    video: bool = False,
    live: bool = True,
    in_wav: str | None = None,
    out_wav: str | None = None,
    full_duplex: bool = False,
    mic_threshold: int = 0,
    mic_stats: bool = False,
    idle_timeout: float = 45,
    overall_timeout: float = 300,
    session_id: str | None = None,
    directory: Path | None = None,
    vm_id: str | None = None,
    wake: bool = True,
    video_out: str | None = None,
    video_player: str | None = None,
    input_lines: AsyncIterator[str] | None = None,
    connect=None,
    report=None,
    # Wake-word admission (``wakeword`` command): the call reads from this
    # source instead of the audio device's frames, and the audio object is
    # owned by the caller (``run_call`` neither creates nor closes it).
    # ``speech_timeout``/``speech_after_bytes`` are the false-wake guard:
    # a voice call that hears no speech within ``speech_timeout`` seconds
    # after the wake word's pre-roll ends as "no_speech".
    audio=None,
    source=None,
    speech_timeout: float | None = None,
    speech_after_bytes: int = 0,
) -> int:
    """Run one call; 0 when it ended, 1 when it failed, 130 when stopped.

    ``input_lines`` is an async iterable of stdin lines (tests); without
    it, live mode reads stdin on a daemon thread. ``report`` is where
    status lines go (stderr when video goes to stdout, else stdout).
    """
    kind = "Video" if video else "Voice"
    report = report if report is not None else (
        sys.stderr if video_out == "-" else sys.stdout
    )
    own_audio = audio is None
    video_output = None
    pairing = chat.load_pairing(directory)
    if video:
        from muse_windows_harness._vendor.rtc.opus import (
            OpusUnavailable,
            ensure_available,
        )

        try:
            ensure_available()
        except OpusUnavailable as exc:
            print(f"Video calls need libopus: {exc}", file=sys.stderr)
            return 2
    try:
        video_output = _video_outputs(video_out=video_out, video_player=video_player) if video else None
    except (OSError, ValueError) as exc:
        print(f"Video output failed: {exc}", file=sys.stderr)
        return 2
    try:
        if live:
            if audio is None:
                audio = LiveAudio()
        else:
            if audio is None:
                audio = WavAudio(in_wav, out_wav)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Audio failed: {exc}", file=sys.stderr)
        return 2

    try:
        async with await chat.ChatConnection.open(
            pairing, directory, vm_id=vm_id, wake=wake, connect=connect,
            register_device=False,
        ) as conn:
            options = dict(
                device_id=pairing["node_id"],
                thread_id=session_id,
                half_duplex=not full_duplex,
                mic_threshold=mic_threshold,
                idle_timeout=idle_timeout,
                overall_timeout=overall_timeout,
            )
            if video:
                call = VideoCall(conn.session, video_output=video_output, **options)
            else:
                call = VoiceCall(
                    conn.session,
                    on_event=_TranscriptPrinter(report),
                    collect_mic_stats=mic_stats,
                    speech_timeout=speech_timeout,
                    speech_after_bytes=speech_after_bytes,
                    **options,
                )
            eof = asyncio.Event()
            raw_source = source if source is not None else audio.frames()
            if live:
                call_source = raw_source
            else:
                call_source = _watching_source(raw_source, eof)
            call_task = asyncio.create_task(
                call.run(call_source, audio, realtime_input=live)
            )
            watchers: list[asyncio.Task] = []
            if live:
                if input_lines is None:
                    input_lines = live_stdin_lines()
                watchers.append(
                    asyncio.create_task(_watch_stdin(input_lines, call_task))
                )
            else:
                watchers.append(
                    asyncio.create_task(_watch_eof(eof, call_task, EOF_GRACE_S))
                )
            try:
                reason = await call_task
            except asyncio.CancelledError:
                # Ctrl-C, /quit, EOF, or the call task's own end: let the
                # call's cleanup send its end-call, then stop with 130.
                # (Returning, rather than re-raising, so the CLI gets a
                # plain exit code instead of a CancelledError.)
                call_task.cancel()
                try:
                    await asyncio.shield(
                        asyncio.gather(call_task, return_exceptions=True)
                    )
                except asyncio.CancelledError:
                    pass  # a second interrupt: stop waiting for the end-call
                return 130
            finally:
                for watcher in watchers:
                    watcher.cancel()
                try:
                    await asyncio.gather(*watchers, return_exceptions=True)
                except asyncio.CancelledError:
                    pass
            print(f"{kind} call ended: {reason}.", file=report)
            if video:
                summary = call.summary()
                if summary["frames"]:
                    print(
                        "Video: {frames} frame(s) ({size}), {fps} fps, "
                        "{kbit_per_s} kbit/s over {transport}.".format(**summary),
                        file=report,
                    )
                else:
                    print("Video: Muse sent no video on this call.", file=report)
            elif mic_stats and call.mic_stats is not None:
                stats = call.mic_stats
                print(
                    f"Mic: {stats.sent_seconds:.3f} s sent, "
                    f"{stats.muted_seconds:.3f} s muted by threshold "
                    f"({stats.muted_fraction:.1%}), "
                    f"{stats.below_threshold_frames} frame(s) below threshold.",
                    file=report,
                )
            if call.cleanup_error is not None:
                print(
                    f"{kind} call failed to end cleanly "
                    f"({type(call.cleanup_error).__name__}).",
                    file=sys.stderr,
                )
                return 1
            if not call.end_call_acknowledged:
                print(
                    "Warning: the VM did not acknowledge the end-call.",
                    file=sys.stderr,
                )
            return 0
    except chat.ChatError:
        raise
    except asyncio.CancelledError:
        # Cancelled while connecting: nothing to clean up yet.
        return 130
    except Exception as exc:
        # Exception bodies from network/device libraries may echo credentials
        # or user data. Keep CLI diagnostics limited to the failure class.
        print(f"{kind} call failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        closables = [video_output]
        if own_audio:
            closables.append(audio)
        for closable in closables:
            if closable is not None:
                try:
                    closable.close()
                except Exception:
                    log.warning("could not close call audio or video output")
