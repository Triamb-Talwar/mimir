"""A Claude Code channel over Mimir's Discord bot: talk to a LIVE session.

Claude Code spawns this (scripts/claude_live.cmd) as an MCP server over stdio.
It long-polls the Pi for his "live: ..." DMs and pushes each into the session;
Claude answers with the `reply` tool, which the Pi DMs back as Mimir. Permission
prompts are relayed too: the Pi DMs Approve / Deny (the same buttons as
approve_hook.py) and the verdict goes back to Claude Code. Only the Pi, with
the shared token, can put text in front of Claude, and the Pi only takes it
from his own DMs. Stdlib only: newline-delimited JSON-RPC on stdin/stdout.
"""

import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
TOKEN = next(line.split("=", 1)[1].strip() for line in
             (HERE.parent / "gateway" / ".env").read_text(encoding="utf-8").splitlines()
             if line.startswith("MIMIR_SHARED_TOKEN="))
# Funnel works anywhere but not on his home router's DNS; the LAN works at home.
PI_URLS = ["https://your-host.your-tailnet.ts.net/pc", "http://192.168.1.13:8645/pc"]
_pi = [PI_URLS[0]]
_out = threading.Lock()


def send(msg: dict) -> None:
    with _out:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def pi(path: str, payload: dict | None = None, timeout: float = 40) -> dict | None:
    """One call to the Pi, trying the other address if this one fails."""
    for _ in PI_URLS:
        req = urllib.request.Request(
            _pi[0] + path, data=None if payload is None else json.dumps(payload).encode(),
            headers={"X-Mimir-Token": TOKEN, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001 -- unreachable: switch address
            _pi[0] = PI_URLS[(PI_URLS.index(_pi[0]) + 1) % len(PI_URLS)]
    return None


def inbox() -> None:
    while True:
        got = pi("/live/poll")
        if got is None:
            time.sleep(10)
            continue
        for text in got.get("messages", []):
            send({"jsonrpc": "2.0", "method": "notifications/claude/channel",
                  "params": {"content": text, "meta": {"chat_id": "discord"}}})


def relay_permission(p: dict) -> None:
    detail = f"{p.get('description', '')}\n{p.get('input_preview', '')}".strip()
    decision, deadline = "pending", time.time() + 660
    while decision == "pending" and time.time() < deadline:
        got = pi("/approve", {"id": p["request_id"], "project": "live session", "detail": detail})
        decision = (got or {}).get("decision", "pending")
        if got is None:
            time.sleep(5)
    if decision in ("allow", "deny"):  # no answer: the terminal dialog stays open
        send({"jsonrpc": "2.0", "method": "notifications/claude/channel/permission",
              "params": {"request_id": p["request_id"], "behavior": decision}})


REPLY_TOOL = {
    "name": "reply",
    "description": "Send a message to Triamb on Discord (via Mimir). Keep it short: he reads it on his phone.",
    "inputSchema": {"type": "object", "properties": {
        "chat_id": {"type": "string", "description": "chat_id from the <channel> tag"},
        "text": {"type": "string", "description": "the message"}}, "required": ["text"]},
}


def handle(msg: dict) -> None:
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
            "capabilities": {"experimental": {"claude/channel": {}, "claude/channel/permission": {}},
                             "tools": {}},
            "serverInfo": {"name": "mimir-live", "version": "0.1.0"},
            "instructions": ("Triamb messages you from Discord through his assistant Mimir. His "
                             "messages arrive as <channel source=\"mimir-live\" chat_id=\"discord\">. "
                             "Answer with the reply tool; he can't see this terminal."),
        }})
        threading.Thread(target=inbox, daemon=True).start()
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [REPLY_TOOL]}})
    elif method == "tools/call":
        text = str((msg["params"].get("arguments") or {}).get("text") or "")
        ok = pi("/live/reply", {"text": text}) is not None
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": "sent" if ok else "could not reach Mimir"}],
            "isError": not ok}})
    elif method == "notifications/claude/channel/permission_request":
        threading.Thread(target=relay_permission, args=(msg["params"],), daemon=True).start()
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif mid is not None:  # any other request: say so rather than hang the client
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no {method}"}})


if __name__ == "__main__":
    for line in sys.stdin:
        if line.strip():
            handle(json.loads(line))
