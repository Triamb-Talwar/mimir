"""Single tool dispatch entry point for the gateway.

Originally ported from companion/server.py's tool_pc_*, tool_phone_* and
tool_operator_* functions. companion/ has since been deleted; read it in git
history before commit fed6bec if you need the v1 source.

Note on pc.* paths: they hit /games/status, /games/grace, /games/block,
/games/close, /apps/running, /apps/open and /focus/mode — not the /status,
/grace, ... shorthand an earlier brief used. The endpoints below are the real
ones the Windows agent serves.

Design note — the escalation ladder. Phone actions should be taken at the
highest rung that works, and dropping a rung should be a deliberate fallback
rather than a default:

  1. deep link / intent   phone.open_url        — addressed, no screen reasoning
  2. resource id          phone.tap_id          — survives translation and reflow
  3. visible text         phone.tap_text        — semi-semantic, brittle by default
  4. raw coordinates      phone.tap_coordinates — last resort, never a happy path

Rung 4 is where cost and flakiness live: every observation is re-sent on every
later step, so a run that flails there pays superlinearly.

OCR used to sit at rung 4 and was removed once rungs 1-2 were proven on-device
(one tool call, cheap model, correct recipient). Keeping it would have kept
pixel-guessing available as a plausible-looking option when it never was.
"""

import asyncio
import json
import logging
import re
import shlex
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from . import (calendar_api, google, memory_jobs, night, pc_link, policy, scheduler, screen_compact,
               shortcuts, spotify, tv, video, vision, windows_agent, workboard)
from .phone_hub import hub
from .state import store

log = logging.getLogger("mimir.gateway.tools")

MAX_RUN_STEPS = 15

#: The walls Mimir can't cross on its own (his "fewest taps" list, 2026-11-09):
#: loosening his limits or rules beyond what the capped tools allow, and giving
#: up the phone lock. app.py asks his tap for these, matched anywhere in the
#: args too (a scheduled action, operator steps); macros may not contain them.
NEEDS_TAP = ("policy.set_quota", "policy.set_lockdown", "policy.unblock",
             "policy.set_debug_lock", "phone.release_device_owner",
             "night_start_hour", "night_end_hour",  # config.set keys for the night lock
             "macro.save",  # a new routine is his call: he taps Approve on what it'll do
             "mimir.deploy",  # shipping a change to Mimir itself
             "calendar.delete")  # deleting is irreversible: always his tap (2026-12-21)
_MACROS = "macros"  # name -> {steps, note, runs, fails}


#: The phone terminal (Shizuku runs it as adb's shell user). One plain command that starts
#: with one of these: enough to drive and read the phone, never packages, permissions,
#: accounts or the Mimir app (his limits live there). This list is a wall.
SHELL_OK = ("am start ", "input ", "dumpsys ", "cmd bluetooth_manager enable", "cmd bluetooth_manager disable",
            "cmd media_session dispatch ", "svc bluetooth ", "settings get ", "getprop")


def _shell_refusal(command: str) -> str | None:
    cmd = " ".join(command.split())
    if not cmd or any(c in cmd for c in ";&|`$<>\\\n") or "mimir" in cmd.lower():
        return "one plain command: no ; & | ` $ < > \\, nothing naming the Mimir app"
    if not cmd.startswith(SHELL_OK):
        return f"not on the phone-terminal list; commands must start with one of {list(SHELL_OK)}"
    return None


async def _phone_shell(args: dict[str, Any]) -> dict[str, Any]:
    """shizuku.shell {command, grep?, expect?}: grep = a regex the output is filtered to
    (the gateway adds the pipe), expect = a regex the output must contain, or ok is false
    (a check a saved routine can stop on)."""
    command = str(args.get("command") or "")
    if bad := _shell_refusal(command):
        return {"ok": False, "error": bad}
    if args.get("grep"):
        command += f" | grep -iE {shlex.quote(str(args['grep']))} | head -60"
    out = await hub.call_phone_tool("shizuku.shell", {"command": command}, False)
    if out.get("ok") is not False and args.get("expect") and not re.search(str(args["expect"]), str(out.get("stdout")), re.I):
        out = {**out, "ok": False, "error": f"output doesn't contain {args['expect']!r}"}
    return out


