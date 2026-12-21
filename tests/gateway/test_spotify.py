"""Spotify: unconnected fails softly with the fix; play picks the right body."""

import asyncio

import pytest

from gateway import spotify


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_creds(monkeypatch, tmp_path):
    monkeypatch.setattr(spotify, "TOKEN_PATH", str(tmp_path / "absent.json"))
    spotify._access.update({"token": None, "expires_at": 0.0})


def test_unconnected_says_how_to_fix_it():
    out = run(spotify.command({"action": "pause"}))
    assert out["ok"] is False and out["connected"] is False and "spotify_auth" in out["error"]


def test_play_track_uses_uris_and_playlist_uses_context(monkeypatch):
    calls = []

    async def fake(method, url, **kw):
        calls.append((method, kw))
        if method == "GET":
            kind = kw["params"]["type"]
            return {"ok": True, kind + "s": {"items": [{"uri": f"spotify:{kind}:1", "name": "Top"}]}}
        return {"ok": True}
    monkeypatch.setattr(spotify, "_call", fake)

    assert run(spotify.play_query("x", "track"))["playing"] == "Top"
    assert calls[-1][1]["json"] == {"uris": ["spotify:track:1"]}
    run(spotify.play_query("x", "playlist"))
    assert calls[-1][1]["json"] == {"context_uri": "spotify:playlist:1"}


def test_bad_input_is_rejected_without_a_network_call():
    assert run(spotify.command({"action": "play"}))["ok"] is False
    assert run(spotify.command({"action": "volume", "percent": "loud"}))["ok"] is False
    assert run(spotify.play_query("x", "podcast"))["ok"] is False
