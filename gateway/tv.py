"""The living-room TV: a Samsung (Tizen, 2021) at 192.168.1.10, over
its own local remote API (the one the SmartThings app uses on the LAN). No
cloud, no account: the first connection shows "Allow" on the TV once; the token
it hands back lives in gateway/data (unreadable to the brain).

It was an Android-TV-over-ADB module until 2026-11-09, which a Samsung never
answered. The soundbar is on optical (no CEC), so TV volume doesn't move it;
the PS5 is on HDMI 2.1. Everything fails soft: {"ok": False, "error": ...}.
"""

import asyncio
import base64
import json
import os
import re
import socket
import ssl
import uuid
from pathlib import Path
from typing import Any

import httpx
import websockets

HOST = os.environ.get("MIMIR_TV_HOST", "192.168.1.10")
MAC = os.environ.get("MIMIR_TV_MAC", "F0:70:4F:39:EB:62")
TOKEN_PATH = Path(__file__).resolve().parent / "data" / "samsung_tv_token"
_NAME = base64.b64encode(b"Mimir").decode()

KEYS = {
    "volume_up": "KEY_VOLUP", "volume_down": "KEY_VOLDOWN", "mute": "KEY_MUTE",
    "play_pause": "KEY_PLAY", "pause": "KEY_PAUSE", "home": "KEY_HOME", "back": "KEY_RETURN",
    "source": "KEY_SOURCE", "hdmi": "KEY_HDMI", "enter": "KEY_ENTER",
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT",
}


async def _state() -> str:
    """"on", "standby" (asleep, network still up) or "off" (no answer)."""
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(f"http://{HOST}:8001/api/v2/")
        return str(r.json()["device"].get("PowerState") or "on")
    except Exception:  # noqa: BLE001
        return "off"


async def _ws():
    """An authorised remote-control socket. The first ever connection waits up
    to 30 s for him to press Allow on the TV."""
    token = TOKEN_PATH.read_text().strip() if TOKEN_PATH.exists() else ""
    url = (f"wss://{HOST}:8002/api/v2/channels/samsung.remote.control?name={_NAME}"
           + (f"&token={token}" if token else ""))
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # the TV's cert is self-signed
    ws = await websockets.connect(url, ssl=ctx, open_timeout=5)
    hello = json.loads(await asyncio.wait_for(ws.recv(), 30))
    if hello.get("event") != "ms.channel.connect":
        await ws.close()
        raise RuntimeError("the TV refused the connection (press Allow on the TV, or it's set to deny)")
    new = (hello.get("data") or {}).get("token")
    if new and new != token:
        TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_PATH.write_text(new)
    return ws


async def _keys(*keys: str) -> dict[str, Any]:
    try:
        ws = await _ws()
        async with ws:
            for k in keys:
                await ws.send(json.dumps({"method": "ms.remote.control", "params": {
                    "Cmd": "Click", "DataOfCmd": k, "Option": "false", "TypeOfRemote": "SendRemoteKey"}}))
                await asyncio.sleep(0.15)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"TV unreachable: {exc}"}
    return {"ok": True, "sent": list(keys)}


#: Tizen app ids, checked on his TV 2026-11-09 (this 2021 model doesn't answer
#: the installed-apps request, but GET/POST /api/v2/applications/<id> works).
APPS = {"youtube": "111299001912", "netflix": "3201907018807", "prime": "3201910019365",
        "spotify": "3201606009684", "appletv": "3201807016597", "browser": "3202010022079"}


async def _app(name: str) -> dict[str, Any]:
    want = re.sub(r"\W", "", name.lower()).replace("primevideo", "prime").replace("amazon", "prime")
    app_id = next((v for k, v in APPS.items() if want and (want in k or k in want)), None)
    if app_id is None:
        return {"ok": False, "error": f"unknown app; known: {', '.join(APPS)}"}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(f"http://{HOST}:8001/api/v2/applications/{app_id}")
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"TV unreachable: {exc}"}
    return {"ok": r.status_code == 200, "launched": name} if r.status_code == 200 else \
        {"ok": False, "error": f"the TV said {r.status_code}"}


_LOUNGE = "https://www.youtube.com/api/lounge"
_DIAL = f"http://{HOST}:8080/ws/apps/YouTube"


async def _cast(client: httpx.AsyncClient, video: str) -> bool:
    """YouTube's own casting protocol ("Lounge"), what his phone's cast button does.
    The TV ignores plain DIAL v=/deep links (it just opened the home screen, 2026-11-09)."""
    dial = (await client.get(_DIAL)).text
    screen = re.search(r"<screenId>(.*?)</screenId>", dial)
    if not screen:
        return False
    tok = (await client.post(f"{_LOUNGE}/pairing/get_lounge_token_batch",
                             data={"screen_ids": screen.group(1)})).json()["screens"][0]["loungeToken"]
    base = {"device": "REMOTE_CONTROL", "id": uuid.uuid4().hex, "name": "Mimir", "app": "youtube-desktop",
            "mdx-version": "3", "loungeIdToken": tok, "VER": "8", "v": "2", "t": "1", "ui": "1", "CVER": "1"}
    bind = await client.post(f"{_LOUNGE}/bc/bind", params={**base, "RID": "1"}, data={"count": "0"})
    sid, gs = re.search(r'"c","(.*?)"', bind.text), re.search(r'"S","(.*?)"', bind.text)
    if not (sid and gs):
        return False
    r = await client.post(f"{_LOUNGE}/bc/bind", params={**base, "RID": "2", "SID": sid.group(1), "gsessionid": gs.group(1)},
                          data={"count": "1", "ofs": "0", "req0__sc": "setPlaylist", "req0_videoId": video,
                                "req0_currentTime": "0", "req0_currentIndex": "0", "req0_videoIds": video,
                                "req0_listId": "", "req0_audioOnly": "false"})
    return r.status_code == 200


