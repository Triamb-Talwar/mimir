"""Client for the PC's voice server (voice/voice_server.py).

Both calls return None on ANY failure: the PC is off, asleep, gaming with the
server stopped, or Tailscale on it is down. Voice is a bonus; the caller
falls back to text and never surfaces an error.
"""

import asyncio
import base64
import logging
import os

import httpx

from . import pc_link
from .config import settings

log = logging.getLogger("mimir.gateway.voice")

_TIMEOUT = httpx.Timeout(60.0, connect=3.0)


async def _post(path: str, **kwargs) -> httpx.Response | None:
    if not settings.voice_url:
        return None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            r = await client.post(f"{settings.voice_url}{path}",
                                  headers={"X-Mimir-Token": settings.shared_token}, **kwargs)
        if r.status_code == 200:
            return r
        log.warning("voice %s -> %s %s", path, r.status_code, r.text[:120])
    except httpx.HTTPError as exc:
        log.info("voice %s unavailable: %s", path, exc.__class__.__name__)
    return None


async def _cloud_hear(audio: bytes) -> str | None:
    """PC off: transcribe on OpenRouter (Gemini Flash, a fraction of a cent a
    note). ffmpeg turns Discord's ogg/opus into mp3, which every provider takes."""
    from .vision import URL
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "mp3", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        mp3, _ = await asyncio.wait_for(proc.communicate(audio), 30)
        model = os.environ.get("MIMIR_VISION_MODEL", "").strip() or "google/gemini-2.5-flash"
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(URL, headers={"Authorization": f"Bearer {key}"}, json={
                "model": model, "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "Transcribe this voice note exactly as spoken (Hinglish is fine; he is talking to his assistant, Mimir). "
                                             "Reply with only the transcript."},
                    {"type": "input_audio", "input_audio": {"data": base64.b64encode(mp3).decode(),
                                                            "format": "mp3"}}]}]})
            r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip() or None
    except Exception:  # noqa: BLE001 -- voice is a bonus; the caller asks him to type
        log.exception("cloud transcription failed")
        return None


async def hear(audio: bytes) -> str | None:
    relayed = await pc_link.call("helper", "POST", "/stt", b64=base64.b64encode(audio).decode())
    if relayed is not None:
        text = ((relayed.get("json") or {}).get("text") or "") if relayed.get("status") == 200 else ""
    else:
        r = await _post("/stt", content=audio)
        text = (r.json().get("text") or "") if r else ""
    return text.strip() or await _cloud_hear(audio)


async def speak(text: str) -> bytes | None:
    relayed = await pc_link.call("helper", "POST", "/tts", json={"text": text})
    if relayed is not None:
        return base64.b64decode(relayed["b64"]) if relayed.get("status") == 200 and relayed.get("b64") else None
    r = await _post("/tts", json={"text": text})
    return r.content if r else None
