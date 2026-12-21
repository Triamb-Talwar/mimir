"""What is blocked, for how long, and when — owned by the server.

The app used to own this. The blocklist was a Kotlin constant, quotas and
lockdown hours were SharedPreferences, and so "Mimir, block LinkedIn too" meant
editing Kotlin, rebuilding a 114MB APK and reinstalling it. An assistant that
needs a release to change a rule is not one that can act on the spot.

So policy lives here and the phone becomes an executor: it syncs the rules down,
caches them, and enforces them itself. Two properties that both have to hold:

  server-authoritative   Mimir changes a rule and it takes effect, no rebuild
  offline-enforcing      the phone keeps enforcing with the Pi unreachable,
                         on a plane, or with the gateway restarting

Those are only compatible if policy is *pushed and cached*, never *queried at
enforcement time*. The Kotlin tick runs every five seconds and must never depend
on a network call -- blocking that fails open when the wifi drops is not
blocking. So the phone writes what it receives into the same SharedPreferences
keys the native tick already reads, and the tick neither knows nor cares that
the values came from a server.

`version` exists so the phone can tell "nothing changed" from "changed back",
and so a stale cache is detectable rather than silently authoritative.
"""

import re
import time
from datetime import datetime, timedelta
from typing import Any

from .state import store

_POLICY_KEY = "policy"

#: Shipped defaults, used until the server has been told otherwise. These match
#: what was previously hardcoded in Kotlin, so a phone that syncs before anyone
#: has customised anything behaves exactly as it did before.
DEFAULT_POLICY: dict[str, Any] = {
    "version": 1,
    # Sorted, because block() sorts on write -- unsorted defaults would mean
    # the list silently reorders itself after the first edit.
    "blocked_apps": sorted([
        "com.examplesocial",
        "com.google.android.youtube",
        "com.twitter.android",
        "com.zhiliaoapp.musically",
        "com.reddit.frontpage",
        "in.mohalla.sharechat",
    ]),
    "blocked_sites": sorted([
        "examplesocial.example.com", "youtube.com", "youtu.be", "twitter.com",
        "x.com", "tiktok.com", "reddit.com", "sharechat.com",
    ]),
    "daily_quota_seconds": 1800,
    # Non-productive time after which Mimir starts a conversation. Not a
    # cutoff: the quota above is the backstop for when no conversation happens.
    "checkin_seconds": 3600,
    # Device owner only: blocks developer options/ADB on the phone, the last
    # way around the blocker short of a factory reset. Off = maintenance window.
    "lock_debugging": False,
    "lockdown_start_hour": 6,
    "lockdown_end_hour": 8,
    # Mimir's own quiet hours (no proactive DMs, no health alerts), brief and
    # heartbeat. Set through config.set, not hard-coded in the callers.
    "quiet_start_hour": 1,
    "quiet_end_hour": 9,
    "brief_hour": 9,  # -1 = no morning brief
    "heartbeat_minutes": 30,  # 0 = no heartbeat
    # The night lock (gateway/night.py): -1 = off. Changing it needs his tap.
    "night_start_hour": -1,
    "night_end_hour": 7,
    "night_playlist": "",
}

PACKAGE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$", re.IGNORECASE)
DOMAIN_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", re.IGNORECASE)


def get() -> dict[str, Any]:
    stored = store().get(_POLICY_KEY)
    if not stored:
        return dict(DEFAULT_POLICY)
    merged = dict(DEFAULT_POLICY)
    merged.update(stored)
    return merged


def _save(policy: dict[str, Any]) -> dict[str, Any]:
    # Bumping the version on every write is what lets the phone distinguish a
    # policy that has not changed from one that changed and changed back.
    policy["version"] = int(policy.get("version", 1)) + 1
    policy["updated_at"] = int(time.time())
    store().put(_POLICY_KEY, policy)
    return policy


def block(args: dict[str, Any]) -> dict[str, Any]:
    """Add an app or a site to the blocklist. Takes effect on the next sync."""
    package = str(args.get("package") or "").strip().lower()
    site = str(args.get("site") or args.get("domain") or "").strip().lower()
    site = site.removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0]

    if not package and not site:
        return {"ok": False, "error": "give a package or a site"}

    policy = get()
    if package:
        if not PACKAGE_PATTERN.match(package):
            return {"ok": False, "error": f"{package!r} is not an android package name"}
        if package in policy["blocked_apps"]:
            return {"ok": True, "already": True, "package": package}
        policy["blocked_apps"] = sorted({*policy["blocked_apps"], package})
    if site:
        if not DOMAIN_PATTERN.match(site):
            return {"ok": False, "error": f"{site!r} is not a domain"}
        if site in policy["blocked_sites"]:
            return {"ok": True, "already": True, "site": site}
        policy["blocked_sites"] = sorted({*policy["blocked_sites"], site})

    saved = _save(policy)
    return {"ok": True, "version": saved["version"],
            **({"package": package} if package else {}), **({"site": site} if site else {})}