async def _macro(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """A phone routine that worked, saved once and replayed without the LLM
    working it out again ("open Maps and navigate home"). Steps are
    operator.run_steps steps; put a screen.assert_text after the key ones so a
    changed screen stops the replay instead of tapping blind."""
    macros: dict = store().get(_MACROS, {})
    key = str(args.get("name") or "").strip().lower()
    if name == "macro.list":
        # The steps themselves: a routine is a recipe to read and adapt, not a rail (his rule, 2026-11-10).
        return {"ok": True, "macros": {k: {"note": v.get("note"), "steps": v["steps"],
                                           "runs": v.get("runs", 0), "fails": v.get("fails", 0)}
                                       for k, v in macros.items()}}
    if not key:
        return {"ok": False, "error": "give the macro a name"}
    if name == "macro.save":
        steps = args.get("steps")
        if not isinstance(steps, list) or not steps or len(steps) > MAX_RUN_STEPS:
            return {"ok": False, "error": f"steps: 1-{MAX_RUN_STEPS} operator steps"}
        blob = str(steps)
        if any(t in blob for t in NEEDS_TAP) or "operator." in blob or "macro." in blob:
            return {"ok": False, "error": "a macro can't contain tap-only, operator or macro tools"}
        macros[key] = {"steps": steps, "note": str(args.get("note") or ""), "runs": 0, "fails": 0}
        store().put(_MACROS, macros)
        return {"ok": True, "saved": key, "steps": len(steps)}
    if key not in macros:
        return {"ok": False, "error": f"no macro {key!r}; macro.list shows them"}
    if name == "macro.delete":
        del macros[key]
        store().put(_MACROS, macros)
        return {"ok": True, "deleted": key}
    out = await _run_steps({"steps": macros[key]["steps"], "observe_after": args.get("observe_after")})
    macros = store().get(_MACROS, {})
    m = macros.get(key, {})
    m["runs"], m["fails"] = m.get("runs", 0) + 1, m.get("fails", 0) + (0 if out.get("ok") else 1)
    store().put(_MACROS, macros)
    if not out.get("ok"):
        out["note"] = ("the routine stopped at that step: the phone changed, not the goal. Finish the job your "
                       "own way, then offer to update the routine with what worked")
    return out


async def _trace(name: str, status: str, ok: Any = None) -> None:
    """What Mimir is doing right now, for the app's live status strip (brain turns only)."""
    if hub.driver and name not in ("phone.status", "usage.today"):
        try:
            await hub.push({"type": "tool_trace", "tool": name, "status": status, "ok": ok, "by": hub.driver})
        except Exception:  # noqa: BLE001 — a status line must never break the tool
            pass


async def _pc_screen(action: str, args: dict[str, Any]) -> dict[str, Any]:
    """look {question} · elements {filter?} · find {target} · click {x,y | target, button?, double?} · type {text} ·
    key {key: 'ctrl+l'} · scroll {amount} · release (he said carry on). Coordinates are
    the screenshot's pixels (960x540 on his 1080p screen)."""
    if action == "elements":  # exact targets from Windows UI Automation (native apps)
        out = await windows_agent.call("POST", "/screen/elements", {})
        q = str(args.get("filter") or "").lower()
        if out.get("ok") and q:
            out["elements"] = [e for e in out["elements"] if q in e["name"].lower()]
        return out
    target = str(args.get("target") or "").strip()
    if target and action in ("find", "click"):  # 1) an exact element by name, when the app exposes one
        els = await windows_agent.call("POST", "/screen/elements", {})
        t, every = target.lower(), els.get("elements", [])
        named = ([e for e in every if e["name"].lower() == t]
                 or [e for e in every if t in e["name"].lower()]
                 # "the Minimize button" names "Minimize": the longest name inside his phrase
                 or sorted([e for e in every if len(e["name"]) > 2 and e["name"].lower() in t],
                           key=lambda e: -len(e["name"]))[:1])
        if len(named) == 1:
            hit = named[0]
            if action == "find":
                return {"ok": True, "x": hit["x"], "y": hit["y"], "via": "element"}
            args = {**args, "x": hit["x"], "y": hit["y"]}
            target = ""
    if action == "look" or (target and action in ("find", "click")):  # 2) vision
        shot = await windows_agent.call("POST", "/screen/shot", {"full": action != "look"})
        if not shot.get("ok"):
            return shot
        image = "data:image/png;base64," + shot["png_b64"]
        if action == "look":
            try:
                return {"ok": True, "size": [shot["width"], shot["height"]],
                        "description": await vision.describe(image, str(args.get("question") or ""))}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"couldn't read the screenshot: {exc}"}
        try:
            raw = await vision.describe(image, (
                f"This screenshot is {shot['width']}x{shot['height']} pixels. Where is: {target}? Reply ONLY "
                'with JSON {"x": <int>, "y": <int>} for the centre of it in these pixels, or {"x": null} '
                "if it is not visible."))
            m = re.search(r"\{.*\}", raw, re.S)
            spot = json.loads(m.group(0)) if m else {}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"couldn't locate {target!r}: {exc}"}
        if not isinstance(spot.get("x"), int) or not isinstance(spot.get("y"), int):
            return {"ok": False, "error": f"{target!r} isn't visible on the PC screen"}
        k = 2 // int(shot.get("scale") or 2)  # full-size shot: back to the agent's half-size pixels
        x, y = spot["x"] // k, spot["y"] // k
        if action == "find":
            return {"ok": True, "x": x, "y": y, "via": "vision"}
        args = {**args, "x": x, "y": y}
    out = await windows_agent.call("POST", f"/screen/{action}", args)
    if out.get("ok") and action == "click":
        out = {**out, "clicked": [args.get("x"), args.get("y")]}
    return out


async def run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    await _trace(name, "start")
    result = await _run_tool(name, args)
    await _trace(name, "done", result.get("ok") if isinstance(result, dict) else None)
    # Compact one-line trace of every tool + its outcome, for live diagnosis.
    ok = result.get("ok") if isinstance(result, dict) else "?"
    detail = ""
    if isinstance(result, dict):
        detail = (
            result.get("error")
            or result.get("tapped")
            or (f"{len(result.get('matches', []))} matches" if "matches" in result else "")
            or ""
        )
    log.info("TOOL %s args=%s -> ok=%s %s", name, args, ok, str(detail)[:80])
    return result

