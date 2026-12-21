"""Reminders that actually fire.

`reminder.add` used to store free text ("8 pm today") that nothing ever read,
and Mimir told him a scheduler would DM him. This is that scheduler: a Python
loop, not the model, so delivery doesn't depend on a chat being open.

A reminder is {id, text, fire_at (ISO, local zone), status, delivered_at}.
Status: pending -> delivered (on time) or late (sent after a reboot or outage),
or cancelled. Old free-text ones are "unscheduled": kept, never fired.
It is marked delivered only after Discord accepted the message; until then the
next tick retries, which is also the catch-up after a restart.
"""

import asyncio
import logging
import uuid
from datetime import datetime

from .state import store

log = logging.getLogger("mimir.gateway.scheduler")

KEY = "reminders"
TICK_SECONDS = 30
#: Sent later than this after its time, it is announced as late.
LATE_SECONDS = 120


def _now() -> datetime:
    return datetime.now().astimezone()


def _human_delta(seconds: float) -> str:
    m = max(0, int(seconds) // 60)
    d, h, m = m // 1440, m % 1440 // 60, m % 60
    return " ".join(f"{n}{u}" for n, u in ((d, "d"), (h, "h"), (m, "m")) if n) or "under a minute"


def _fmt(when: datetime) -> str:
    return when.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


def add(text: str, at: str, action: dict | None = None) -> dict:
    """Schedule `text` for local time `at` ("YYYY-MM-DDTHH:MM"). The reply is
    the proof Mimir must quote: the exact fire time and the time left.

    With `action` {tool, args}, the gateway RUNS that tool at the time (e.g. a
    night lock via limits.today) and tells him the result. A plain reminder
    only sends text: on 2026-10-28 Mimir "scheduled" a limit change as a
    reminder, and nothing ever ran it."""
    now = _now()
    text = (text or "").strip()
    if action is not None and not (isinstance(action, dict) and action.get("tool")):
        return {"ok": False, "error": "action must be {tool, args}"}
    if action and str(action["tool"]).split(".")[0] not in ("policy", "limits", "config", "phone", "pc", "tv"):
        return {"ok": False, "error": f"can't schedule {action['tool']}"}
    text = text or (f"run {action['tool']}" if action else "")
    if not text:
        return {"ok": False, "error": "missing text"}
    try:
        when = datetime.fromisoformat(str(at).strip())
    except ValueError:
        return {"ok": False, "error": f"can't read time {at!r}; use local YYYY-MM-DDTHH:MM. "
                                      f"It is now {now:%Y-%m-%dT%H:%M}"}
    when = when.astimezone() if when.tzinfo is None else when
    if when <= now:
        return {"ok": False, "error": f"{at} is in the past. It is now {now:%Y-%m-%dT%H:%M}"}
    item = {"id": uuid.uuid4().hex[:8], "text": text, "fire_at": when.isoformat(),
            "created_at": now.isoformat(), "status": "pending", "delivered_at": None}
    if action:
        item["action"] = {"tool": action["tool"], "args": dict(action.get("args") or {})}
    store().put(KEY, [*store().get(KEY, []), item])
    return {"ok": True, "id": item["id"], "fires_at": _fmt(when),
            "in": _human_delta((when - now).total_seconds())}


def listing() -> dict:
    items = store().get(KEY, [])
    items.sort(key=lambda r: (r.get("status") != "pending", r.get("fire_at") or ""))
    return {"ok": True, "reminders": items}


def cancel(rid: str) -> dict:
    items = store().get(KEY, [])
    for r in items:
        if r.get("id") == rid and r.get("status") == "pending":
            r["status"] = "cancelled"
            store().put(KEY, items)
            return {"ok": True, "cancelled": r["text"]}
    return {"ok": False, "error": f"no pending reminder {rid!r}"}


async def tick() -> int:
    """Send everything due. Returns how many went out."""
    from . import discord_bot
    items = store().get(KEY, [])
    done: dict[str, tuple[str, str]] = {}  # id -> (status, delivered_at)
    changed = any("status" not in r for r in items)
    for r in items:
        if r.get("status", "unscheduled") != "pending":
            continue
        late = (_now() - datetime.fromisoformat(r["fire_at"])).total_seconds()
        if late < 0:
            continue
        stale = late > LATE_SECONDS
        if r.get("action"):
            # Scheduled action: run it once, then report. Marked done even if
            # the tool failed (the failure is reported), so it never re-runs.
            from . import policy, tools
            act = r["action"]
            try:
                out = await tools.run_tool(act["tool"], dict(act.get("args") or {}))
            except Exception as exc:  # noqa: BLE001
                out = {"ok": False, "error": str(exc)}
            log.info("scheduled action %s %s -> %s", r["id"], act["tool"], out)
            done[r["id"]] = ("late" if stale else "delivered"), _now().isoformat()
            if not policy.is_quiet():
                verdict = "done" if out.get("ok") else f"failed: {out.get('error')}"
                try:
                    await discord_bot.send_owner(f"Scheduled: {r['text']}: {verdict}")
                except Exception:
                    log.exception("scheduled action report not sent")
            continue
        try:
            ok = await discord_bot.send_owner(
                f"Reminder: {r['text']}" + (f" (late, it was due {_fmt(datetime.fromisoformat(r['fire_at']))})" if stale else ""))
        except Exception:
            log.exception("reminder %s not delivered; will retry", r["id"])
            continue
        if not ok:
            continue
        done[r["id"]] = ("late" if stale else "delivered"), _now().isoformat()
    if done or changed:
        # Re-read: a reminder added while a send was awaited must not be lost.
        fresh = store().get(KEY, [])
        for r in fresh:
            r.setdefault("status", "unscheduled")  # written before the scheduler existed
            if r.get("id") in done:
                r["status"], r["delivered_at"] = done[r["id"]]
        store().put(KEY, fresh)
    return len(done)


async def loop() -> None:
    """Ticks at once on startup (that is the reboot catch-up), then every 30s."""
    while True:
        try:
            await tick()
            await asyncio.sleep(TICK_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("reminder tick failed; continuing")
            await asyncio.sleep(TICK_SECONDS)
