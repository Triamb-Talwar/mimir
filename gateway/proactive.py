"""Mimir speaking first.

Everything else here answers questions. This is the part that starts the
conversation -- "Dipesh replied", "you have been on reels for forty minutes" --
and it is the difference between a tool you open and something that is present.

**Silence is the default, and it is a feature.** An assistant that chatters gets
muted within a week, and a muted assistant is worse than none: you stop reading
it, so the one message that mattered goes unread too. Every rule below exists to
protect the value of Mimir actually saying something.

Four guards, in order of how often they save you:

  quiet hours   nothing at all while asleep
  minimum gap   at most one nudge per window, however much piles up
  worth saying  nothing is not summarised into "nothing happened"
  connected     no point composing for a phone that is not listening

Composition is rules-based. A digest of "who contacted you" is a list, and a
list does not need a language model to write it -- the same reasoning that keeps
the notification classifier cheap. A model earns its place when there is
judgement to apply, not when there is grammar to produce.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from .phone_hub import hub
from .state import store

log = logging.getLogger("mimir.gateway.proactive")

#: How often to consider speaking. Not how often it speaks -- the gap below
#: governs that. Cheap: a database read and usually an immediate return.
CHECK_INTERVAL_SECONDS = 300

#: Minimum time between nudges. The single most important number here. Anything
#: shorter and Mimir becomes something you swipe away without reading.
MIN_GAP_SECONDS = 45 * 60

#: Local hours during which Mimir says nothing at all. Triamb keeps late hours,
#: so this is deliberately narrow -- the goal is not waking someone up, not
#: enforcing a bedtime.
QUIET_START_HOUR = 1
QUIET_END_HOUR = 9

_LAST_NUDGE_KEY = "proactive_last_nudge_at"
_LAST_SEEN_KEY = "proactive_last_seen_event_at"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def in_quiet_hours(local_hour: int) -> bool:
    """True inside the quiet window, handling the wrap past midnight."""
    if QUIET_START_HOUR == QUIET_END_HOUR:
        return False
    if QUIET_START_HOUR < QUIET_END_HOUR:
        return QUIET_START_HOUR <= local_hour < QUIET_END_HOUR
    return local_hour >= QUIET_START_HOUR or local_hour < QUIET_END_HOUR


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def pending_contacts(since: datetime | None, limit: int = 50) -> list[dict[str, Any]]:
    """Notifications since `since` that were judged worth knowing about.

    Only `show_inside_mimir` counts. Anything that already earned a
    `temporary_unlock` interrupted at the time and does not need repeating, and
    anything ignored was ignored for a reason.
    """
    out: list[dict[str, Any]] = []
    for row in store().recent_events("notification", limit):
        at = _parse(row.get("at"))
        if since and at and at <= since:
            continue
        payload = row.get("payload") or {}
        if payload.get("classification") != "show_inside_mimir":
            continue
        out.append({
            "at": row.get("at"),
            "who": str(payload.get("title") or "").strip() or "someone",
            "package": payload.get("package"),
        })
    return out


def compose(contacts: list[dict[str, Any]]) -> str | None:
    """Turn the pending list into one line, or None when there is nothing to say.

    Returning None matters as much as the text: "nothing happened" is not worth
    a notification, and sending it teaches you to ignore the next one.
    """
    if not contacts:
        return None

    # Preserve first-contact order while de-duplicating: three messages from one
    # person is one person, not three.
    names: list[str] = []
    for item in reversed(contacts):  # recent_events returns newest first
        who = item["who"]
        if who not in names:
            names.append(who)

    if len(names) == 1:
        return f"{names[0]} got in touch."
    if len(names) == 2:
        return f"{names[0]} and {names[1]} got in touch."
    if len(names) == 3:
        return f"{names[0]}, {names[1]} and {names[2]} got in touch."
    rest = len(names) - 2
    return f"{names[0]}, {names[1]} and {rest} others got in touch."


async def maybe_speak(local_hour: int | None = None) -> dict[str, Any]:
    """One considered decision about whether to say something. Returns what it
    did and why, so this is testable and so the reason is loggable."""
    if local_hour is None:
        local_hour = datetime.now().hour
    if in_quiet_hours(local_hour):
        return {"spoke": False, "reason": "quiet hours"}

    if hub.connection_count == 0:
        return {"spoke": False, "reason": "phone not connected"}

    now = _now()
    last = _parse(store().get(_LAST_NUDGE_KEY))
    if last and (now - last).total_seconds() < MIN_GAP_SECONDS:
        return {"spoke": False, "reason": "too soon since the last nudge"}

    since = _parse(store().get(_LAST_SEEN_KEY))
    contacts = pending_contacts(since)
    text = compose(contacts)
    if not text:
        # Deliberately does NOT advance the watermark: nothing was consumed, so
        # nothing should be marked as seen.
        return {"spoke": False, "reason": "nothing worth saying"}

    delivered = await hub.push({"type": "nudge", "text": text, "source": "digest"})
    if not delivered:
        return {"spoke": False, "reason": "push reached nobody"}

    store().put(_LAST_NUDGE_KEY, now.isoformat())
    newest = max((c["at"] for c in contacts if c.get("at")), default=None)
    if newest:
        store().put(_LAST_SEEN_KEY, newest)
    log.info("nudge: %s", text)
    return {"spoke": True, "text": text, "delivered": delivered, "contacts": len(contacts)}


async def loop() -> None:
    """Background task. Never allowed to die -- a proactive assistant that
    silently stopped being proactive is indistinguishable from a working one,
    which is the worst possible failure mode."""
    log.info("proactive loop started (every %ss)", CHECK_INTERVAL_SECONDS)
    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)
            result = await maybe_speak()
            if result.get("spoke"):
                log.info("spoke: %s", result.get("text"))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("proactive tick failed; continuing")
