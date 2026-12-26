"""Interactive terminal chat: read a line, send, stream the reply, repeat."""

from __future__ import annotations

import asyncio
import sys
import threading
from typing import AsyncIterator

from muse_windows_harness.chat import ChatConnection, ChatError
from muse_windows_harness._vendor.muse_turn import Reply, TurnEvent

# How long one interactive turn waits for Muse's answer.
TURN_TIMEOUT_S = 15 * 60


class _ReplyRenderer:
    """Print reply text as it streams, like the SDK's LiveReplies.

    Each assistant message prints once as ``Muse: <text>``, with later
    deltas appended; a message whose final text differs from the stream
    reprints as ``Muse (updated):``. Status events are ignored in plain mode.
    """

    def __init__(self, output) -> None:
        self._out = output
        self._texts: dict[str, str] = {}
        self._current: str | None = None

    def __call__(self, event: TurnEvent) -> None:
        if not isinstance(event, Reply):
            return
        previous = self._texts.get(event.message_id, "")
        if event.text == previous and not event.done:
            return
        if self._current != event.message_id:
            self._out.write("\nMuse: " + event.text)
            self._current = event.message_id
        elif event.text.startswith(previous):
            self._out.write(event.text[len(previous):])
        else:
            self._out.write("\nMuse (updated): " + event.text)
        self._texts[event.message_id] = event.text
        if event.done:
            self._out.write("\n")
            self._current = None
        self._out.flush()

    def finish(self) -> None:
        """End the current reply's line, if it is still open."""
        if self._current is not None:
            self._out.write("\n")
            self._out.flush()
            self._current = None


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


async def run_interactive(
    conn: ChatConnection,
    session_id: str | None = None,
    *,
    output=None,
    input_lines: AsyncIterator[str] | None = None,
    turn_timeout: float = TURN_TIMEOUT_S,
) -> int:
    """Interactive terminal chat: read a line, send, stream the reply, repeat.

    ``/quit`` or ``/exit``, Ctrl-C or EOF ends the chat. ``/clear`` clears
    the screen. ``input_lines`` is an async iterable of lines (tests);
    without it, stdin is read on a daemon thread.
    """
    out = output or sys.stdout
    out.write("Chatting with your Muse. /quit or /exit, Ctrl-C or EOF exits.\n")
    out.flush()
    if input_lines is None:
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        threading.Thread(
            target=_stdin_lines, args=(queue, loop), daemon=True
        ).start()

        async def stdin_iter() -> AsyncIterator[str]:
            while True:
                line = await queue.get()
                if line is None:
                    return
                yield line

        input_lines = stdin_iter()
    renderer = _ReplyRenderer(out)
    async for raw in input_lines:
        text = raw.strip()
        if text in ("/quit", "/exit"):
            return 0
        if text == "/clear":
            out.write("\033[2J\033[H")
            out.flush()
            continue
        if not text:
            continue
        try:
            outcome = await conn.send_and_wait(
                text, session_id, wait_s=turn_timeout, emit=renderer
            )
        except ChatError:
            renderer.finish()
            raise
        renderer.finish()
        if outcome.partial:
            out.write(
                f"[Muse was still answering: {outcome.detail or 'the wait ran out'}]\n"
            )
            out.flush()
        elif not outcome.reply:
            out.write(
                f"[Sent, but no answer: {outcome.detail or 'no reply'}]\n"
            )
            out.flush()
    return 0
