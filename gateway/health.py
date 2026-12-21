"""Notice when Mimir is broken, before Triamb does.

The failure mode this exists for is silence. When the gateway or the brain dies,
nothing announces it -- you find out by asking Mimir something, getting nothing,
and only then starting to debug. A proactive assistant that has quietly stopped
being proactive looks exactly like one with nothing to say, which is the worst
property a system like this can have.

So the gateway watches its own dependencies and says something the *first* time
each one breaks, and again when it recovers. Deliberately not a monitoring
stack: the useful 95% of that is a loop, a threshold, and the discipline not to
repeat yourself.

Repetition is the thing to get right. An alert that fires every five minutes
while the PC is off is noise, and noise trains you to ignore the channel that
was supposed to tell you something was wrong. Each check therefore reports only
on TRANSITIONS -- healthy to broken, broken to healthy -- never on the steady
state.
"""

import asyncio
import logging
import os
import socket
import time
from typing import Any

import httpx

from . import policy
from .config import settings
from .phone_hub import hub
from .state import store

log = logging.getLogger("mimir.gateway.health")

CHECK_INTERVAL_SECONDS = 120

#: Consecutive failures before saying anything. A single miss is usually a
#: restart, a sleeping laptop, or a wifi blip -- announcing those is exactly the
#: noise that makes an alert channel worthless.
FAILURES_BEFORE_ALERTING = 3

_STATE_KEY = "health_component_state"


async def _brain_ok() -> bool:
    """The brain is up if its session endpoint answers at all. Any HTTP reply
    proves the process is alive and serving, which is what is being asked."""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(f"{settings.brain_url}/session")
            return r.status_code < 500
    except Exception:
        return False


#: Away from home, the phone reaches the Pi only through this Funnel name.
PUBLIC_HOST = os.environ.get("MIMIR_PUBLIC_HOST", "your-host.your-tailnet.ts.net")


async def _public_link_ok() -> bool | None:
    """On 2026-10-26 Tailscale stopped publishing the Funnel name (NXDOMAIN on
    every resolver) and the phone was cut off all day away from home, while
    everything looked fine from home. None = no internet: not this check's call."""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get("https://dns.google/resolve", params={"name": PUBLIC_HOST, "type": "A"})
            return r.json().get("Status") == 0
    except Exception:
        return None


async def _announce(text: str) -> None:
    """Discord first: when the phone is what broke, a phone nudge never lands."""
    from . import discord_bot
    if policy.is_quiet():  # his sleeping hours: leave a trace, not a buzz
        log.info("quiet hours, not announcing: %s", text)
        return
    try:
        await discord_bot.send_owner(f"[Mimir health] {text}")
    except Exception:
        log.exception("health DM failed")
    await hub.push({"type": "nudge", "text": text, "source": "health"})


def _phone_ok() -> bool:
    return hub.connection_count > 0


async def _accessibility_ok() -> bool | None:
    """Whether the phone's accessibility service is actually alive.

    This is the component that does ALL enforcement -- app blocking, site
    blocking, quota counting. It dies periodically on this phone after a release
    APK is installed, and when it does, everything silently stops working while
    looking completely normal. That happened today and nothing announced it;
    it was found by hand hours later.

    None means "cannot tell right now" (phone unreachable), which must NOT be
    treated as broken -- otherwise every phone disconnect raises a false alarm
    about accessibility too.
    """
    if hub.connection_count == 0:
        return None
    try:
        result = await hub.call_phone_tool("phone.status", {}, False)
    except Exception:
        return None
    if not result.get("ok"):
        return None
    return bool(result.get("operator_accessibility"))


#: Asking the phone wakes its radio (and used to pop the app open), so the
#: watcher is checked this rarely; the other checks cost the phone nothing.
ACCESSIBILITY_CHECK_SECONDS = 1800
_last_accessibility_check = float("-inf")


async def probe() -> dict[str, bool]:
    """Current truth about each dependency."""
    global _last_accessibility_check
    state = {"brain": await _brain_ok(), "phone": _phone_ok()}
    public = await _public_link_ok()
    if public is not None:
        state["public_link"] = public
    if time.monotonic() - _last_accessibility_check >= ACCESSIBILITY_CHECK_SECONDS:
        _last_accessibility_check = time.monotonic()
        accessibility = await _accessibility_ok()
        if accessibility is not None:
            state["accessibility"] = accessibility
    return state