# name -> (http method, windows-agent path), ported verbatim from
# companion/server.py tool_pc_status/grace/block/close/running_apps/open_app/focus_mode.
PC_ROUTES: dict[str, tuple[str, str]] = {
    "pc.status": ("GET", "/games/status"),
    "pc.grace": ("POST", "/games/grace"),
    "pc.request_extension": ("POST", "/games/extend"),
    "pc.cheat_day": ("POST", "/games/cheat_day"),
    "pc.block": ("POST", "/games/block"),
    "pc.close": ("POST", "/games/close"),
    "pc.running_apps": ("GET", "/apps/running"),
    "pc.open_app": ("POST", "/apps/open"),
    "pc.focus_mode": ("POST", "/focus/mode"),
    # v1 aliases (companion/server.py:1368-1374) so older prompt text keeps working.
    "pc.game_status": ("GET", "/games/status"),
    "pc.start_grace": ("POST", "/games/grace"),
    "pc.block_game": ("POST", "/games/block"),
    "pc.close_game": ("POST", "/games/close"),
}


async def _run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})

    if name == "pc.claude":
        return await _claude_handoff(args)

    if name == "pc.wake":
        return _wake_pc()

    if name == "pc.claude_sessions":
        relayed = await pc_link.call("helper", "POST", "/claude/sessions", json={}, timeout=20)
        if relayed is None:
            cached = store().get("pc_sessions_digest")
            if not cached:
                return {"ok": False, "error": "I can't reach your PC"}
            return {"ok": True, "sessions": cached["sessions"], "as_of": cached["at"],
                    "note": "the PC is offline: this is the list it last sent, with each session's last reply"}
        return {"ok": relayed.get("status") == 200, **(relayed.get("json") or {})}

    if name == "pc.claude_read":
        # The conversation itself: his words and Claude's replies, newest last.
        relayed = await pc_link.call("helper", "POST", "/claude/read", json=args, timeout=30)
        if relayed is None:
            return {"ok": False, "error": "I can't reach your PC; pc.claude_sessions still has each "
                                          "session's last reply from when it was on"}
        return {"ok": relayed.get("status") == 200, **(relayed.get("json") or {})}

    if name == "pc.history":
        return _game_history()

    if name == "web.search":
        return await _web_search(args)

    if name == "mimir.upgrade":
        # Mimir improving itself: Claude on his PC builds it on a branch, tests it, reports.
        task = str(args.get("task") or "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", str(args.get("name") or task[:30]).lower()).strip("-") or "change"
        branch = f"mimir-self/{datetime.now():%m%d}-{slug}"
        return await _claude_handoff({"project": "Mimir", "task": (
            f"Mimir (the assistant) asks for this change to itself: {task}\n\n"
            f"Rules: create and work on a new git branch named {branch} from the current branch. Make the "
            "smallest change that does it. Run `.venv/Scripts/python -m pytest -q tests/` and fix failures. "
            "Commit on that branch. Do NOT merge, push or deploy. Don't touch the walls (gateway/policy.py "
            "caps, NEEDS_TAP in gateway/tools.py, gateway/app.py _brain_may, brain/claude-settings.json, "
            "windows_agent/) unless the request is explicitly about them. Reply with: the branch name, a "
            "two-line summary, the files changed, test results, and whether any wall file was touched.")})

    if name == "mimir.deploy":
        relayed = await pc_link.call("helper", "POST", "/deploy", json=args, timeout=20)
        if relayed is None:
            return {"ok": False, "error": "I can't reach your PC (the deploy runs from there)"}
        return {"ok": relayed.get("status") == 200, **(relayed.get("json") or {}),
                "note": "deploying; the result (deployed or rolled back) arrives as a message in about a minute"}

    if name == "video.fetch":
        return await video.fetch(args)

    if name in ("night.skip", "night.playlist", "night.status"):
        return getattr(night, name.split(".")[1])(args)

    if name in ("macro.save", "macro.run", "macro.list", "macro.delete"):
        return await _macro(name, args)

    if name.startswith(("task.", "canvas.")):  # the app's Tasks and Canvas tabs
        return await workboard.run(name, args)

    if name.startswith(("gmail.", "sheets.", "tasks.")) or name in ("calendar.add", "calendar.delete"):
        return await google.run(name, args)

    if name.startswith(("tv.", "spotify.")):
        mod, action = name.split(".", 1)
        return await (tv if mod == "tv" else spotify).command({**args, "action": action})

    if name in ("memory.remember", "memory.forget", "memory.day"):
        return getattr(memory_jobs, name.split(".")[1])(args)

    if name in PC_ROUTES:
        method, path = PC_ROUTES[name]
        payload = args if method != "GET" else None
        result = await windows_agent.call(method, path, payload)
        # The PC forgets at midnight; the Pi remembers, so Mimir can say
        # "you had a cheat day yesterday too".
        if name in ("pc.request_extension", "pc.cheat_day") and result.get("ok"):
            store().log_event("game_grant", {"kind": name.split(".")[1], **args})
        return result

    if name in ("phone.describe_screen", "phone.read_screen"):
        confirmed = bool(args.pop("confirmed", False))
        # v1 forces confirmed=False for read_screen (companion/server.py:1179-1183).
        if name == "phone.read_screen":
            confirmed = False
        result = await hub.call_phone_tool(name, dict(args), confirmed)
        if not result.get("ok"):
            return result
        return screen_compact.compact(result, mode=str(args.get("mode") or "compact"))

    if name == "phone.tap_element":
        return await _tap_element(args)

    if name == "phone.tap_match":
        return await _tap_match(args)

    if name == "phone.look":
        shot = await hub.call_phone_tool("phone.screenshot", {}, False)
        if not shot.get("ok") or not shot.get("jpeg_b64"):
            return {"ok": False, "error": shot.get("error") or "the phone sent no screenshot"}
        try:
            seen = await vision.describe("data:image/jpeg;base64," + shot["jpeg_b64"],
                                         str(args.get("question") or ""))
        except Exception as exc:
            return {"ok": False, "error": f"couldn't read the screenshot: {exc}"}
        return {"ok": True, "description": seen}

    if name.startswith("pc.screen."):  # his PC screen, driven through the PC agent
        return await _pc_screen(name.split(".", 2)[2], args)

    if name == "phone.whatsapp_send":
        return await _whatsapp_send(args)

    if name == "phone.navigate":
        return await _navigate(args)

    # Mimir extending itself. A shortcut is a name plus a URL template, so
    # running one is just open_url -- no new capability over what the agent
    # could already do, only persistence of the discovery.
    if name.startswith("shortcut."):
        resolved = shortcuts.resolve(name.split(".", 1)[1], args)
        if not resolved.get("ok"):
            return resolved
        opened = await hub.call_phone_tool(
            "phone.open_url", {"url": resolved["url"]}, True
        )
        return {**opened, "shortcut": resolved["name"], "url": resolved["url"]}

    # Policy lives on the server so Mimir can change a rule on the spot; the
    # phone syncs and enforces it offline. Changing what is blocked no longer
    # needs an app release.
    # Calendar: context for knowing what he should be doing, not just what he
    # is doing. Soft-fails, so an unreadable calendar never breaks a reply.
    if name == "calendar.today":
        return await calendar_api.today(args)
    if name == "calendar.upcoming":
        return await calendar_api.upcoming(args)
    if name == "calendar.next":
        return await calendar_api.next_event()
    if name == "calendar.busy_now":
        return await calendar_api.busy_now()

    if name == "policy.get":
        return {"ok": True, "policy": policy.get()}
    if name == "policy.block":
        return policy.block(args)
    if name == "policy.unblock":
        return policy.unblock(args)
    if name == "policy.set_quota":
        return policy.set_quota(args)
    if name == "policy.set_lockdown":
        return policy.set_lockdown(args)
    if name == "policy.extend_today":
        return policy.extend_today(args)
    if name == "policy.allow_for":
        return policy.allow_for(args)
    if name == "limits.today":
        return policy.limits_today(args)
    if name == "config.set":
        return policy.config_set(args)
    if name == "config.get":
        return policy.config_get(args)
    if name == "policy.grant_exception":
        return policy.grant_exception(args)
    if name == "policy.set_debug_lock":
        return policy.set_debug_lock(args)

    # What the phone last reported. Pushed by the phone at the moments that
    # matter (gateway/app.py phone_event), so this answers instantly and
    # needs no phone connection.
    if name == "usage.today":
        return await _usage_today()

    if name == "tools.define_shortcut":
        return shortcuts.define(args)
    if name == "tools.list_shortcuts":
        return shortcuts.listing()
    if name == "tools.delete_shortcut":
        return shortcuts.delete(args)
    if name == "tools.propose":
        return shortcuts.propose(args)
    if name == "tools.proposals":
        return shortcuts.proposals()

    if name.startswith("phone.shizuku."):  # the brain sometimes prefixes it (2026-11-10)
        name = name[len("phone."):]
    if name.startswith(("phone.", "shizuku.")):  # shizuku.status / request_permission are app tools too
        confirmed = bool(args.pop("confirmed", False))
        if name == "shizuku.shell":
            return await _phone_shell(args)
        result = await hub.call_phone_tool(name, dict(args), confirmed)
        if name == "phone.status" and not result.get("ok") and hub.connection_count:
            # The link is up but the app's main part is asleep (swiped from recents):
            # the app deliberately lets a status read time out rather than pop itself
            # onto his screen (socket_task.dart _forwardToMain). Found by Mimir 2026-11-09.
            return {"ok": True, "connected": True, "app_awake": False,
                    "note": "the phone is connected; the app's tool side is asleep. Any real phone "
                            "action (open, tap, send) wakes it, so just try that"}
        return result

    if name == "operator.ask_user":
        return await hub.ask_user(args)

    if name == "operator.run_steps":
        return await _run_steps(args)

    # Todos and reminders existed as HTTP endpoints the app uses, but were
    # never in this dispatch -- so the AGENT could not create one. "Remind me
    # to call the plumber" had no tool behind it, which is a strange hole in an
    # assistant. Same store keys as the HTTP routes, so anything Mimir adds
    # shows up in the app's own lists.
    if name == "todo.add":
        text = str(args.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "missing text"}
        due = str(args.get("due") or "").strip()
        reminder = scheduler.add(text, due) if due else None
        if reminder and not reminder["ok"]:
            return reminder
        item: dict[str, Any] = {
            "id": uuid.uuid4().hex[:8],
            "text": text,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "done": False,
        }
        items = store().get("todos", [])
        items.append(item)
        store().put("todos", items)
        return {"ok": True, "todo": item, **({"reminder": reminder} if reminder else {})}

    # at = local "YYYY-MM-DDTHH:MM". The result is proof (fire time, time left);
    # Mimir must quote it. reminder.add is the old name, now with a real time.
    if name in ("remind", "reminder.add"):
        return scheduler.add(args.get("text"), args.get("at"), args.get("action"))

    if name == "reminder.cancel":
        return scheduler.cancel(str(args.get("id") or ""))

    if name == "todo.list":
        todos = store().get("todos", [])
        include_done = bool(args.get("include_done"))
        return {
            "ok": True,
            "todos": [t for t in todos if include_done or not t.get("done")],
        }

    if name == "reminder.list":
        return scheduler.listing()

    if name == "todo.done":
        todo_id = str(args.get("id") or "").strip()
        todos = store().get("todos", [])
        for todo in todos:
            if todo.get("id") == todo_id or todo.get("text", "").lower() == todo_id.lower():
                todo["done"] = True
                store().put("todos", todos)
                return {"ok": True, "todo": todo}
        return {"ok": False, "error": f"no todo matching {todo_id!r}"}

    if name == "lessons.add":
        text = str(args.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "missing text"}
        return {"ok": True, "lesson": store().add_lesson(text)}

    if name == "lessons.list":
        return {"ok": True, "lessons": store().lessons()}

    return {"ok": False, "error": f"unknown tool {name}"}