async def _youtube(link: str) -> dict[str, Any]:
    """Play one YouTube video on the TV. Takes a link or a bare id."""
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", link) or re.fullmatch(r"([\w-]{11})", link)
    if not m:
        return {"ok": False, "error": "give a YouTube link or video id"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            if "<state>running</state>" not in (await client.get(_DIAL)).text:
                await client.post(_DIAL, headers={"Origin": "https://www.youtube.com"})  # start YouTube
                for _ in range(10):
                    await asyncio.sleep(1.5)
                    if "<state>running</state>" in (await client.get(_DIAL)).text:
                        break
            # A just-started YouTube says "running" before it accepts casts: retry a few times.
            for attempt in range(6):
                if await _cast(client, m.group(1)):
                    running = "<state>running</state>" in (await client.get(_DIAL)).text
                    return {"ok": True, "playing": m.group(1), "verified": {"youtube_running_on_tv": running}}
                await asyncio.sleep(3)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return {"ok": False, "error": f"couldn't cast to the TV: {exc}"}
    return {"ok": False, "error": "YouTube on the TV didn't accept the video (is the TV on?)"}


def _wake() -> None:
    packet = b"\xff" * 6 + bytes.fromhex(MAC.replace(":", "")) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in ("255.255.255.255", HOST):
            s.sendto(packet, (addr, 9))


PS5_HOST = os.environ.get("MIMIR_PS5_HOST", "192.168.1.11")


async def ps5_status() -> dict[str, Any]:
    """Sony's discovery query (no login): 200 = awake, 620 = rest mode, silence = off or
    rest without "stay connected". Unicast: broadcasts don't cross his Wi-Fi (2026-11-10)."""
    def ask() -> str:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(2)
            s.sendto(b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n", (PS5_HOST, 9302))
            return s.recvfrom(2048)[0].decode(errors="replace")
    try:
        reply = await asyncio.to_thread(ask)
    except OSError:
        return {"ok": True, "ps5": "off or unreachable (rest mode without 'stay connected to the internet', "
                                    f"or a new IP: it was {PS5_HOST})", "verified": True}
    state = "on" if " 200 " in reply else "rest" if " 620 " in reply else reply.split("\n")[0]
    return {"ok": True, "ps5": state, "verified": True}


async def command(args: dict[str, Any]) -> dict[str, Any]:
    """action: power_on | power_off | status | a KEYS name | volume {steps} |
    app {name} (no name: list installed) | key {key} (any Samsung KEY_*)."""
    action = str(args.get("action") or "").strip()
    if action == "status":
        return {"ok": True, "power": await _state()}
    if action == "ps5":
        return await ps5_status()
    if action == "power_on":
        state = await _state()
        if state == "on":
            return {"ok": True, "already": "on"}
        if state == "standby":
            await _keys("KEY_POWER")  # asleep but on the network: the power key wakes it (2026-11-09)
        else:
            _wake()  # silent on the network: Wake-on-LAN is the only hope
        for _ in range(10):
            await asyncio.sleep(1.5)
            if await _state() == "on":
                return {"ok": True, "power": "on"}
        if state == "standby":
            return {"ok": False, "error": "the TV is in standby and ignored the power key; try again in a few seconds"}
        # Silent on the network: either no power at all (switched off at the wall, 2026-11-09)
        # or its network-wake setting is off. Can't tell which from here, so say both.
        return {"ok": False, "error": "the TV didn't wake and isn't on the network at all: either it's "
                                      "switched off at the wall/plug, or 'Power On with Mobile' is off "
                                      "(Settings > General > Network > Expert Settings). Ask which."}
    if action == "power_off":
        if await _state() != "on":
            return {"ok": True, "already": "off"}
        out = await _keys("KEY_POWER")  # a toggle, so only ever sent when it's on
        for _ in range(6):  # verify: it must stop reporting "on"
            await asyncio.sleep(1.5)
            if await _state() != "on":
                return {"ok": True, "power": "off", "verified": True}
        return {**out, "ok": False, "error": "sent the power key but the TV still reports on"}
    if action in KEYS:
        return await _keys(KEYS[action])
    if action == "key":
        key = str(args.get("key") or "").upper()
        return await _keys(key) if re.fullmatch(r"KEY_[A-Z0-9_]+", key) else {"ok": False, "error": "key like KEY_HDMI1"}
    if action == "volume":
        try:
            steps = max(-20, min(20, int(args.get("steps", 1))))
        except (TypeError, ValueError):
            return {"ok": False, "error": "steps must be an integer"}
        return await _keys(*[KEYS["volume_up" if steps > 0 else "volume_down"]] * abs(steps)) if steps else {"ok": True}
    if action == "app":
        return await _app(str(args.get("name") or "").strip())
    if action == "youtube":
        return await _youtube(str(args.get("url") or args.get("id") or "").strip())
    return {"ok": False, "error": f"unknown action; use power_on, power_off, status, {', '.join(KEYS)}, "
                                  "volume, app, key"}
