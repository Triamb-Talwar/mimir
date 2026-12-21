"""The night lock: at his bedtime the TV goes off (and is turned off again if he
switches it back on), PC games are closed and blocked, and an optional playlist
starts on the phone (it plays to the soundbar over Bluetooth). Deterministic, no
LLM: it runs whatever the brain thinks, like the phone's own lockdown.

Off until he sets night_start_hour (config.set, which needs his tap since it's
one of his rules). Skipping a night takes his reason (night.skip), logged.
The phone side is the existing lockdown hours; set them to match.
"""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from . import policy
from .state import store

log = logging.getLogger("mimir.gateway.night")

_SKIP = "night_skip"      # the date (of the evening) a night was skipped
_NIGHT = "night_state"    # {"night": date, "tv_offs": n}
TICK = 60
PC_EVERY = 5              # minutes between PC re-blocks


def _night_of(now: datetime, start: int) -> str:
    """The evening a lock belongs to: 1am counts as the night before."""
    return (now.date() - timedelta(days=1) if now.hour < start else now.date()).isoformat()


def active(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    p = policy.get()
    start, end = int(p.get("night_start_hour", -1)), int(p.get("night_end_hour", 7))
    if start < 0 or not policy.in_window(start, end, now.hour):
        return False
    return store().get(_SKIP) != _night_of(now, start)


def skip(args: dict[str, Any]) -> dict[str, Any]:
    reason = str(args.get("reason") or "").strip()
    if not reason:
        return {"ok": False, "error": "skipping a night needs his reason, in his words"}
    p = policy.get()
    start = int(p.get("night_start_hour", -1))
    if start < 0:
        return {"ok": False, "error": "the night lock isn't set up"}
    now = datetime.now()
    tonight = _night_of(now, start) if policy.in_window(start, int(p.get("night_end_hour", 7)), now.hour) \
        else now.date().isoformat()
    store().put(_SKIP, tonight)
    store().log_event("night_skip", {"night": tonight, "reason": reason})
    return {"ok": True, "skipped_night_of": tonight}


async def tick(now: datetime | None = None) -> None:
    from . import discord_bot, tools, tv  # late: these import a lot

    now = now or datetime.now()
    if not active(now):
        return
    p = policy.get()
    night = _night_of(now, int(p["night_start_hour"]))
    state = store().get(_NIGHT) or {}
    first = state.get("night") != night
    if first:
        state = {"night": night, "tv_offs": 0}
        playlist = str(p.get("night_playlist") or "")
        if playlist:
            await tools.run_tool("phone.open_url", {"url": playlist})
        await discord_bot.send_auto(
            f"Lights out, brother. TV's off and games are done till {int(p.get('night_end_hour', 7))}:00."
            + (" Your night playlist is on." if playlist else "") + " Sleep well.")
    if first or now.minute % PC_EVERY == 0:
        await tools.run_tool("pc.block", {"reason": "night lock"})  # closes any game; fails soft if the PC is off
    if await tv._state() == "on":
        await tv.command({"action": "power_off"})
        state["tv_offs"] = state.get("tv_offs", 0) + 1
        if not first and not state.get("told"):  # he switched it back on: say so once
            await discord_bot.send_auto("TV went back on, so I turned it off again. It stays off tonight.")
            state["told"] = True
    store().put(_NIGHT, state)


def playlist(args: dict[str, Any]) -> dict[str, Any]:
    """The link that starts at lights-out (a YouTube/Spotify playlist URL); empty clears it."""
    url = str(args.get("url") or "").strip()
    if url and not url.startswith(("https://", "spotify:", "vnd.youtube:")):
        return {"ok": False, "error": "give an https or spotify: link"}
    p = policy.get()
    p["night_playlist"] = url
    policy._save(p)
    return {"ok": True, "night_playlist": url or None}


def status(args: dict[str, Any]) -> dict[str, Any]:
    p = policy.get()
    start = int(p.get("night_start_hour", -1))
    return {"ok": True, "on": start >= 0, "start_hour": start if start >= 0 else None,
            "end_hour": int(p.get("night_end_hour", 7)), "active_now": active(),
            "playlist": p.get("night_playlist") or None, "skipped_night_of": store().get(_SKIP)}


async def loop() -> None:
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("night lock tick failed")
        await asyncio.sleep(TICK)