async def _web_search(args: dict[str, Any]) -> dict[str, Any]:
    """Live web search through OpenRouter's web plugin (Exa), on the same
    OpenRouter key as the brain. ~$0.007 and ~12s a search, measured
    2026-10-24, so it's for things that need current facts, not every turn."""
    import os

    import httpx

    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "need a query"}
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        return {"ok": False, "error": "no OpenRouter key on the gateway"}
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": "deepseek/deepseek-v4-flash",
                      "plugins": [{"id": "web", "max_results": 5}],
                      "messages": [{"role": "user", "content":
                                    "Search the web and answer briefly with specifics (names, "
                                    f"areas, prices, dates): {query}"}]})
        message = r.json()["choices"][0]["message"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return {"ok": False, "error": f"web search failed: {exc.__class__.__name__}"}
    sources = [a["url_citation"]["url"] for a in message.get("annotations") or []
               if a.get("type") == "url_citation"]
    return {"ok": True, "answer": message.get("content", ""), "sources": sources[:5]}


def _game_history(days: int = 14) -> dict[str, Any]:
    """Cheat days and extensions over the last two weeks, newest first."""
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    grants = [
        {"at": row["at"], **row["payload"]}
        for row in store().recent_events("game_grant", 200)
        if datetime.fromisoformat(row["at"]).timestamp() >= cutoff
    ]
    return {
        "ok": True,
        "days": days,
        "cheat_days": [g for g in grants if g.get("kind") == "cheat_day"],
        "extensions": [g for g in grants if g.get("kind") == "request_extension"],
    }


def _wake_pc() -> dict[str, Any]:
    """Wake-on-LAN from the Pi, which shares his home network with the PC. It
    only lands if the PC is asleep (or off with WoL on in the BIOS) and the
    wired card is plugged in; the PC comes back to pc_link within ~a minute."""
    import socket
    from .config import settings

    macs = [m.strip() for m in settings.pc_macs.split(",") if m.strip()]
    if not macs:
        return {"ok": False, "error": "no MIMIR_PC_MACS configured"}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            packet = b"\xff" * 6 + bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", mac)) * 16
            s.sendto(packet, ("255.255.255.255", 9))
    return {"ok": True, "sent_to": len(macs),
            "note": "if the PC is asleep it should answer pc.status within a minute or two"}


_UNREACHABLE = "can't reach his PC: it's off, asleep, or the helper isn't running"
_HANDOFF_RETRY_SECONDS, _HANDOFF_TRIES = 60, 30


async def _try_handoff(args: dict[str, Any]) -> dict[str, Any]:
    import httpx
    from .config import settings

    relayed = await pc_link.call("helper", "POST", "/claude", json=args, timeout=20)
    if relayed is not None:
        return {"ok": relayed.get("status") == 200, **(relayed.get("json") or {})}
    if not settings.voice_url:
        return {"ok": False, "error": "no PC helper configured"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=3.0)) as client:
            r = await client.post(f"{settings.voice_url}/claude", json=args,
                                  headers={"X-Mimir-Token": settings.shared_token})
        body = r.json()
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "error": _UNREACHABLE}
    return {"ok": r.status_code == 200, **body}