def _describe(component: str, healthy: bool) -> str:
    if component == "brain":
        return (
            "Mimir's brain is back." if healthy
            else "Mimir's brain is down — I can still run tools, but I can't think. "
                 "Check mimir-brain on the Pi."
        )
    if component == "accessibility":
        return (
            "Accessibility is back — blocking is running again." if healthy
            else "Mimir's accessibility service has stopped, so NOTHING is being "
                 "blocked or counted on your phone. Settings > Accessibility > "
                 "Mimir, toggle it off and on."
        )
    if component == "public_link":
        return (
            "My public address is back, so your phone can reach me from anywhere again." if healthy
            else "Your phone can't reach me away from home: my public address "
                 f"({PUBLIC_HOST}) stopped resolving. On the Pi run: tailscale funnel reset && "
                 "tailscale funnel --bg --set-path /phone http://127.0.0.1:8645/phone && "
                 "tailscale funnel --bg --set-path /pc http://127.0.0.1:8645/pc"
        )
    if component == "phone":
        return (
            "Phone's back online." if healthy
            else "The phone has been disconnected for a while — "
                 "blocking still runs on-device, but I can't reach it."
        )
    return f"{component} is {'back' if healthy else 'down'}."


async def check_once(now_healthy: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    """One pass. Returns the transitions it announced, so this is testable and
    so a caller can see what happened without reading logs."""
    if now_healthy is None:
        now_healthy = await probe()

    before: dict[str, Any] = store().get(_STATE_KEY, {}) or {}
    tracked = dict(before)
    announced: list[dict[str, Any]] = []

    for component, healthy in now_healthy.items():
        entry = tracked.get(component) or {"failures": 0, "alerted": False}
        failures = int(entry.get("failures", 0))
        alerted = bool(entry.get("alerted", False))

        if healthy:
            # Only worth mentioning a recovery if a problem was ever announced.
            if alerted:
                text = _describe(component, True)
                await _announce(text)
                announced.append({"component": component, "state": "recovered", "text": text})
                log.info("recovered: %s", component)
            tracked[component] = {"failures": 0, "alerted": False}
            continue

        failures += 1
        # The `not alerted` guard is what stops this repeating every two minutes
        # for as long as the PC stays off.
        if failures >= FAILURES_BEFORE_ALERTING and not alerted:
            text = _describe(component, False)
            await _announce(text)
            announced.append({"component": component, "state": "down", "text": text})
            log.warning("down: %s after %s failures", component, failures)
            alerted = True
        tracked[component] = {"failures": failures, "alerted": alerted}

    if tracked != before:  # the Pi's flash is slow; don't rewrite a no-op
        store().put(_STATE_KEY, tracked)
    return announced


async def loop() -> None:
    log.info("health loop started (every %ss)", CHECK_INTERVAL_SECONDS)
    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)
            await check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            # A health monitor that dies of its own exception is worse than
            # none, because it looks like everything is fine.
            log.exception("health tick failed; continuing")


WATCHDOG_SECONDS = 20
WATCHDOG_FAILURES = 3


def _pet() -> None:
    """Tell systemd we're alive (WatchdogSec= in the unit). A no-op without
    NOTIFY_SOCKET, i.e. anywhere but under systemd."""
    path = os.environ.get("NOTIFY_SOCKET")
    if not path:
        return
    if path.startswith("@"):  # abstract socket
        path = "\0" + path[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"WATCHDOG=1", path)


async def watchdog() -> None:
    """Pet systemd every 20s while a real DB read works. After 3 failures stop
    petting, so systemd restarts us, and say why once. Discord lives in memory,
    so the DM works even when the disk is gone (a DB outage on 2026-10-27 went
    unnoticed because nothing watched the thing everything else depends on)."""
    failures = 0
    while True:
        try:
            store().get("watchdog")
            failures = 0
            _pet()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failures += 1
            log.exception("watchdog: DB read failed (%s in a row)", failures)
            if failures == WATCHDOG_FAILURES:
                from . import discord_bot
                try:
                    await discord_bot.send_owner(f"[Mimir health] my database is failing, "
                                                 f"systemd will restart me: {exc!r}")
                except Exception:
                    log.exception("watchdog DM failed")
        await asyncio.sleep(WATCHDOG_SECONDS)
