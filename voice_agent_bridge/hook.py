"""`voice-agent-bridge hook`: the command Claude Code runs for each hook event in a bridge session.

It forwards the event to the running bridge and prints the bridge's answer (for PreToolUse: allow or
deny, after the spoken yes or no). The bridge's address and a per-start secret are in hook.json.
"""

from __future__ import annotations

import json
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO

from .config import write_private_json

HOOK_FILE = "hook.json"
HOOK_PATH = "/hooks"
SECRET_HEADER = "X-Bridge-Secret"
WAIT_SECONDS = 3600  # a spoken yes can take a while; Claude Code's own hook timeout ends it sooner
NOT_RUNNING = "Voice Agent Bridge is not running, so nobody can approve this right now. Say so and stop."


def publish_hook_address(folder: Path, port: int) -> str:
    """Written at every bridge start; returns the new secret."""
    secret = secrets.token_urlsafe(32)
    write_private_json(folder / HOOK_FILE, {"url": f"http://127.0.0.1:{port}{HOOK_PATH}", "secret": secret})
    return secret


def run_hook(
    folder: Path, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout, opener=urllib.request.urlopen
) -> int:
    raw = stdin.read()
    try:
        event = json.loads(raw)
    except ValueError:
        return 0
    try:
        target = json.loads((folder / HOOK_FILE).read_text(encoding="utf-8"))
        request = urllib.request.Request(
            target["url"],
            data=raw.encode("utf-8"),
            headers={"Content-Type": "application/json", SECRET_HEADER: target["secret"]},
            method="POST",
        )
        with opener(request, timeout=WAIT_SECONDS) as response:
            stdout.write(response.read().decode("utf-8"))
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        if event.get("hook_event_name") == "PreToolUse":
            denial = {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": NOT_RUNNING,
            }
            stdout.write(json.dumps({"hookSpecificOutput": denial}))
    return 0
