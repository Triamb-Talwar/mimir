"""Bridge from the spine (on the Pi) to the Windows agent (on the PC).

The PC is an *arm*, not part of the spine: it watches game time and closes
processes, which can only be done on the machine itself. So this call crosses a
real machine boundary, and it can cross it two ways.

Order matters. The LAN address is tried first because it needs nothing running
on the PC beyond the agent itself -- in particular it does NOT need Tailscale,
whose Windows client has to be started by hand here and is reported to make games
and browsing stutter. Gaming happens at home with the PC on the LAN, which is
exactly when the PC-side focus features matter, so the common case never touches
the tailnet. The tailnet address stays as a fallback for controlling the PC from
away, which is rare and worth starting Tailscale by hand for.
"""

import logging

import httpx

from . import pc_link
from .config import settings

log = logging.getLogger("mimir.gateway.windows_agent")

#: Remembers which base URL answered last, so a healthy PC costs one attempt
#: rather than re-walking the list on every call.
_preferred: str | None = None


def _candidates() -> list[str]:
    """Base URLs to try, in order, de-duplicated but order-preserving."""
    raw = [part.strip() for part in settings.windows_agent_url.split(",")]
    urls = [part for part in raw if part]
    if _preferred and _preferred in urls:
        urls = [_preferred] + [url for url in urls if url != _preferred]
    return list(dict.fromkeys(urls))


async def call(method: str, path: str, payload: dict | None = None) -> dict:
    """Through the PC's own long-poll first (works on any network, see
    pc_link), then the direct addresses."""
    relayed = await pc_link.call("agent", method, path, json=payload, timeout=20)
    if relayed is not None and isinstance(relayed.get("json"), dict):
        return relayed["json"]
    if pc_link.online():
        # The helper answers (voice works) but the game agent doesn't: say so,
        # instead of "PC unreachable" while he's sending voice notes through it.
        return {"ok": False, "error": "the PC is on, but its game-time agent isn't running "
                                      "(restarting the PC, or windows_agent/run_agent.ps1, starts it)"}
    return await _direct(method, path, payload)


async def _direct(method: str, path: str, payload: dict | None = None) -> dict:
    global _preferred
    errors: list[str] = []
    for base in _candidates():
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.request(
                    method,
                    f"{base}{path}",
                    json=payload,
                    headers={"X-Mimir-Token": settings.shared_token},
                )
                r.raise_for_status()
                if _preferred != base:
                    log.info("windows agent reachable at %s", base)
                    _preferred = base
                return r.json()
        except Exception as exc:
            errors.append(f"{base}: {exc}")
    # Every route failed, so the PC is asleep or the agent is not running. That
    # is a normal state, not an error worth alarming about -- PC tools simply
    # do not apply while the machine is off.
    _preferred = None
    return {"ok": False, "error": "windows agent unreachable: " + "; ".join(errors)}