def _retryable(out: dict[str, Any]) -> bool:
    err = str(out.get("error") or "")
    return not out.get("ok") and (err == _UNREACHABLE or err.startswith("already working"))  # voice_server 409s


async def _handoff_later(args: dict[str, Any]) -> None:
    """The PC was asleep or that session busy (both bounced jobs on 2026-11-01/04/08):
    keep trying for half an hour, then tell him how it went."""
    from . import discord_bot  # late: discord_bot imports tools

    where = args.get("project") or "desktop"
    for _ in range(_HANDOFF_TRIES):
        await asyncio.sleep(_HANDOFF_RETRY_SECONDS)
        out = await _try_handoff(args)
        if out.get("ok"):
            await discord_bot.send_auto(f"Passed the waiting job to Claude ({where}); its report will come here.")
            return
        if not _retryable(out):
            break
    await discord_bot.send_auto(f"Couldn't hand the job to Claude ({where}): {out.get('error')}")


async def _claude_handoff(args: dict[str, Any]) -> dict[str, Any]:
    """Hand a task to the real Claude Code on his PC (voice/voice_server.py).
    It runs in the background; the PC reports to /claude/done when finished."""
    out = await _try_handoff(args)
    if not _retryable(out):
        return out
    if out.get("error") == _UNREACHABLE:
        _wake_pc()
    asyncio.create_task(_handoff_later(args))
    return {"ok": True, "started": False, "queued": True,
            "note": f"{out['error']}. I woke the PC if it was asleep and will pass the job on as soon "
                    "as it answers (trying for 30 min); he gets a message either way"}