def unblock(args: dict[str, Any]) -> dict[str, Any]:
    package = str(args.get("package") or "").strip().lower()
    site = str(args.get("site") or args.get("domain") or "").strip().lower()
    if not package and not site:
        return {"ok": False, "error": "give a package or a site"}

    policy = get()
    removed = []
    if package and package in policy["blocked_apps"]:
        policy["blocked_apps"] = [p for p in policy["blocked_apps"] if p != package]
        removed.append(package)
    if site and site in policy["blocked_sites"]:
        policy["blocked_sites"] = [s for s in policy["blocked_sites"] if s != site]
        removed.append(site)
    if not removed:
        return {"ok": False, "error": "that was not blocked"}
    saved = _save(policy)
    return {"ok": True, "removed": removed, "version": saved["version"]}


def set_quota(args: dict[str, Any]) -> dict[str, Any]:
    """Change the daily allowance for blocked apps and sites."""
    raw = args.get("minutes", args.get("seconds"))
    if raw is None:
        return {"ok": False, "error": "give minutes"}
    try:
        seconds = int(raw) * 60 if "minutes" in args else int(raw)
    except (TypeError, ValueError):
        return {"ok": False, "error": "minutes must be a number"}
    # A ceiling as well as a floor: "set my quota to 9999" is the same
    # talking-past-your-own-rules move the game negotiation guards against.
    if not (0 <= seconds <= 6 * 3600):
        return {"ok": False, "error": "quota must be between 0 and 360 minutes"}

    policy = get()
    policy["daily_quota_seconds"] = seconds
    saved = _save(policy)
    return {"ok": True, "daily_quota_seconds": seconds, "version": saved["version"]}


def set_lockdown(args: dict[str, Any]) -> dict[str, Any]:
    """The hours where nothing is negotiable. start > end wraps midnight
    (22 to 6); start == end means no lockdown."""
    try:
        start = int(args.get("start_hour", args.get("start")))
        end = int(args.get("end_hour", args.get("end")))
    except (TypeError, ValueError):
        return {"ok": False, "error": "give start_hour and end_hour as 0-23"}
    if not (0 <= start <= 23 and 0 <= end <= 23):
        return {"ok": False, "error": "hours must be 0-23"}

    policy = get()
    policy["lockdown_start_hour"] = start
    policy["lockdown_end_hour"] = end
    saved = _save(policy)
    return {"ok": True, "lockdown_start_hour": start, "lockdown_end_hour": end,
            "version": saved["version"]}


def in_window(start: int, end: int, hour: int) -> bool:
    """Whether `hour` is in [start, end), wrapping midnight when start > end.
    start == end is an empty window (22:00-06:00 used to be silently ignored)."""
    if start == end:
        return False
    return start <= hour < end if start < end else hour >= start or hour < end


def is_quiet(hour: int | None = None) -> bool:
    p = get()
    h = time.localtime().tm_hour if hour is None else hour
    return in_window(int(p["quiet_start_hour"]), int(p["quiet_end_hour"]), h)


def in_lockdown(p: dict[str, Any], hour: int) -> bool:
    return in_window(int(p["lockdown_start_hour"]), int(p["lockdown_end_hour"]), hour)


#: key -> (stored key, low, high, seconds-per-unit, off value or None).
#: The off value is allowed in addition to the low..high range.
_CONFIG: dict[str, tuple[str, int, int, int, int | None]] = {
    "checkin_minutes": ("checkin_seconds", 10, 240, 60, None),
    "quiet_start_hour": ("quiet_start_hour", 0, 23, 1, None),
    "quiet_end_hour": ("quiet_end_hour", 0, 23, 1, None),
    "brief_hour": ("brief_hour", 0, 23, 1, -1),
    "heartbeat_minutes": ("heartbeat_minutes", 15, 120, 1, 0),
    "night_start_hour": ("night_start_hour", 0, 23, 1, -1),
    "night_end_hour": ("night_end_hour", 0, 23, 1, None),
}


