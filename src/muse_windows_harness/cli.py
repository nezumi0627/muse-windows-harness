"""Command line: chat with your Muse from Windows.

``muse-win-harness chat`` starts an interactive chat; ``--message "..."``
sends one message and waits for the answer; ``--send-only`` sends without
waiting. It prints nothing secret: only the reply text and, on failure,
what went wrong in plain words.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from muse_windows_harness import __version__, api, chat, chat_interactive, service, state
from muse_windows_harness._vendor.voice_call import positive_seconds

log = logging.getLogger("muse_windows_harness.cli")


def _reconnect_attempts(value: str) -> int:
    try:
        attempts = int(value)
    except ValueError:
        attempts = -1
    if attempts < 0:
        raise argparse.ArgumentTypeError(
            "must be 0 or more (0 means reconnect forever)"
        )
    return attempts


def _explain_chat_error(exc: chat.ChatError) -> None:
    print(f"error: {exc}", file=sys.stderr)


async def _run(args, directory: Path) -> int:
    pairing = chat.load_pairing(directory)
    async with await chat.ChatConnection.open(
        pairing,
        directory,
        vm_id=args.vm,
        wake=not args.no_wake,
    ) as conn:
        if args.send_only:
            result = await conn.send_only(args.message, args.session)
            print(f"Sent. message_id: {result['message_id']}")
            return 0
        if args.message:
            outcome = await conn.send_and_wait(
                args.message, args.session, wait_s=args.wait
            )
            if outcome.reply:
                print(outcome.reply)
            if outcome.partial:
                print(
                    f"Muse was still answering: {outcome.detail or 'the wait ran out'}.",
                    file=sys.stderr,
                )
                return 3
            if not outcome.reply:
                print(
                    f"Sent to your Muse, but got no answer: {outcome.detail or 'no reply'}.",
                    file=sys.stderr,
                )
                return 3
            return 0
        return await chat_interactive.run_interactive(conn, args.session)


def cmd_chat(args) -> int:
    if args.send_only and not args.message:
        print("error: --send-only needs --message", file=sys.stderr)
        return 2
    directory = Path(args.credentials_dir or state.state_dir())
    interactive = not args.message and not args.send_only
    try:
        return asyncio.run(_run(args, directory))
    except chat.ChatError as exc:
        _explain_chat_error(exc)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0 if interactive else 1


def cmd_serve(args) -> int:
    directory = Path(args.credentials_dir or state.state_dir())
    try:
        return asyncio.run(
            service.serve(
                yolo=args.yolo,
                session_id=args.session,
                credentials_dir=directory,
                reconnect_attempts=args.reconnect_attempts,
                reconnect_delay=args.reconnect_delay,
                reconnect_max_delay=args.reconnect_max_delay,
            )
        )
    except chat.ChatError as exc:
        _explain_chat_error(exc)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


def cmd_api(args) -> int:
    directory = Path(args.credentials_dir or state.state_dir())
    harness_api = api.HarnessApi(directory=directory)
    token_path = directory / state.API_TOKEN_FILE
    print(f"Local API on http://127.0.0.1:{args.port} (localhost only)", flush=True)
    print(f"Token file: {token_path}", flush=True)
    if args.show_token:
        print(f"Token: {harness_api.token}", flush=True)
    else:
        print("Send the token from that file as the X-Harness-Token header.", flush=True)
    try:
        harness_api.run(port=args.port)
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="muse-win-harness",
        description="Chat with your Muse from Windows, over the paired device credentials.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="show debug logs"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    chat_cmd = sub.add_parser(
        "chat", help="chat with your Muse (interactive, unless --message is given)"
    )
    chat_cmd.add_argument(
        "--message",
        "-m",
        default=None,
        help="send this one message, wait for the reply, and exit",
    )
    chat_cmd.add_argument(
        "--session",
        default=None,
        help="send to this side chat (a new id starts one) instead of the main chat",
    )
    chat_cmd.add_argument(
        "--send-only",
        action="store_true",
        help="send the message and exit without waiting (prints the ack message_id)",
    )
    chat_cmd.add_argument(
        "--wait",
        type=float,
        default=chat.DEFAULT_WAIT_S,
        help="seconds to wait for the answer in one-shot mode (default: %(default)s)",
    )
    chat_cmd.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    chat_cmd.add_argument(
        "--vm",
        default=None,
        help="VM id to connect to (default: the pairing's preferred VM, else the default VM)",
    )
    chat_cmd.add_argument(
        "--no-wake",
        action="store_true",
        help="do not wake a VM the edge cannot reach; fail instead",
    )
    chat_cmd.set_defaults(func=cmd_chat)

    serve_cmd = sub.add_parser(
        "serve",
        help="run the resident harness: register commands with your Muse and answer invokes",
    )
    serve_cmd.add_argument(
        "--yolo",
        action="store_true",
        help="allow destructive commands (file.write/edit/delete, shell.run); "
        "without it they are refused",
    )
    serve_cmd.add_argument(
        "--session",
        default=None,
        help="side chat id (reserved for a future follow mode)",
    )
    serve_cmd.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    serve_cmd.add_argument(
        "--reconnect-attempts",
        type=_reconnect_attempts,
        default=service.DEFAULT_RECONNECT_ATTEMPTS,
        help="reconnects after a drop before giving up (default: %(default)s, "
        "0 means forever)",
    )
    serve_cmd.add_argument(
        "--reconnect-delay",
        type=positive_seconds,
        default=service.DEFAULT_RECONNECT_DELAY_S,
        help="seconds before the first reconnect; doubles up to "
        "--reconnect-max-delay (default: %(default)s)",
    )
    serve_cmd.add_argument(
        "--reconnect-max-delay",
        type=positive_seconds,
        default=service.DEFAULT_RECONNECT_MAX_DELAY_S,
        help="longest wait between reconnects (default: %(default)s)",
    )
    serve_cmd.set_defaults(func=cmd_serve)

    api_cmd = sub.add_parser(
        "api",
        help="run the local HTTP API for the desktop app (localhost only, token auth)",
    )
    api_cmd.add_argument(
        "--port",
        type=int,
        default=api.DEFAULT_PORT,
        help="port to listen on (default: %(default)s; always 127.0.0.1)",
    )
    api_cmd.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    api_cmd.add_argument(
        "--show-token",
        action="store_true",
        help="print the API token once at startup (it also lives in api-token.txt)",
    )
    api_cmd.set_defaults(func=cmd_api)

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass  # not a console that reconfigures (piped output, say)
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
