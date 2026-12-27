"""Chat-list probe (RESEARCH.md §1.1). Read-only: sends no chat messages.

Runs the four ``api/session/list`` probes over a non-registering
connection (``register_device=False``, so it never takes over ``serve``'s
device registration) and prints one line per probe. A 404 / non-2xx
status is a normal result, not a crash: it just means that path is not
the list endpoint. When a probe returns a session array, the rows are
cached as the remote source in ``sessions.json`` (see
``muse_windows_harness.sessions``); the shared implementation lives
there, so this script and ``muse-win-harness sessions probe`` cannot
drift apart.

Usage:
    py probe_session_list.py [<known session_id>]
"""

import asyncio
import json
import sys

from muse_windows_harness import chat, sessions


async def main() -> int:
    known = sys.argv[1] if len(sys.argv) > 1 else None
    try:
        result = await sessions.probe_sessions(session_id=known)
    except chat.ChatError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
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
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
