"""The PC calls home; the Pi never calls the PC.

The PC moves between home wifi and his phone's hotspot, and PC Tailscale
sticks in "starting" after reboots, so the Pi can't count on reaching it. The
PC helper (voice/voice_server.py) instead holds a long-poll on GET /pc/poll
through Funnel, which works from any network. A call for the PC is queued
here, handed out on the next poll, run by the helper against its own
localhost services, and answered via POST /pc/result.

Bodies travel as {"json": ...} or {"b64": ...} so binary audio (Discord voice
notes in, Mimir's voice out) survives the trip.
"""

import asyncio
import time
import uuid
from typing import Any

#: The PC counts as reachable if it polled within this long.
ONLINE_WINDOW_SECONDS = 40.0
#: How long one poll is held open waiting for work.
POLL_HOLD_SECONDS = 25.0

_queue: asyncio.Queue | None = None
_pending: dict[str, asyncio.Future] = {}
_last_poll = 0.0


def _q() -> asyncio.Queue:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue()
    return _queue


def online() -> bool:
    return time.monotonic() - _last_poll < ONLINE_WINDOW_SECONDS


async def call(target: str, method: str, path: str, *, json: Any = None,
               b64: str | None = None, timeout: float = 60.0) -> dict[str, Any] | None:
    """Run one HTTP call on the PC. target is "agent" (game watcher, :8765) or
    "helper" (voice + Claude Code, :8770). Returns {"status", "json"|"b64"}, or
    None if the PC isn't polling or didn't answer in time."""
    if not online():
        return None
    request_id = uuid.uuid4().hex
    future = asyncio.get_running_loop().create_future()
    _pending[request_id] = future
    await _q().put({"id": request_id, "target": target, "method": method, "path": path,
                    **({"json": json} if json is not None else {}),
                    **({"b64": b64} if b64 is not None else {})})
    try:
        return await asyncio.wait_for(future, timeout)
    except asyncio.TimeoutError:
        return None
    finally:
        _pending.pop(request_id, None)


async def poll() -> list[dict[str, Any]]:
    """Held open until there's work or POLL_HOLD_SECONDS pass."""
    global _last_poll
    _last_poll = time.monotonic()
    try:
        first = await asyncio.wait_for(_q().get(), POLL_HOLD_SECONDS)
    except asyncio.TimeoutError:
        _last_poll = time.monotonic()
        return []
    batch = [first]
    while not _q().empty():
        batch.append(_q().get_nowait())
    _last_poll = time.monotonic()
    # Drop calls whose caller already gave up, so a stale request (an
    # extension, say) can never run later at a surprising moment.
    return [c for c in batch if c["id"] in _pending]


def result(body: dict[str, Any]) -> None:
    future = _pending.get(str(body.get("id")))
    if future and not future.done():
        future.set_result(body)
