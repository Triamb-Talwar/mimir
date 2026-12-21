"""The heartbeat: Mimir glances at the day every so often and speaks only if
something is actually due.

No LLM at all: signals are gathered by cheap checks and worded by a template.
Asking a model "anything worth saying?" mostly heard "no" and cost a 170k-token
turn each time (2026-11-09). If he replies, the brain sees what was sent.

Each signal is raised at most once per RAISED_FOR so a todo that stays overdue
is not repeated every cycle -- a nagging assistant gets muted.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from . import calendar_api, discord_bot, policy
from .state import store

log = logging.getLogger("mimir.gateway.heartbeat")

RAISED_FOR = 3 * 3600
SOON = timedelta(minutes=60)
_KEY = "heartbeat_raised"


def _parse(value: Any) -> datetime | None:
    """ISO string -> aware datetime. Naive means his local time."""
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.astimezone()


async def gather(now: datetime | None = None) -> list[tuple[str, str]]:
    """[(dedupe key, human text)] for everything worth a glance right now."""
    now = now or datetime.now().astimezone()
    out: list[tuple[str, str]] = []

    for t in store().get("todos", []) or []:
        d = _parse(t.get("due")) if t.get("due") else None
        # Overdue and due-within-the-hour are one check: due <= now + 60 min.
        if d and not t.get("done") and d <= now + SOON:
            out.append((f"todo:{t.get('id')}",
                        f"todo {'OVERDUE' if d < now else 'due within the hour'}: {t.get('text')}"))

    try:
        cal = await calendar_api.upcoming({"hours": 1})
    except Exception:
        log.exception("calendar check failed")
        cal = {}
    for e in cal.get("events", []) if cal.get("ok") else []:
        if not e.get("all_day"):
            out.append((f"event:{e['summary']}:{e['start']}",
                        f"calendar: {e['summary']} at {e['start']}"))

    from . import tools  # late: tools is large and may import us
    try:
        u = await tools.run_tool("usage.today", {})
        if u.get("ok") and 1 <= int(u["minutes_left"]) <= 15:
            out.append(("limit", f"phone limit nearly used: {u['minutes_left']} min left today"))
    except Exception:
        log.exception("usage check failed")

    if now.hour >= 23:
        try:
            games = (await tools.run_tool("pc.status", {})).get("running_games") or []
        except Exception:
            games = []  # PC asleep or unreachable: no signal, not an error
        if games:
            out.append((f"pcgame:{now.date()}", f"PC game still running late: {', '.join(map(str, games))}"))
    return out


def fresh_only(signals: list[tuple[str, str]], now: float | None = None) -> list[tuple[str, str]]:
    """Drop signals raised in the last RAISED_FOR; record the rest as raised."""
    now = time.time() if now is None else now
    raised = {k: v for k, v in (store().get(_KEY, {}) or {}).items() if now - v < RAISED_FOR}
    fresh = [s for s in signals if s[0] not in raised]
    for key, _ in fresh:
        raised[key] = now
    store().put(_KEY, raised)
    return fresh


async def tick() -> bool:
    """One cycle. Returns whether the brain was asked to speak."""
    p = policy.get()
    if policy.in_window(int(p.get("quiet_start_hour", 1)), int(p.get("quiet_end_hour", 9)),
                        datetime.now().hour):
        return False
    fresh = fresh_only(await gather())
    if not fresh:
        return False
    lines = "\n".join(f"- {text}" for _, text in fresh)
    await discord_bot.send_auto("Heads up, brother:\n" + lines)
    return True


async def brief(now: datetime | None = None) -> bool:
    """The once-a-day morning brief. The date is stored BEFORE speaking so a
    crash or restart mid-send can never produce a second brief."""
    now = now or datetime.now().astimezone()
    p = policy.get()
    hour = int(p.get("brief_hour", 9))
    if hour < 0 or now.hour < hour or policy.in_window(
            int(p.get("quiet_start_hour", 1)), int(p.get("quiet_end_hour", 9)), now.hour):
        return False
    today = str(now.date())
    if store().get("brief_sent") == today:
        return False
    store().put("brief_sent", today)

    from . import tools
    parts = []
    try:
        cal = await calendar_api.today()
        events = cal.get("events", []) if cal.get("ok") else []
    except Exception:
        events = []
    parts.append("Calendar today: " + ("; ".join(
        f"{e['summary']} ({'all day' if e.get('all_day') else e['start']})" for e in events)
        or ("nothing" if calendar_api.is_connected() else "not connected")))
    todos = [t for t in store().get("todos", []) or [] if not t.get("done")]
    parts.append("Open todos: " + ("; ".join(
        f"{t.get('text')}" + (f" (due {t['due']})" if t.get("due") else "") for t in todos) or "none"))
    pending = [r for r in store().get("reminders", []) or []
               if r.get("status", "pending") == "pending"
               and (_parse(r.get("fire_at") or r.get("when")) or now).date() == now.date()]
    parts.append("Reminders today: " + ("; ".join(str(r.get("text")) for r in pending) or "none"))
    from . import google
    if calendar_api.is_connected():  # one Google sign-in covers calendar, tasks and mail
        try:
            t = await google.run("tasks.list", {})
            if t.get("ok"):
                titles = [str(x["title"]).strip() for x in t["tasks"] if str(x.get("title") or "").strip()]
                if titles:
                    parts.append("Tasks: " + "; ".join(titles[:5]))
            mail = await google.run("gmail.search", {"query": "is:unread in:inbox category:primary newer_than:2d",
                                                     "max": 5})
            if mail.get("ok") and mail["messages"]:
                parts.append(f"Unread mail ({len(mail['messages'])}): " + "; ".join(
                    f"{str(m.get('from') or '').split('<')[0].strip()}: {m.get('subject')}" for m in mail["messages"]))
        except Exception:
            log.exception("brief: google check failed")
    due = google.follow_ups_due()
    if due:
        parts.append(f"Lead follow-ups due ({len(due)}): " + ", ".join(str(d.get("to")) for d in due[:5])
                     + ". Say the word and I'll draft them.")
    try:
        u = await tools.run_tool("usage.today", {})
        if u.get("ok"):
            parts.append(f"Phone limit today: {u['minutes_left']} of {u['limit_minutes']} min left")
    except Exception:
        log.exception("usage check failed")
    await discord_bot.send_auto("Morning, brother.\n- " + "\n- ".join(parts))
    return True


async def loop() -> None:
    while True:
        minutes = 0
        try:
            await brief()
            minutes = int(policy.get().get("heartbeat_minutes", 30))
            if minutes > 0:
                await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("heartbeat cycle failed")
        # 0 = off: poll once a minute so turning it on (or the brief hour) needs no restart.
        await asyncio.sleep(min(minutes * 60, 1800) if minutes > 0 else 60)
