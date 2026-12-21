"""His taps, in the Mimir app only (2026-12-21: Discord is out of the picture).

Every approval Mimir needs (NEEDS_TAP tools, a first email to someone new, Claude
Code on the PC running a command) goes through ask(): the app shows a card with
Approve / Deny and a notification, and his tap decides. No tap within TTL = no.
Code decides what needs a tap, never the prompt.
"""
import asyncio
import time
from typing import Any

from .phone_hub import hub

TTL = 15 * 60  # an unanswered request expires: no tap = no
_pending: dict[str, dict[str, Any]] = {}


def public(p: dict) -> dict:
    return {k: p[k] for k in ("id", "title", "detail", "at")}


def pending() -> list[dict]:
    return [public(p) for p in _pending.values() if not p["future"].done()]


async def ask(request_id: str, title: str, detail: str, wait: float) -> str:
    """allow / deny / pending (still waiting after `wait` s; ask again with the same id)."""
    p = _pending.get(request_id)
    if p is None:
        loop = asyncio.get_running_loop()
        p = _pending[request_id] = {"id": request_id, "title": title, "detail": detail[:1500],
                                    "at": time.time(), "future": loop.create_future()}
        loop.call_later(TTL, _expire, request_id)
        await hub.push({"type": "approval", "approval": public(p)})
    try:
        allow = await asyncio.wait_for(asyncio.shield(p["future"]), wait)
    except asyncio.TimeoutError:
        return "pending"
    return "allow" if allow else "deny"


async def resolve(request_id: str, allow: bool) -> bool:
    p = _pending.get(str(request_id))
    if not p or p["future"].done():
        return False
    p["future"].set_result(bool(allow))
    await hub.push({"type": "approval_done", "id": request_id, "allow": bool(allow)})
    return True


def _expire(request_id: str) -> None:
    p = _pending.pop(request_id, None)
    if p and not p["future"].done():
        p["future"].set_result(False)
