import asyncio
import time

from fastapi.testclient import TestClient

from gateway import app as app_mod
from gateway.phone_hub import hub


def test_his_touch_stops_the_brain_driving_the_phone(monkeypatch):
    monkeypatch.setattr(app_mod.settings, "shared_token", "t")
    monkeypatch.setattr(hub, "driver", "Sonnet")
    monkeypatch.setattr(hub, "takeover_until", 0.0)

    async def push(msg):
        return 0
    monkeypatch.setattr(hub, "push", push)
    r = TestClient(app_mod.app).post("/phone/event", json={"kind": "takeover", "target": "com.x"},
                                     headers={"X-Mimir-Token": "t"})
    assert r.json() == {"ok": True} and hub.takeover_until > time.time()
    out = asyncio.run(hub.call_phone_tool("phone.tap_text", {"text": "Send"}))
    assert out["ok"] is False and "took over" in out["error"]


def test_a_direct_tool_call_is_not_blocked(monkeypatch):
    monkeypatch.setattr(hub, "driver", "")  # not a brain turn: e.g. his own direct tool call
    monkeypatch.setattr(hub, "takeover_until", time.time() + 60)

    async def request(frame, timeout):
        return {"result": {"ok": True}}
    monkeypatch.setattr(hub, "_request", request)
    assert asyncio.run(hub.call_phone_tool("phone.tap_text", {"text": "x"}))["ok"] is True
