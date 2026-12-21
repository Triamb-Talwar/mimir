"""PKCE: refresh with the client id only, and keep the rotated refresh token
(the old one stops working once Spotify issues a new one)."""

import asyncio
import json

from gateway import spotify


def test_refresh_uses_client_id_and_keeps_the_rotated_token(tmp_path, monkeypatch):
    path = tmp_path / "spotify_token.json"
    path.write_text(json.dumps({"client_id": "cid", "refresh_token": "old"}))
    monkeypatch.setattr(spotify, "TOKEN_PATH", str(path))
    spotify._access.update(token=None, expires_at=0.0)
    seen = {}

    class Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, data=None):
            seen.update(headers=headers, data=data)
            return type("R", (), {"raise_for_status": lambda s: None,
                                  "json": lambda s: {"access_token": "a", "expires_in": 3600, "refresh_token": "new"}})()

    monkeypatch.setattr(spotify.httpx, "AsyncClient", Client)
    assert asyncio.run(spotify._token()) == "a"
    assert seen["data"]["client_id"] == "cid" and "Authorization" not in seen["headers"]
    assert json.loads(path.read_text())["refresh_token"] == "new"


def test_his_playlist_matches_on_words():
    from gateway.spotify import _words
    assert _words("Hindi Punjabi") <= _words("Hindi and Punjabi")
    assert _words("my hindi & punjabi playlist") == _words("Hindi and Punjabi")
    assert not _words("Truth") <= _words("Hindi and Punjabi")
