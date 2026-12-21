"""Spotify playback via the official Web API.

Same shape as calendar_api: no SDK, a token refresh plus a few calls over
httpx, secrets in gateway/data/ (gitignored) written once by
scripts/spotify_auth.py on the PC. Controlling playback needs Spotify Premium
and an active device; without one the API answers 404, which is surfaced as
plain words. Every failure is soft.
"""

import asyncio
import base64
import json
import logging
import os
import time
from typing import Any

import httpx

log = logging.getLogger("mimir.gateway.spotify")

TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1/me/player"
SEARCH = "https://api.spotify.com/v1/search"
TOKEN_PATH = os.environ.get(
    "MIMIR_SPOTIFY_TOKEN_PATH",
    os.path.join(os.path.dirname(__file__), "data", "spotify_token.json"))

_access: dict[str, Any] = {"token": None, "expires_at": 0.0}


def _creds() -> dict[str, Any] | None:
    try:
        with open(TOKEN_PATH, encoding="utf-8") as h:
            c = json.load(h)
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("spotify token file unreadable")
        return None
    return c if c.get("refresh_token") else None


def is_connected() -> bool:
    return _creds() is not None


async def _token() -> str | None:
    if _access["token"] and _access["expires_at"] > time.time() + 60:
        return _access["token"]
    c = _creds()
    if not c:
        return None
    # PKCE tokens (no client secret) refresh with the client id alone; older
    # secret-based ones with Basic auth.
    data = {"grant_type": "refresh_token", "refresh_token": c["refresh_token"]}
    headers = {}
    if c.get("client_secret"):
        headers["Authorization"] = "Basic " + base64.b64encode(f"{c['client_id']}:{c['client_secret']}".encode()).decode()
    else:
        data["client_id"] = c["client_id"]
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(TOKEN_URL, headers=headers, data=data)
            r.raise_for_status()
            p = r.json()
    except Exception:
        log.exception("spotify token refresh failed")
        return None
    if p.get("refresh_token") and p["refresh_token"] != c["refresh_token"]:
        # PKCE rotates the refresh token: the old one stops working, so keep the new one.
        with open(TOKEN_PATH, "w", encoding="utf-8") as h:
            json.dump({**c, "refresh_token": p["refresh_token"]}, h)
    _access.update(token=p.get("access_token"), expires_at=time.time() + int(p.get("expires_in", 3600)))
    return _access["token"]


