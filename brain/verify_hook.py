"""Claude Code Stop hook: Mimir may not end a turn on an unverified real-world action,
and a device job that worked gets a "save it as a routine?" offer.

A coding agent can't call it fixed while tests are red; this is that for the
real world. If the last thing Mimir did to his phone, TV or Spotify wasn't
followed by a look at the result, the turn is sent back once with "verify it
first" (2026-11-10: it claimed taps and playback it never checked). The skills
also said "offer to save the routine" and it never did, so this asks for that too.

Exit 2 = block stopping, stderr goes to the model. stop_hook_active = we already
sent it back once: let it finish (no loops). Stdlib only; it runs unsandboxed,
so keep it tiny and read-only.
"""
import json
import sys

#: Tool calls that change the world (gateway tool name, via the mimir MCP tools).
ACTIONS = ("tap", "type", "swipe", "scroll", "open", "press", "back", "home", "media", "play", "pause",
           "resume", "next", "previous", "volume", "power_on", "power_off", "app", "youtube", "key",
           "macro.run", "run_steps")
#: Calls that look at the result.
CHECKS = ("describe_screen", "look", "status", "now_playing", "foreground_app", "screen_time", "playlists",
          "read", "assert_text")


def _name(call: dict) -> str:
    inp = call.get("input") or {}
    return f"{call.get('name', '')}:{inp.get('tool') or inp.get('action') or ''}".lower()


def _tool(c: str) -> str:
    return c.split(":")[-1] or c.split("__")[-1]


def turn_calls(transcript_lines: list[str]) -> tuple[list[str], bool]:
    """This turn's tool calls, and whether the last one checked itself."""
    calls: list[str] = []
    verified_result = False
    for line in transcript_lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        content = (d.get("message") or {}).get("content")
        if d.get("type") == "user" and isinstance(content, str):
            calls, verified_result = [], False  # his new message starts a new turn
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "tool_use":
                calls.append(_name(part))
                if _tool(calls[-1]).startswith(ACTIONS):  # a later read (calendar, todo) keeps it verified
                    verified_result = False
            elif part.get("type") == "tool_result" and "verified" in str(part.get("content")):
                verified_result = True  # the tool checked itself (Spotify device, TV state)
    return calls, verified_result


def unverified(transcript_lines: list[str]) -> str | None:
    """The last action of this turn if nothing checked it afterwards, else None."""
    calls, verified_result = turn_calls(transcript_lines)
    last_action = None
    for c in calls:
        tool = _tool(c)
        if any(tool.startswith(k) for k in CHECKS):
            last_action = None
        elif any(tool.startswith(a) for a in ACTIONS):
            last_action = c
    return None if verified_result else last_action


def worth_saving(transcript_lines: list[str]) -> bool:
    """Four or more device steps done by hand: offer to save them, or to improve the routine
    if one exists (routines are recipes to improve, not fixed paths: his rule)."""
    calls, _ = turn_calls(transcript_lines)
    steps = sum(_tool(c).startswith(ACTIONS + ("shizuku.shell",)) for c in calls)
    return steps >= 4 and not any("macro.run" in c or "macro.save" in c for c in calls)


def main() -> int:
    event = json.load(sys.stdin)
    if event.get("stop_hook_active"):
        return 0
    try:
        with open(event["transcript_path"], encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (KeyError, OSError):
        return 0
    action = unverified(lines)
    if action:
        print(f"Before replying, verify that your last action ({action}) actually worked: look at the result "
              "(describe_screen / now_playing / tv status), and report what you SEE, not what you asked for. "
              "If it didn't work, take the next route. Then write your whole reply again, covering every part "
              "of his message (it replaces your last one).", file=sys.stderr)
        return 2
    if worth_saving(lines):
        print("If that job worked, write your reply again in full (it replaces your last message) and end it with "
              "ONE line offering to save it as a routine, or to update the existing one if this way was faster or "
              "surer (macro.list shows them), so next time takes seconds (macro.save on his yes: a name, only "
              "the steps that worked, a check step last; it asks his tap). If it didn't work or was a one-off, "
              "just repeat your reply.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