def config_get(args: dict[str, Any]) -> dict[str, Any]:
    p = get()
    values = {k: int(p[stored]) // unit for k, (stored, _lo, _hi, unit, _off) in _CONFIG.items()}
    key = str(args.get("key") or "").strip()
    if not key:
        return {"ok": True, "config": values}
    return {"ok": True, key: values[key]} if key in values else {"ok": False, "error": f"unknown key {key!r}; keys: {sorted(values)}"}


def config_set(args: dict[str, Any]) -> dict[str, Any]:
    """One bounded setter for the settings Mimir may own."""
    key = str(args.get("key") or "").strip()
    if key not in _CONFIG:
        return {"ok": False, "error": f"unknown key {key!r}; keys: {sorted(_CONFIG)}"}
    stored, lo, hi, unit, off = _CONFIG[key]
    try:
        value = int(args.get("value"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "value must be a whole number"}
    if value != off and not lo <= value <= hi:
        return {"ok": False, "error": f"{key} must be {lo}-{hi}" + (f" (or {off} for off)" if off is not None else "")}
    p = get()
    p[stored] = value * unit
    saved = _save(p)
    return {"ok": True, key: value, "version": saved["version"]}


def set_debug_lock(args: dict[str, Any]) -> dict[str, Any]:
    on = args.get("on")
    if not isinstance(on, bool):
        return {"ok": False, "error": "give on: true or false"}
    policy = get()
    policy["lock_debugging"] = on
    saved = _save(policy)
    return {"ok": True, "lock_debugging": on, "version": saved["version"],
            "note": "takes effect at the phone's next report or poll"}


_EXCEPTIONS_KEY = "exceptions"

#: Longest single exception Mimir may grant. A ceiling for the same reason
#: set_quota has one: an assistant that can be talked into "all day" is not one.
MAX_EXCEPTION_MINUTES = 60

#: A grant the phone hasn't collected within this long lapses, so "2 more
#: minutes" said at 7pm can't silently unlock the phone at midnight.
DELIVERY_WINDOW_SECONDS = 15 * 60


def _live(now: int) -> list[dict[str, Any]]:
    return [
        g for g in store().get(_EXCEPTIONS_KEY, [])
        if (g.get("until") or 0) > now
        or (g.get("until") is None and g["at"] + DELIVERY_WINDOW_SECONDS > now)
    ]


def grant_exception(args: dict[str, Any]) -> dict[str, Any]:
    """A temporary unlock Mimir grants after hearing a reason. The baseline
    policy is never touched, so "twenty more minutes" can never quietly become
    the new rule. The minutes start when the PHONE collects it (see
    deliver_exception), not now: on 2026-10-24 a 2-minute grant mostly expired
    before the phone heard about it."""
    reason = str(args.get("reason") or "").strip()
    if not reason:
        return {"ok": False, "error": "an exception needs his reason, in his words"}
    try:
        minutes = int(args.get("minutes"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "give minutes"}
    if not (1 <= minutes <= MAX_EXCEPTION_MINUTES):
        return {"ok": False, "error": f"minutes must be 1-{MAX_EXCEPTION_MINUTES}"}
    now = int(time.time())
    grant = {"minutes": minutes, "reason": reason, "at": now, "until": None}
    store().put(_EXCEPTIONS_KEY, [*_live(now), grant])
    store().log_event("exception", grant)
    return {"ok": True, "minutes": minutes, "starts": "when he next opens the blocked app"}


_EXTRA_KEY = "extra_today"

#: Most extra minutes Mimir may add in one day, however many asks it hears.
MAX_EXTRA_MINUTES_PER_DAY = 120


def _date() -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time()))


def extend_today(args: dict[str, Any]) -> dict[str, Any]:
    """"Ten more minutes": raise TODAY's limit. Unlike an exception it needs no
    block to deliver it and can't lapse unused; it ends at midnight on its own,
    and the base limit is never touched."""
    reason = str(args.get("reason") or "").strip()
    if not reason:
        return {"ok": False, "error": "extra time needs his reason, in his words"}
    try:
        minutes = int(args.get("minutes"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "give minutes"}
    if not (1 <= minutes <= MAX_EXCEPTION_MINUTES):
        return {"ok": False, "error": f"minutes must be 1-{MAX_EXCEPTION_MINUTES}"}
    extra = store().get(_EXTRA_KEY) or {}
    if extra.get("date") != _date():
        extra = {"date": _date(), "minutes": 0, "granted": 0, "reasons": []}
    granted = int(extra.get("granted", extra["minutes"]))
    if granted + minutes > MAX_EXTRA_MINUTES_PER_DAY:
        return {"ok": False, "error": f"he already has {granted} extra minutes "
                                      f"today; the cap is {MAX_EXTRA_MINUTES_PER_DAY}"}
    # Already past the limit? The grant starts from what he's used, or "+10" at
    # 159/150 gives him 1 minute (2026-11-04).
    behind = max(0, _used_minutes_today() - int(today()["daily_quota_seconds"]) // 60)
    extra["minutes"] += behind + minutes
    extra["granted"] = granted + minutes
    extra["reasons"].append(reason)
    store().put(_EXTRA_KEY, extra)
    store().log_event("extra_time", {"minutes": minutes, "reason": reason})
    return {"ok": True, "limit_today_minutes": int(today()["daily_quota_seconds"]) // 60,
            "extra_today_minutes": extra["minutes"],
            "note": "a blocked phone picks it up within about 20 seconds; tell him to wait that long, then reopen the app"}


def _used_minutes_today() -> int:
    """Non-productive minutes the phone last reported today (0 if none yet)."""
    usage = store().get("phone_usage") or {}
    at = str(usage.get("reported_at") or "")
    if not at or datetime.fromisoformat(at).astimezone().date() != datetime.now().date():
        return 0
    return int(usage.get("total_seconds") or 0) // 60


def allow_for(args: dict[str, Any]) -> dict[str, Any]:
    """"LinkedIn for 10 min": the phone counts every blocked app against ONE
    shared cap, so raising the cap opened ExampleSocial too (2026-11-02, -04, -07).
    Instead take just this app or site off the list, and put it back when the
    time is up (a scheduled policy.block)."""
    from . import scheduler  # late: scheduler runs tools, tools import us

    reason = str(args.get("reason") or "").strip()
    if not reason:
        return {"ok": False, "error": "time for one app needs his reason, in his words"}
    try:
        minutes = int(args.get("minutes"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "give minutes"}
    if not (1 <= minutes <= MAX_EXCEPTION_MINUTES):
        return {"ok": False, "error": f"minutes must be 1-{MAX_EXCEPTION_MINUTES}"}
    target = {k: args[k] for k in ("package", "site") if args.get(k)}
    out = unblock(target)
    if not out["ok"]:
        return out
    # +1: the scheduler takes whole minutes, so round up rather than into the past.
    at = (datetime.now() + timedelta(minutes=minutes + 1)).strftime("%Y-%m-%dT%H:%M")
    back = scheduler.add(f"time's up for {', '.join(out['removed'])}", at,
                         {"tool": "policy.block", "args": target})
    if not back["ok"]:
        block(target)  # never leave it open with nothing to close it
        return {"ok": False, "error": f"couldn't schedule the re-block: {back['error']}"}
    store().log_event("extra_time", {"minutes": minutes, "reason": reason, "only": out["removed"]})
    return {"ok": True, "open": out["removed"], "blocked_again_at": back["fires_at"],
            "note": "only this one opens; everything else stays capped. The phone picks it up in about 20 seconds"}


def limits_today(args: dict[str, Any]) -> dict[str, Any]:
    """Set TODAY's total limit directly ("make it 60 today"), without touching
    the base. On 2026-10-26 the base was changed instead, which stuck."""
    if args.get("total_minutes") is None:
        # Called to READ (the brain kept doing this, 2026-11-03 and -09): just answer.
        return {"ok": True, "limit_today_minutes": int(today()["daily_quota_seconds"]) // 60,
                "note": "to change it, pass total_minutes and his reason; usage.today has minutes used"}
    reason = str(args.get("reason") or "").strip()
    if not reason:
        return {"ok": False, "error": "a change to today's limit needs his reason"}
    try:
        total = int(args.get("total_minutes"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "give total_minutes"}
    base = int(get()["daily_quota_seconds"]) // 60
    if not 0 <= total <= base + MAX_EXTRA_MINUTES_PER_DAY:
        return {"ok": False, "error": f"total_minutes must be 0-{base + MAX_EXTRA_MINUTES_PER_DAY}"}
    extra = store().get(_EXTRA_KEY) or {}
    reasons = extra.get("reasons", []) if extra.get("date") == _date() else []
    store().put(_EXTRA_KEY, {"date": _date(), "minutes": total - base, "reasons": [*reasons, reason]})
    store().log_event("limits_today", {"total_minutes": total, "reason": reason})
    return {"ok": True, "limit_today_minutes": total, "base_minutes": base}


def today() -> dict[str, Any]:
    """The policy as it applies today: base quota plus today's extra minutes.
    Read-only and never saved, so extra time can't stick past midnight."""
    p = get()
    extra = store().get(_EXTRA_KEY) or {}
    if extra.get("date") == _date():
        p["daily_quota_seconds"] = max(0, int(p["daily_quota_seconds"]) + int(extra["minutes"]) * 60)
    return p


def deliver_exception() -> int:
    """The phone is asking. Start the clock on any grant it hasn't seen yet and
    return when the current exception ends (epoch seconds, 0 if none)."""
    now = int(time.time())
    grants = _live(now)
    for g in grants:
        if g.get("until") is None:
            g["until"] = now + g["minutes"] * 60
    store().put(_EXCEPTIONS_KEY, grants)
    return max((g["until"] for g in grants), default=0)


def exception_until() -> int:
    """Read-only view for tools: when the delivered exception ends, or 0."""
    now = int(time.time())
    return max((g["until"] or 0 for g in _live(now)), default=0)