async def _call(method: str, url: str, **kw: Any) -> dict[str, Any]:
    token = await _token()
    if not token:
        return {"ok": False, "connected": False,
                "error": "spotify is not connected: run scripts/spotify_auth.py once"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
    except Exception as exc:
        return {"ok": False, "error": f"spotify unreachable: {exc}"}
    if r.status_code == 404:
        return {"ok": False, "error": "no active Spotify device: open Spotify on a phone, TV or speaker first"}
    if r.status_code >= 400:
        # Spotify's own words: a 403 was always reported as "needs Premium", but on
        # 2026-11-09 it was "user not registered for this application" (dev mode).
        return {"ok": False, "error": f"Spotify said {r.status_code}: {r.text[:200]}"}
    try:
        return {"ok": True, **(r.json() if r.content else {})}
    except ValueError:
        return {"ok": True}


async def now_playing() -> dict[str, Any]:
    out = await _call("GET", API + "/currently-playing")
    if not out.get("ok"):
        return out
    item = out.get("item")
    if not item:
        return {"ok": True, "playing": False}
    return {"ok": True, "playing": bool(out.get("is_playing")), "track": item["name"],
            "artists": ", ".join(a["name"] for a in item["artists"])}


async def play_query(query: str, kind: str = "track") -> dict[str, Any]:
    """Search, then play the top hit. Tracks go as `uris`; the rest as `context_uri`."""
    if kind not in ("track", "playlist", "album", "artist"):
        return {"ok": False, "error": "kind: track|playlist|album|artist"}
    found = await _call("GET", SEARCH, params={"q": query, "type": kind, "limit": 1})
    if not found.get("ok"):
        return found
    items = [i for i in found.get(kind + "s", {}).get("items", []) if i]
    if not items:
        return {"ok": False, "error": f"nothing found for {query!r}"}
    top = items[0]
    body = {"uris": [top["uri"]]} if kind == "track" else {"context_uri": top["uri"]}
    out = await _call("PUT", API + "/play", params=_on(), json=body)
    return {**out, "playing": top["name"]} if out.get("ok") else out


async def my_playlists() -> list[dict[str, Any]]:
    out = await _call("GET", "https://api.spotify.com/v1/me/playlists", params={"limit": 50})
    return [{"name": p["name"], "uri": p["uri"], "tracks": (p.get("tracks") or {}).get("total")}
            for p in (out.get("items") or []) if p] if out.get("ok") else []


def _words(text: str) -> set[str]:
    """"Hindi & Punjabi" and "my hindi punjabi playlist" -> {"hindi", "punjabi"}."""
    import re
    return set(re.findall(r"[a-z0-9]+", text.lower().replace("&", " and "))) - {"my", "playlist", "the", "and", "songs"}


async def play_mine(name: str) -> dict[str, Any] | None:
    """His own playlist by name first ("play my gym playlist"); None = no match.
    Matches on words, so "Hindi Punjabi" finds "Hindi and Punjabi" (2026-11-10 it
    didn't, and a public "Party Mix" played instead)."""
    want = _words(name)
    mine = await my_playlists()
    hit = next((p for p in mine if want and _words(p["name"]) == want), None) or         next((p for p in mine if want and want <= _words(p["name"])), None)
    if hit is None:
        return None
    out = await _call("PUT", API + "/play", params=_on(), json={"context_uri": hit["uri"]})
    return {**out, "playing": hit["name"], "from": "his playlists"} if out.get("ok") else out


async def _liked() -> dict[str, Any]:
    """Liked Songs isn't a playlist in the API; it's the user's collection context."""
    me = await _call("GET", "https://api.spotify.com/v1/me")
    if not me.get("ok"):
        return me
    out = await _call("PUT", API + "/play", params=_on(), json={"context_uri": f"spotify:user:{me['id']}:collection"})
    return {**out, "playing": "Liked Songs"} if out.get("ok") else out


_DEVICE: dict[str, str | None] = {"id": None}  # where the last wake put playback


async def _pick_device(uri: str) -> str | None:
    """No ACTIVE device: use any of his devices that's online (phone first, then
    PC, then anything); if none, open Spotify on the phone and wait for it."""
    from . import tools  # late: tools imports this module
    rank = {"Smartphone": 0, "Computer": 1}
    for attempt in range(9):
        devices = (await _call("GET", API + "/devices")).get("devices") or []
        if devices:
            best = min(devices, key=lambda d: rank.get(d.get("type"), 2))
            return best["id"]
        if attempt == 0:
            await tools.run_tool("phone.open_url", {"url": uri or "spotify:", "package": "com.spotify.music"})
        await asyncio.sleep(1.5)
    return None


def _on() -> dict[str, str]:
    return {"device_id": _DEVICE["id"]} if _DEVICE["id"] else {}


def _no_device(out: dict[str, Any]) -> bool:
    return not out.get("ok") and "no active Spotify device" in str(out.get("error"))


async def command(args: dict[str, Any]) -> dict[str, Any]:
    _DEVICE["id"] = None
    if args.get("action") == "devices":
        return await _call("GET", API + "/devices")
    if want := str(args.get("device") or "").lower().strip():
        # Play on a named device ("TV", "pc", "Triamb's phone"); it used to be ignored and
        # always played on the phone (2026-11-10).
        devices = (await _call("GET", API + "/devices")).get("devices") or []
        hit = next((d for d in devices if want in f"{d.get('name')} {d.get('type')}".lower()), None)
        if not hit:
            return {"ok": False, "error": f"no Spotify device matching {want!r} is online; online: "
                    f"{[d.get('name') + ' (' + d.get('type', '') + ')' for d in devices]}. Open Spotify on "
                    "that device first (for the TV: tv app spotify, wait, then try again)"}
        _DEVICE["id"] = hit["id"]
    out = await _command(args)
    if _no_device(out) and str(args.get("action")) in ("play", "resume"):
        q = str(args.get("query") or "").lower()
        _DEVICE["id"] = await _pick_device("spotify:collection:tracks" if "liked" in q else "spotify:")
        if _DEVICE["id"]:
            out = await _command(args)
        else:
            out["error"] += " (no Spotify device online, and opening Spotify on his phone didn't register one in time)"
    if out.get("ok") and str(args.get("action")) in ("play", "resume", "pause", "next", "previous", "volume"):
        out["verified"] = await _verify()
    return out


async def _verify() -> dict[str, Any]:
    """What Spotify itself reports right after the action: the proof, so Mimir
    never has to guess where it's playing (2026-11-10)."""
    await asyncio.sleep(1.5)  # let the player settle
    st = await _call("GET", API)
    if not st.get("ok") or not st.get("device"):
        return {"playing": False, "note": "Spotify reports no active player"}
    item = st.get("item") or {}
    return {"playing": bool(st.get("is_playing")), "device": st["device"].get("name"),
            "device_type": st["device"].get("type"), "volume": st["device"].get("volume_percent"),
            "track": item.get("name"), "artists": ", ".join(a["name"] for a in item.get("artists", []))}


async def _command(args: dict[str, Any]) -> dict[str, Any]:
    """action: play (query, kind) | playlists | pause | resume | next | previous | volume (percent) | now_playing."""
    a = str(args.get("action") or "")
    if a == "playlists":
        mine = await my_playlists()
        liked = await _call("GET", "https://api.spotify.com/v1/me/tracks", params={"limit": 1})
        return {"ok": True, "playlists": mine, "liked_songs": liked.get("total") if liked.get("ok") else None}
    if a == "play":
        q = str(args.get("query") or "").strip()
        if not q:
            return {"ok": False, "error": "missing query"}
        kind = str(args.get("kind") or "track")
        if "liked" in q.lower():
            return await _liked()
        if kind == "playlist" and (mine := await play_mine(q)) is not None:
            return mine
        return await play_query(q, kind)
    if a == "pause":
        return await _call("PUT", API + "/pause")
    if a == "resume":
        return await _call("PUT", API + "/play", params=_on())
    if a == "next":
        return await _call("POST", API + "/next")
    if a == "previous":
        return await _call("POST", API + "/previous")
    if a == "volume":
        try:
            pct = max(0, min(100, int(args.get("percent"))))
        except (TypeError, ValueError):
            return {"ok": False, "error": "percent must be 0-100"}
        return await _call("PUT", API + "/volume", params={"volume_percent": pct})
    if a == "now_playing":
        return await now_playing()
    return {"ok": False, "error": "action: play|pause|resume|next|previous|volume|now_playing|playlists|devices (play/resume take device=name or type)"}