async def _watcher_running() -> bool | None:
    """Ask the phone right now. None = can't tell (phone not connected)."""
    if hub.connection_count == 0:
        return None
    status = await hub.call_phone_tool("phone.status", {}, False)
    return bool(status.get("operator_accessibility")) if status.get("ok") else None


async def _usage_today() -> dict[str, Any]:
    """Everything needed to answer "how much time do I have left", worked out
    here so the model never does the arithmetic -- or reaches for a number
    from earlier in the chat instead (it did, 2026-10-24)."""
    p = policy.today()
    usage = store().get("phone_usage") or {}
    reported_at = str(usage.get("reported_at") or "")
    # The phone resets its counters at local midnight, so compare local dates.
    fresh = bool(reported_at) and (
        datetime.fromisoformat(reported_at).astimezone().date() == datetime.now().date())
    used = int(usage.get("total_seconds") or 0) if fresh else 0
    limit = int(p["daily_quota_seconds"])
    until = policy.exception_until()
    now = datetime.now(timezone.utc).timestamp()
    return {
        "ok": True,
        "used_minutes": used // 60,
        "limit_minutes": limit // 60,
        "minutes_left": max(0, limit - used) // 60,
        "checkin_at_minutes": int(p["checkin_seconds"]) // 60,
        "exception_minutes_left": max(0, int(until - now)) // 60 if until else 0,
        "per_app_minutes": {k.removeprefix("web:"): int(v) // 60
                            for k, v in (usage.get("apps") or {}).items()},
        "as_of": (datetime.fromisoformat(reported_at).astimezone().strftime("%H:%M")
                  + f" ({int((now - datetime.fromisoformat(reported_at).timestamp()) // 60)} min ago)")
                 if reported_at else "no report yet today",
        "watcher_running": await _watcher_running(),
        "note": "Times are his local time. The phone reports only at check-ins and "
                "blocks, so use since as_of isn't counted here. watcher_running is "
                "checked live: trust it over any older event; null means the phone "
                "isn't connected right now, not that the watcher is off.",
    }


#: WhatsApp's own scheme, preferred over the https://wa.me/ universal link.
#: wa.me is an https URL, so it can land in the browser first (or raise a
#: disambiguation dialog) when app-link verification has not happened;
#: whatsapp:// resolves straight to the app with no browser in the path.
WHATSAPP_DEEP_LINK = "whatsapp://send?phone={phone}&text={text}"

#: Resource id of the send button in WhatsApp's compose bar. Rung 2 of the
#: ladder: does not get translated and does not move when a layout reflows.
#:
#: Verified on-device 2026-09-04 (phone, uiautomator dump) with one caveat that
#: matters: this id EXISTS ONLY WHILE THE COMPOSE BOX HAS TEXT. With an empty
#: box WhatsApp shows `voice_note_btn` instead, and `send` is absent from the
#: tree entirely; type a character and `send` appears while the mic collapses
#: to `voice_note_stub`.
#:
#: So the deep link is not merely the cheaper way in — it is what makes this tap
#: possible at all. Opening WhatsApp and hunting for the send button before
#: there is text would find nothing. Because the link pre-fills the message,
#: `send` is guaranteed present by the time we look. Keep that ordering.
WHATSAPP_SEND_ID = "com.whatsapp:id/send"


def _normalise_msisdn(raw: str) -> str:
    """Strip a phone number down to what a deep link accepts: digits, with a
    leading '+' kept if present. Contacts routinely carry spaces, dashes and
    parentheses that WhatsApp's URI parser rejects outright."""
    stripped = raw.strip()
    lead = "+" if stripped.startswith("+") else ""
    return lead + "".join(ch for ch in stripped if ch.isdigit())


