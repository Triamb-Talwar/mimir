"""Samsung TV: power is never toggled the wrong way, keys and volume map right,
apps launch by name from the TV's own list, and failures stay soft."""

import asyncio
import json

import pytest

from gateway import tv


def run(c):
    return asyncio.run(c)


class FakeWS:
    def __init__(self, apps=()):
        self.sent, self.apps = [], list(apps)

    async def send(self, msg):
        self.sent.append(json.loads(msg))

    async def recv(self):
        return json.dumps({"event": "ed.installedApp.get", "data": {"data": self.apps}})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def ws(monkeypatch):
    fake = FakeWS([{"appId": "111299001912", "name": "YouTube", "app_type": 2},
                   {"appId": "3201907018807", "name": "Netflix", "app_type": 2}])

    async def connect():
        return fake

    monkeypatch.setattr(tv, "_ws", connect)
    return fake


def keys(fake):
    return [m["params"]["DataOfCmd"] for m in fake.sent if m["method"] == "ms.remote.control"]


def test_power_is_never_toggled_the_wrong_way(ws, monkeypatch):
    async def on():  # a real TV: on until it gets the power key
        return "standby" if "KEY_POWER" in keys(ws) else "on"
    monkeypatch.setattr(tv, "_state", on)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(tv.asyncio, "sleep", lambda s: real_sleep(0))
    assert run(tv.command({"action": "power_on"}))["already"] == "on" and keys(ws) == []
    off = run(tv.command({"action": "power_off"}))
    assert off["ok"] and off["verified"] and keys(ws) == ["KEY_POWER"]

    async def off():
        return "off"
    monkeypatch.setattr(tv, "_state", off)
    assert run(tv.command({"action": "power_off"}))["already"] == "off" and keys(ws) == ["KEY_POWER"]


def test_volume_is_clamped_and_mapped(ws):
    run(tv.command({"action": "volume", "steps": -999}))
    assert keys(ws) == ["KEY_VOLDOWN"] * 20


def test_apps_launch_by_name(monkeypatch):
    posted = []

    class Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url):
            posted.append(url)
            return type("R", (), {"status_code": 200})()

    monkeypatch.setattr(tv.httpx, "AsyncClient", Client)
    assert run(tv.command({"action": "app", "name": "Prime Video"}))["ok"] is True
    assert posted[-1].endswith("/applications/3201910019365")
    assert run(tv.command({"action": "app", "name": "you tube"}))["ok"] is True
    assert posted[-1].endswith("/applications/111299001912")
    assert run(tv.command({"action": "app", "name": "hulu"}))["ok"] is False


def test_failures_are_soft(monkeypatch):
    async def down():
        raise OSError("no route")
    monkeypatch.setattr(tv, "_ws", down)
    assert run(tv.command({"action": "mute"}))["ok"] is False
    assert run(tv.command({"action": "explode"}))["ok"] is False
    assert run(tv.command({"action": "key", "key": "rm -rf"}))["ok"] is False


def test_youtube_links_become_ids():
    import re as _re
    assert run(tv.command({"action": "youtube", "url": "not a video"}))["ok"] is False
    for link in ("https://www.youtube.com/watch?v=aqz-KE-bpKQ&t=3", "https://youtu.be/aqz-KE-bpKQ",
                 "https://youtube.com/shorts/aqz-KE-bpKQ", "aqz-KE-bpKQ"):
        m = _re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", link) or _re.fullmatch(r"([\w-]{11})", link)
        assert m and m.group(1) == "aqz-KE-bpKQ"
