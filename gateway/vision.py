"""Look at an image: his Discord photos and the phone's screenshots.

The brain model can't see, so a vision model describes the picture and the text
goes into the prompt. OpenRouter, one HTTP call; the key stays on the Pi.
"""

import os

import httpx

URL = "https://openrouter.ai/api/v1/chat/completions"


async def describe(image: str, question: str = "") -> str:
    """`image` is an https URL or a data: URL. Raises on any failure, so a
    caller can say it couldn't read the image rather than pretend."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    model = os.environ.get("MIMIR_VISION_MODEL", "").strip() or "google/gemini-2.5-flash"
    prompt = question.strip() or "Describe this image. Transcribe any text in it."
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(URL, headers={"Authorization": f"Bearer {key}"}, json={
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image}}]}]})
        r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()
