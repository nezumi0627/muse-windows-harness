"""Command line: chat with your Muse from Windows.

``muse-win-harness chat`` starts an interactive chat; ``--message "..."``
sends one message and waits for the answer; ``--send-only`` sends without
waiting. It prints nothing secret: only the reply text and, on failure,
what went wrong in plain words.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from muse_windows_harness import (
    __version__,
    api,
    call,
    chat,
    chat_interactive,
    service,
    sessions,
    state,
    vm_history,
    wakeword,
)
from muse_windows_harness._vendor.voice_call import positive_seconds

log = logging.getLogger("muse_windows_harness.cli")


def _mic_threshold(value: str) -> int:
    try:
        threshold = int(value)
    except ValueError:
        threshold = -1
    if not 0 <= threshold <= 32767:
        raise argparse.ArgumentTypeError("must be an integer from 0 to 32767")
    return threshold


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


def cmd_call(args) -> int:
    if args.video_out or args.video_player:
        if not args.video:
            print("error: --video-out/--video-player need --video", file=sys.stderr)
            return 2
    if args.mic_stats and args.video:
        print("error: --mic-stats is only available for voice-only calls", file=sys.stderr)
        return 2
    live = args.live if args.live is not None else not (args.in_wav or args.out_wav)
    if live and (args.in_wav or args.out_wav):
        print("error: choose --live or both --in-wav and --out-wav", file=sys.stderr)
        return 2
    if not live and not (args.in_wav and args.out_wav):
        print("error: WAV mode requires --in-wav and --out-wav", file=sys.stderr)
        return 2
    directory = Path(args.credentials_dir or state.state_dir())
    try:
        return asyncio.run(
            call.run_call(
                video=args.video,
                live=live,
                in_wav=args.in_wav,
                out_wav=args.out_wav,
                full_duplex=args.full_duplex,
                mic_threshold=args.mic_threshold,
                mic_stats=args.mic_stats,
                idle_timeout=args.idle_timeout,
                overall_timeout=args.overall_timeout,
                session_id=args.session,
                directory=directory,
                vm_id=args.vm,
                wake=not args.no_wake,
                video_out=args.video_out,
                video_player=args.video_player,
            )
        )
    except chat.ChatError as exc:
        _explain_chat_error(exc)
        return 1
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nCall stopped.")
        return 130


def cmd_wakeword(args) -> int:
    if args.check:
        return wakeword.check_detector(
            model_path=args.model, sensitivity=args.sensitivity
        )
    live = args.live if args.live is not None else not (args.in_wav or args.out_wav)
    if live and (args.in_wav or args.out_wav):
        print("error: choose --live or both --in-wav and --out-wav", file=sys.stderr)
        return 2
    if not live and not (args.in_wav and args.out_wav):
        print("error: WAV mode requires --in-wav and --out-wav", file=sys.stderr)
        return 2
    directory = Path(args.credentials_dir or state.state_dir())
    try:
        return asyncio.run(
            wakeword.run_wakeword(
                live=live,
                in_wav=args.in_wav,
                out_wav=args.out_wav,
                model_path=args.model,
                sensitivity=args.sensitivity,
                wake_timeout=args.timeout,
                once=args.once,
                session_id=args.session,
                directory=directory,
                vm_id=args.vm,
                wake=not args.no_wake,
                idle_timeout=args.idle_timeout,
                overall_timeout=args.overall_timeout,
            )
        )
    except chat.ChatError as exc:
        _explain_chat_error(exc)
        return 1
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopped listening.")
        return 130


def _print_probe_result(result: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    for probe in result["probes"]:
        summary = probe.get("summary")
        detail = json.dumps(summary, ensure_ascii=False) if summary else ""
        error = f" error={probe['error']}" if probe.get("error") else ""
        print(
            f"{probe['method']} {probe['path']} -> "
            f"status={probe['status']} ok={probe['ok']}{error} {detail}"
        )
    remote = result.get("remote_sessions")
    if remote:
        print(f"remote sessions: {len(remote)} (cached: {result['cached']})")
        for row in remote:
            print(f"  {row['id']}  {row.get('title') or ''}")
    else:
        print("remote sessions: none found")


def cmd_sessions(args) -> int:
    directory = Path(args.credentials_dir or state.state_dir())
    command = args.sessions_command
    try:
        if command == "list":
            registry = sessions.SessionRegistry(directory)
            found = registry.list()
            if args.json:
                print(json.dumps({"sessions": found}, ensure_ascii=False, indent=2))
            else:
                for entry in found:
                    last = entry["last_ts"] or "-"
                    print(
                        f"{entry['id']}  {entry['title']} "
                        f"({entry['source']}, {entry['message_count']} messages, {last})"
                    )
            return 0
        if command == "new":
            created = sessions.SessionRegistry(directory).create(args.title)
            print(f"{created['id']}  {created['title']}")
            return 0
        if command == "rename":
            renamed = sessions.SessionRegistry(directory).rename(args.id, args.title)
            print(f"{renamed['id']}  {renamed['title']}")
            return 0
        if command == "check":
            exists = asyncio.run(
                sessions.check_session_exists(directory, args.id)
            )
            print(f"exists: {'true' if exists else 'false'}")
            return 0 if exists else 3
        if command == "probe":
            result = asyncio.run(
                sessions.probe_sessions(directory, args.session_id)
            )
            _print_probe_result(result, as_json=args.json)
            return 0
        if command == "history":
            result = asyncio.run(
                vm_history.fetch_vm_history(directory, args.limit)
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"VM history: {len(result['messages'])} messages "
                    f"(channel {result['channel']}, HTTP {result['status']})"
                )
                for message in result["messages"]:
                    session = message.get("session_id") or "-"
                    ts = message.get("ts") or "-"
                    print(
                        f"[{message['id']}] {message['role']} "
                        f"({session}, {ts}): {message['text']}"
                    )
            return 0
    except chat.ChatError as exc:
        _explain_chat_error(exc)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"error: unknown sessions command {command!r}", file=sys.stderr)
    return 2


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

    call_cmd = sub.add_parser(
        "call",
        help="start a realtime voice call with your Muse (--video for video)",
    )
    kind = call_cmd.add_mutually_exclusive_group()
    kind.add_argument(
        "--voice",
        action="store_true",
        help="voice-only call (the default when neither --voice nor --video is given)",
    )
    kind.add_argument(
        "--video",
        action="store_true",
        help="video call: Muse's video goes to --video-player or --video-out, "
        "or is received without being shown",
    )
    call_cmd.add_argument(
        "--live",
        action="store_true",
        default=None,
        help="use the microphone and speaker (the default without --in-wav/--out-wav)",
    )
    call_cmd.add_argument(
        "--in-wav",
        default=None,
        help="PCM16LE mono 24 kHz input WAV (with --out-wav, instead of --live)",
    )
    call_cmd.add_argument(
        "--out-wav",
        default=None,
        help="write played reply audio to this WAV (with --in-wav, instead of --live)",
    )
    call_cmd.add_argument(
        "--full-duplex",
        action="store_true",
        help="disable speaker mic gating; use headphones",
    )
    call_cmd.add_argument(
        "--mic-threshold",
        type=_mic_threshold,
        default=0,
        help="optional RMS mic gate, 0 disables it (range 0-32767)",
    )
    call_cmd.add_argument(
        "--mic-stats",
        action="store_true",
        help="report how much input --mic-threshold muted (voice-only calls)",
    )
    call_cmd.add_argument(
        "--idle-timeout",
        type=positive_seconds,
        default=45,
        help="hang up after this many inactive seconds (default: %(default)s)",
    )
    call_cmd.add_argument(
        "--overall-timeout",
        type=positive_seconds,
        default=300,
        help="maximum call seconds (default: %(default)s)",
    )
    call_cmd.add_argument(
        "--session",
        default=None,
        help="side chat id to call in (a new id starts one) instead of the main chat",
    )
    call_cmd.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    call_cmd.add_argument(
        "--vm",
        default=None,
        help="VM id to connect to (default: the pairing's preferred VM, else the default VM)",
    )
    call_cmd.add_argument(
        "--no-wake",
        action="store_true",
        help="do not wake a VM the edge cannot reach; fail instead",
    )
    call_cmd.add_argument(
        "--video-out",
        metavar="FILE",
        default=None,
        help="with --video: write Muse's video as H.264 to FILE (- for standard output)",
    )
    call_cmd.add_argument(
        "--video-player",
        nargs="?",
        const="auto",
        metavar="PLAYER",
        default=None,
        help="with --video: show Muse's video: auto (the default), mpv, ffplay, "
        "or a command that reads raw H.264 on standard input",
    )
    call_cmd.set_defaults(func=cmd_call)

    wakeword_cmd = sub.add_parser(
        "wakeword",
        help="listen locally for Hey Muse and start a voice call on detection",
    )
    wakeword_cmd.add_argument(
        "--check",
        action="store_true",
        help="only check that the native Hey Muse detector loads (no microphone)",
    )
    wakeword_cmd.add_argument(
        "--live",
        action="store_true",
        default=None,
        help="use the microphone (the default without --in-wav/--out-wav)",
    )
    wakeword_cmd.add_argument(
        "--in-wav",
        default=None,
        help="PCM16LE mono 24 kHz input WAV (with --out-wav, instead of --live)",
    )
    wakeword_cmd.add_argument(
        "--out-wav",
        default=None,
        help="write played reply audio to this WAV (with --in-wav, instead of --live)",
    )
    wakeword_cmd.add_argument(
        "--model",
        default=None,
        help="wake-word model file (default: the detector's embedded model)",
    )
    wakeword_cmd.add_argument(
        "--sensitivity",
        choices=["low", "default", "high"],
        default="default",
        help="detection sensitivity (default: %(default)s)",
    )
    wakeword_cmd.add_argument(
        "--timeout",
        type=positive_seconds,
        default=None,
        help="stop listening after this many seconds without a wake word",
    )
    wakeword_cmd.add_argument(
        "--once",
        action="store_true",
        help="in live mode, stop after the first call instead of listening again",
    )
    wakeword_cmd.add_argument(
        "--idle-timeout",
        type=positive_seconds,
        default=45,
        help="hang up the started call after this many inactive seconds "
        "(default: %(default)s)",
    )
    wakeword_cmd.add_argument(
        "--overall-timeout",
        type=positive_seconds,
        default=300,
        help="maximum seconds for the started call (default: %(default)s)",
    )
    wakeword_cmd.add_argument(
        "--session",
        default=None,
        help="side chat id to call in (a new id starts one) instead of the main chat",
    )
    wakeword_cmd.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    wakeword_cmd.add_argument(
        "--vm",
        default=None,
        help="VM id to connect to (default: the pairing's preferred VM, else the default VM)",
    )
    wakeword_cmd.add_argument(
        "--no-wake",
        action="store_true",
        help="do not wake a VM the edge cannot reach; fail instead",
    )
    wakeword_cmd.set_defaults(func=cmd_wakeword)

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

    sessions_cmd = sub.add_parser(
        "sessions",
        help="list and manage chats (sessions): local registry, existence checks, and the session/list probe",
    )
    sessions_sub = sessions_cmd.add_subparsers(dest="sessions_command", required=True)

    sessions_list = sessions_sub.add_parser(
        "list", help="list sessions: main first, then newest-first"
    )
    sessions_list.add_argument(
        "--json", action="store_true", help="print the list as JSON"
    )
    sessions_list.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )

    sessions_new = sessions_sub.add_parser(
        "new", help="register a new local session id (the chat itself is created on first send)"
    )
    sessions_new.add_argument("--title", default=None, help="title for the new session")
    sessions_new.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )

    sessions_rename = sessions_sub.add_parser(
        "rename", help="change a session's local title only (the VM side is never renamed)"
    )
    sessions_rename.add_argument("id", help="session id to rename")
    sessions_rename.add_argument("title", help="new title")
    sessions_rename.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )

    sessions_check = sessions_sub.add_parser(
        "check", help="check whether Muse has a side chat with this id (exit 0 if it exists, 3 if not)"
    )
    sessions_check.add_argument("id", help="session id to check")
    sessions_check.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )

    sessions_probe = sessions_sub.add_parser(
        "probe",
        help="run the read-only api/session/list probes (RESEARCH.md §1.1) on a non-registering connection",
    )
    sessions_probe.add_argument(
        "--session-id",
        default=None,
        help="known session id: also probes GET /api/session/list/<id>",
    )
    sessions_probe.add_argument(
        "--json", action="store_true", help="print the probe result as JSON"
    )
    sessions_probe.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )

    sessions_history = sessions_sub.add_parser(
        "history",
        help="fetch the VM's own chat history (GET /chat/history) on a non-registering connection",
    )
    sessions_history.add_argument(
        "--limit",
        type=int,
        default=vm_history.DEFAULT_LIMIT,
        help="how many recent events to ask for (default 20, max 100)",
    )
    sessions_history.add_argument(
        "--json", action="store_true", help="print the history as JSON"
    )
    sessions_history.add_argument(
        "--credentials-dir",
        default=None,
        help="state directory (default: %%LOCALAPPDATA%%\\MuseGadgetPair)",
    )
    sessions_cmd.set_defaults(func=cmd_sessions)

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
