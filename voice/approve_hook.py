"""Claude Code PreToolUse hook: ask Triamb on Discord before a command runs.

Claude runs from Discord (voice_server.py /claude) with nobody at the PC, so
the permission prompt it would show can't be answered. Instead this asks the
Pi, which DMs him Approve / Deny buttons. No answer in 10 minutes, or no Pi,
means deny. Stdlib only; voice_server.py passes the URL and token in the env.
"""

import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

# Background sessions (claude --bg) don't inherit the helper's env, so find
# the token and the Pi without it: Funnel first, then the LAN (home router).
TOKEN = os.environ.get("MIMIR_SHARED_TOKEN") or next(
    line.split("=", 1)[1].strip() for line in
    (Path(__file__).parent.parent / "gateway" / ".env").read_text(encoding="utf-8").splitlines()
    if line.startswith("MIMIR_SHARED_TOKEN="))
URLS = ([os.environ["MIMIR_APPROVE_URL"]] if os.environ.get("MIMIR_APPROVE_URL") else []) + [
    "https://your-host.your-tailnet.ts.net/pc/approve", "http://192.168.1.13:8645/pc/approve"]

event = json.load(sys.stdin)
args = event.get("tool_input") or {}
detail = str(args.get("command") or args.get("url") or json.dumps(args))[:1200]
if args.get("description"):
    detail += f"\n# {args['description']}"
project = os.environ.get("MIMIR_PROJECT") or Path(event.get("cwd") or ".").name
payload = json.dumps({"id": uuid.uuid4().hex, "project": project,
                      "tool": event.get("tool_name"), "detail": detail}).encode()

decision = "deny"
deadline = time.time() + 660
url = 0
while time.time() < deadline:
    req = urllib.request.Request(URLS[url], data=payload, headers={
        "X-Mimir-Token": TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            decision = json.load(r).get("decision", "deny")
    except Exception:  # noqa: BLE001 -- unreachable: try the other address
        decision = "deny"
        url = (url + 1) % len(URLS)
        time.sleep(3)
        continue
    if decision != "pending":
        break

allow = decision == "allow"
print(json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow" if allow else "deny",
    "permissionDecisionReason": "Triamb approved it on Discord" if allow
    else "Triamb denied it on Discord, or didn't answer within 10 minutes",
}}))