async def _whatsapp_send(args: dict[str, Any]) -> dict[str, Any]:
    """Send a WhatsApp message by ADDRESS rather than by driving the UI.

    Resolve the contact to a phone number, hand WhatsApp a deep link that opens
    that exact chat with the text pre-filled, check WhatsApp is in front, tap
    send by resource id, then read the screen to confirm the compose box
    emptied. ok:true means it left the box; otherwise "typed but NOT sent".
    No OCR, no coordinates.

    This also removes a whole class of danger rather than guarding against it.
    The previous implementation searched by name, tapped a row by pixel, then
    re-read the screen to check it had not opened the wrong chat. Addressing a
    number means the wrong chat is not reachable in the first place, so there is
    no header to verify — the safety property is structural instead of checked.

    Accepts `phone` directly (skips the lookup) or `contact` as a name.
    """
    contact = str(args.get("contact") or args.get("name") or "").strip()
    raw_phone = str(args.get("phone") or args.get("number") or "").strip()
    text = str(args.get("text") or args.get("message") or "").strip()
    if not text:
        return {"ok": False, "error": "need 'text'"}
    if not contact and not raw_phone:
        return {"ok": False, "error": "need 'contact' (a name) or 'phone' (a number)"}
    trace: list[dict[str, Any]] = []

    async def phone_tool(tool: str, a: dict[str, Any], confirmed: bool = True) -> dict[str, Any]:
        r = await hub.call_phone_tool(tool, a, confirmed)
        trace.append({"step": tool, "ok": r.get("ok"), **({"error": r.get("error")} if not r.get("ok") else {})})
        return r

    # 1. Resolve a name to a number. contact_lookup refuses to guess between
    #    equally-good matches, so an ambiguous name surfaces as a question for
    #    Triamb rather than a message to the wrong person.
    resolved_name = contact or None
    if raw_phone:
        msisdn = _normalise_msisdn(raw_phone)
    else:
        lookup = await phone_tool("phone.contact_lookup", {"name": contact}, False)
        if not lookup.get("ok"):
            return {
                "ok": False,
                "error": lookup.get("error") or f"could not resolve contact '{contact}'",
                **({"ambiguous": True} if lookup.get("ambiguous") else {}),
                **({"matches": lookup["matches"]} if lookup.get("matches") else {}),
                **({"needs_permission": lookup["needs_permission"]} if lookup.get("needs_permission") else {}),
                "trace": trace,
            }
        msisdn = _normalise_msisdn(str(lookup.get("number") or ""))
        resolved_name = lookup.get("name") or contact
    if not msisdn:
        return {"ok": False, "error": f"no usable phone number for '{contact or raw_phone}'", "trace": trace}

    # 2. Open that exact chat with the message already in the compose box.
    #    Send bare international digits, not a leading '+': WhatsApp documents
    #    the bare form, and a literal '+' in a query string decodes to a SPACE
    #    under form-urlencoded rules, so "+9198..." can arrive as " 9198...".
    url = WHATSAPP_DEEP_LINK.format(phone=quote(msisdn.lstrip("+")), text=quote(text))
    opened = await phone_tool("phone.open_url", {"url": url, "package": "com.whatsapp"})
    if not opened.get("ok"):
        return {
            "ok": False,
            "error": opened.get("error") or "WhatsApp did not open the chat deep link",
            "url": url,
            "trace": trace,
        }
    await asyncio.sleep(2.0)

    # 3. Never tap "send" in the wrong app: the link may have been swallowed
    #    (lock screen, a Samsung dialog) and a tap there hits something else.
    front = await phone_tool("phone.foreground_app", {}, False)
    package = str(front.get("package") or front.get("app") or front.get("foreground") or "")
    if package != "com.whatsapp":
        return {
            "ok": False,
            "error": f"WhatsApp is not in front ({package or 'unknown app'} is), so nothing was sent",
            "sent_to": resolved_name,
            "trace": trace,
        }

    # 4. Deep links pre-fill but never auto-send, by WhatsApp's design — so one
    #    tap is unavoidable. Take it by resource id; fall back to the send
    #    button's content-description only if the id has been renamed upstream.
    sent = await phone_tool("phone.tap_id", {"id": WHATSAPP_SEND_ID})
    if not sent.get("ok"):
        sent = await phone_tool("phone.tap_text", {"text": "Send"})
    await asyncio.sleep(0.6)

    if not sent.get("ok"):
        return {
            "ok": False,
            "error": (
                "the chat opened with the message ready, but the send tap failed — "
                "typed but NOT sent: it is still sitting in the compose box"
            ),
            "sent_to": resolved_name,
            "phone": msisdn,
            "trace": trace,
        }

    # 5. A tap that landed proves nothing. WhatsApp swaps the send button for
    #    the voice-note button once the compose box is empty, so the send id
    #    still being on screen means the text is still sitting there.
    screen = await phone_tool("phone.read_screen", {}, False)
    if not screen.get("ok") or WHATSAPP_SEND_ID in str(screen):
        return {
            "ok": False,
            "error": ("typed but NOT sent: " + (
                "the message is still in the compose box" if screen.get("ok")
                else "could not read the screen afterwards to confirm")),
            "sent_to": resolved_name,
            "phone": msisdn,
            "trace": trace,
        }
    return {
        "ok": True,
        "sent_to": resolved_name,
        "phone": msisdn,
        "message": text,
        "trace": trace,
    }


#: Google Maps' navigation scheme starts turn-by-turn immediately, unlike a
#: geo: search link which only drops you on a results screen still needing taps.
NAVIGATION_DEEP_LINK = "google.navigation:q={destination}{mode}"

#: google.navigation's travel-mode codes, keyed by words a person would say.
_TRAVEL_MODES = {
    "drive": "d", "driving": "d", "car": "d",
    "walk": "w", "walking": "w", "foot": "w",
    "bike": "b", "bicycle": "b", "cycling": "b",
    "transit": "l", "public": "l", "bus": "l", "train": "l",
}


