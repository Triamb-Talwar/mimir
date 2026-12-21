"""Triamb's calendar, so Mimir knows what he is supposed to be doing.

A nudge without context is nagging. "You have been on reels for forty minutes"
is mildly useful; "you have been on reels for forty minutes and standup is in
ten" is the difference between an assistant and a screen-time widget. This is
the piece that lets the proactive loop know which one it is saying.

Deliberately no Google client libraries. The Calendar REST API is a token
refresh and two GETs, `httpx` is already here, and both machines block pip
under PEP 668 — so pulling in google-api-python-client would mean fighting
packaging for something that fits in a page. Refresh tokens do not expire
unless revoked, so the browser dance happens once on the PC and the Pi only
ever does the refresh.

Failure is always soft. A calendar that cannot be read must never break a reply:
Mimir says it does not know what is coming up, which is true, rather than
erroring at someone who asked what time their meeting is.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

log = logging.getLogger("mimir.gateway.calendar")

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/calendar/v3"

TOKEN_PATH = os.environ.get(
    "MIMIR_GOOGLE_TOKEN_PATH",
    os.path.join(os.path.dirname(__file__), "data", "google_token.json"),
)

#: Cached access token, refreshed on demand. Google's last an hour; re-fetching
#: one per question would be a needless round trip on every single reply.
_access: dict[str, Any] = {"token": None, "expires_at": 0.0}


def _load_credentials() -> dict[str, Any] | None:
    import json
    try:
        with open(TOKEN_PATH, encoding="utf-8") as handle:
            creds = json.load(handle)
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("google token file is unreadable")
        return None
    if not creds.get("refresh_token"):
        return None
    return creds


def is_connected() -> bool:
    return _load_credentials() is not None


async def _access_token() -> str | None:
    now = datetime.now(timezone.utc).timestamp()
    if _access["token"] and _access["expires_at"] > now + 60:
        return _access["token"]

    creds = _load_credentials()
    if not creds:
        return None
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(TOKEN_URL, data={
                "client_id": creds["client_id"],
                "client_secret": creds["client_secret"],
                "refresh_token": creds["refresh_token"],
                "grant_type": "refresh_token",
            })
            r.raise_for_status()
            payload = r.json()
    except Exception:
        log.exception("google token refresh failed")
        return None

    _access["token"] = payload.get("access_token")
    _access["expires_at"] = now + int(payload.get("expires_in", 3600))
    return _access["token"]


def _describe(event: dict[str, Any]) -> dict[str, Any]:
    start = event.get("start", {})
    end = event.get("end", {})
    # An all-day event carries `date`; a timed one carries `dateTime`. Saying
    # "at 00:00" for an all-day event is the kind of small wrongness that makes
    # an assistant feel unreliable.
    all_day = "date" in start
    return {
        "id": event.get("id"),  # for calendar.delete
        "summary": event.get("summary") or "(no title)",
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "all_day": all_day,
        "location": event.get("location"),
    }


async def events_between(start: datetime, end: datetime, limit: int = 20) -> dict[str, Any]:
    token = await _access_token()
    if not token:
        return {
            "ok": False,
            "error": "calendar is not connected — run scripts/google_calendar_auth.py once",
            "connected": False,
        }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{API_BASE}/calendars/primary/events",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "timeMin": start.isoformat(),
                    "timeMax": end.isoformat(),
                    # Expands recurring events into real occurrences, without
                    # which a weekly standup shows up once, in the past.
                    "singleEvents": "true",
                    "orderBy": "startTime",
                    "maxResults": limit,
                },
            )
            r.raise_for_status()
            items = r.json().get("items", [])
    except Exception as exc:
        log.exception("calendar query failed")
        return {"ok": False, "error": f"calendar unreachable: {exc}", "connected": True}

    return {"ok": True, "events": [_describe(e) for e in items], "count": len(items)}


async def today(args: dict[str, Any] | None = None) -> dict[str, Any]:
    now = datetime.now(timezone.utc).astimezone()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return await events_between(start, start + timedelta(days=1))


async def upcoming(args: dict[str, Any] | None = None) -> dict[str, Any]:
    """What is coming, from now — the question actually asked when someone says
    "what's next". Starting at *now* rather than midnight matters: at 6pm,
    today's finished meetings are not an answer."""
    args = args or {}
    try:
        hours = int(args.get("hours", 12))
    except (TypeError, ValueError):
        hours = 12
    hours = max(1, min(hours, 24 * 14))
    now = datetime.now(timezone.utc).astimezone()
    return await events_between(now, now + timedelta(hours=hours))


async def next_event() -> dict[str, Any]:
    result = await upcoming({"hours": 24})
    if not result.get("ok"):
        return result
    events = result.get("events", [])
    return {"ok": True, "next": events[0] if events else None}


async def busy_now() -> dict[str, Any]:
    """Whether he is in something right now — the check the proactive loop wants
    before interrupting."""
    now = datetime.now(timezone.utc).astimezone()
    result = await events_between(now - timedelta(hours=4), now + timedelta(minutes=1), limit=20)
    if not result.get("ok"):
        return result
    for event in result.get("events", []):
        if event.get("all_day"):
            continue
        try:
            start = datetime.fromisoformat(str(event["start"]))
            end = datetime.fromisoformat(str(event["end"]))
        except (TypeError, ValueError):
            continue
        if start <= now <= end:
            return {"ok": True, "busy": True, "event": event}
    return {"ok": True, "busy": False, "event": None}
