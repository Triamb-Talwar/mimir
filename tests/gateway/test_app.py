import json

import pytest
from fastapi.testclient import TestClient

from gateway.app import app
from gateway.config import settings
from gateway.phone_hub import hub
from gateway.state import store

client = TestClient(app)
TOKEN = {"X-Mimir-Token": settings.shared_token}
HELLO = {"type": "hello", "token": settings.shared_token}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    # fresh sqlite per test + clean hub registries
    import gateway.state as state_mod

    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    hub._connections.clear()
    hub._last_pong.clear()
    hub._pending.clear()
    yield


def recv_frame(ws) -> dict:
    while True:
        msg = json.loads(ws.receive_text())
        if msg.get("type") != "server_ping":
            return msg


def test_health_open():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_state_requires_token():
    assert client.get("/state").status_code == 401
    r = client.get("/state", headers=TOKEN)
    assert r.status_code == 200


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/state"),
        ("post", "/tools/todo"),
        ("post", "/tools/todo/x/complete"),
        ("post", "/tools/reminder"),
        ("post", "/tools/phone/status"),
        ("post", "/events/doomscroll"),
        ("post", "/events/notification"),
        ("post", "/events/pc_game"),
        ("post", "/events/pc_alert_seen"),
    ],
)
def test_all_routes_require_token(method: str, path: str):
    r = getattr(client, method)(path, **({} if method == "get" else {"json": {}}))
    assert r.status_code == 401


def test_todo_roundtrip():
    r = client.post("/tools/todo", headers=TOKEN, json={"text": "buy milk"})
    assert r.status_code == 200 and r.json()["ok"] is True
    todo_id = r.json()["todo"]["id"]

    state = client.get("/state", headers=TOKEN).json()
    assert state["todos"][0]["text"] == "buy milk"
    assert state["todos"][0]["done"] is False

    r = client.post(f"/tools/todo/{todo_id}/complete", headers=TOKEN, json={})
    assert r.json()["ok"] is True
    state = client.get("/state", headers=TOKEN).json()
    assert state["todos"][0]["done"] is True

    r = client.post("/tools/todo/nope/complete", headers=TOKEN, json={})
    assert r.json()["ok"] is False


def test_todo_route_not_shadowed_by_catchall():
    # /tools/todo must hit the todo handler, not run_tool("todo", ...)
    r = client.post("/tools/todo", headers=TOKEN, json={"text": "x"})
    assert "todo" in r.json()


def test_reminder_roundtrip():
    r = client.post("/tools/reminder", headers=TOKEN, json={"text": "call mom", "when": "18:00"})
    assert r.json()["ok"] is True
    state = client.get("/state", headers=TOKEN).json()
    assert state["reminders"][0]["text"] == "call mom"


def test_phone_tool_no_phone_fast():
    import time

    start = time.monotonic()
    r = client.post("/tools/phone/status", headers=TOKEN, json={})
    assert time.monotonic() - start < 2
    body = r.json()
    assert body["ok"] is False and "no phone" in body["error"]


def test_doomscroll_event_visible_in_state():
    r = client.post(
        "/events/doomscroll",
        headers=TOKEN,
        json={"app": "com.examplesocial", "duration_seconds": 60},
    )
    assert r.json()["ok"] is True
    state = client.get("/state", headers=TOKEN).json()
    assert state["quota"][0]["payload"]["app"] == "com.examplesocial"


def test_pc_game_event_logged_and_pushed():
    r = client.post("/events/pc_game", headers=TOKEN, json={"event": "game_started", "payload": {"game": "steam"}})
    body = r.json()
    assert body["ok"] is True
    assert body["delivered"] == 0  # no phone connected
    assert store().recent_events("pc_game")[0]["payload"]["event"] == "game_started"


def test_chat_routes_to_brain_over_websocket(monkeypatch):
    import gateway.app as app_mod

    async def fake_chat(text: str, session: str = "default") -> str:
        return f"brain-reply to: {text}"

    monkeypatch.setattr(app_mod.brain, "chat", fake_chat)
    with TestClient(app) as ws_client:
        with ws_client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps(HELLO))
            ws.send_text(json.dumps({"type": "chat", "text": "hi mimir"}))
            first = recv_frame(ws)
            assert first["type"] == "chat"
            assert first["text"] == "brain-reply to: hi mimir"
            assert recv_frame(ws)["type"] == "chat_done"


def test_doomscroll_ws_event_logged():
    with TestClient(app) as ws_client:
        with ws_client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps(HELLO))
            ws.send_text(json.dumps({"type": "doomscroll_event", "app": "com.reddit.frontpage", "duration_seconds": 30}))
            # chat roundtrip as a fence to ensure prior frame was processed
            ws.send_text(json.dumps({"type": "chat", "text": "x"}))
            recv_frame(ws)
            recv_frame(ws)
    assert store().recent_events("doomscroll")[0]["payload"]["app"] == "com.reddit.frontpage"