async def _navigate(args: dict[str, Any]) -> dict[str, Any]:
    """Start turn-by-turn navigation in one addressed call.

    A named tool rather than "let the agent write the URI itself", for the same
    reason whatsapp_send is one: the encoding is easy to get wrong (a
    destination with spaces silently truncates), and a named tool is something
    the agent can find in its tool list.
    """
    destination = str(args.get("destination") or args.get("to") or args.get("query") or "").strip()
    if not destination:
        return {"ok": False, "error": "need a 'destination'"}
    raw_mode = str(args.get("mode") or "").strip().lower()
    if raw_mode and raw_mode not in _TRAVEL_MODES:
        return {
            "ok": False,
            "error": f"unknown travel mode {raw_mode!r} — use one of: {', '.join(sorted(set(_TRAVEL_MODES)))}",
        }
    mode = f"&mode={_TRAVEL_MODES[raw_mode]}" if raw_mode else ""
    url = NAVIGATION_DEEP_LINK.format(destination=quote(destination), mode=mode)
    result = await hub.call_phone_tool(
        "phone.open_url", {"url": url, "package": "com.google.android.apps.maps"}, True
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "error": result.get("error") or "Google Maps did not accept the navigation link",
            "destination": destination,
            "url": url,
        }
    return {"ok": True, "destination": destination, "mode": raw_mode or "default", "url": url}


async def _tap_element(args: dict[str, Any]) -> dict[str, Any]:
    element_id = str(args.get("id") or args.get("element_id") or "").strip()
    if not element_id:
        return {"ok": False, "error": "missing element id"}
    element = screen_compact.resolve_element(element_id)
    if element is None:
        return {"ok": False, "error": f"unknown element id {element_id}; call phone.describe_screen first"}
    bounds = element.get("bounds") if isinstance(element.get("bounds"), dict) else {}
    x = bounds.get("center_x")
    y = bounds.get("center_y")
    if x is None or y is None:
        return {"ok": False, "error": f"element {element_id} has no tappable center"}
    result = await hub.call_phone_tool("phone.tap_coordinates", {"x": x, "y": y}, True)
    return {
        "ok": bool(result.get("ok")),
        "element_id": element_id,
        "label": screen_compact.element_label(element),
        "tap": result,
    }


def _center(e: dict[str, Any]) -> tuple[Any, Any]:
    b = e.get("bounds") or {}
    return b.get("center_y"), b.get("center_x")


async def _tap_match(args: dict[str, Any]) -> dict[str, Any]:
    """Tap the element whose label is `text`: read the screen, find it by name, tap
    it. Element ids change every screen, so saved routines tap by name with this.
    exact (default) matches case too: "Triamb" is his soundbar, "TRIAMB" isn't."""
    want = str(args.get("text") or "").strip()
    if not want:
        return {"ok": False, "error": "give text: the label to tap"}
    exact = args.get("exact", True) is not False
    for attempt in range(3):  # the screen may still be loading
        screen = await run_tool("phone.describe_screen", {"mode": "compact"})
        if not screen.get("ok"):
            return screen
        for e in screen.get("elements", []):
            label = str(e.get("label") or "").replace("‎", "").strip()
            name = label.split(",")[0].strip()  # "Triamb, Device settings" -> "Triamb"
            if (name == want or label == want) if exact else want.lower() in label.lower():
                target = e
                if args.get("in_row"):
                    # Samsung list rows (Bluetooth devices): the row itself is nameless and the
                    # name sits on the gear icon to its right. Tap the row on the same line.
                    y, x = _center(e)
                    row = [o for o in screen.get("elements", []) if o is not e and y is not None
                           and _center(o)[0] is not None and abs(_center(o)[0] - y) < 60 and _center(o)[1] < x]
                    if row:
                        target = min(row, key=lambda o: _center(o)[1])
                # A real touch (Shizuku `input tap`) first: Samsung's Bluetooth list ignores the
                # accessibility click on a device row, a real touch connects (2026-11-10).
                y, x = _center(target)
                if x is not None:
                    sh = await hub.call_phone_tool("shizuku.shell", {"command": f"input tap {int(x)} {int(y)}"}, False)
                    if sh.get("ok"):
                        return {"ok": True, "element_id": target["id"], "matched": label,
                                "tap": {"backend": "shizuku", "x": int(x), "y": int(y)}}
                tapped = await _tap_element({"id": target["id"]})
                return {**tapped, "matched": label}
        await asyncio.sleep(1.5)
    return {"ok": False, "error": f"nothing labelled {want!r} on screen",
            "labels": [e.get("label") for e in screen.get("elements", [])][:18]}


async def _run_steps(args: dict[str, Any]) -> dict[str, Any]:
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "error": "steps must be a non-empty list"}
    if len(steps) > MAX_RUN_STEPS:
        return {"ok": False, "error": f"operator.run_steps accepts at most {MAX_RUN_STEPS} steps"}

    results: list[dict[str, Any]] = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            return {"ok": False, "error": f"step {index} must be an object", "results": results}
        tool_name = str(step.get("tool") or "")
        tool_args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if tool_name.startswith("operator."):
            result: dict[str, Any] = {"ok": False, "error": "nested operator tools not allowed in run_steps"}
        else:
            result = await run_tool(tool_name, dict(tool_args))
        results.append({"step": index, "tool": tool_name, "result": result})
        if not result.get("ok"):
            return {"ok": False, "failed_step": index, "results": results}

    if args.get("observe_after"):
        observed = await run_tool("phone.describe_screen", {"mode": "compact"})
        results.append({"step": len(results) + 1, "tool": "phone.describe_screen", "result": observed})

    return {"ok": True, "results": results}
