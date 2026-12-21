import json
import threading

import pytest
from fastapi.testclient import TestClient
from gateway.app import app
from gateway.config import settings
from gateway.phone_hub import hub

HELLO = {"type": "hello", "token": settings.shared_token}


def recv_frame(ws) -> dict:
    """Receive the next non-ping frame (the hub's 15s server_ping can race test frames)."""
    while True:
        msg = json.loads(ws.receive_text())
        if msg.get("type") != "server_ping":
            return msg


@pytest.fixture(autouse=True)
def _reset_hub():
    # hub is a module singleton; sockets from a previous test's event loop can
    # linger in its registries and mask the "no connections left" fail-fast path.
    hub._connections.clear()
    hub._last_pong.clear()
    hub._pending.clear()
    yield


def test_bad_token_closes():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "hello", "token": "nope"}))
            try:
                ws.receive_text()
                assert False, "expected close"
            except Exception:
                pass


def test_tool_roundtrip():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps(HELLO))
            result_holder = {}

            def phone_side():
                req = recv_frame(ws)
                assert req["type"] == "phone_tool_request"
                assert req["tool"] == "phone.status"
                ws.send_text(json.dumps({
                    "type": "phone_tool_result",
                    "request_id": req["request_id"],
                    "tool": req["tool"],
                    "result": {"ok": True, "battery": 80},
                }))

            t = threading.Thread(target=phone_side)
            t.start()
            result_holder["r"] = client.portal.call(hub.call_phone_tool, "phone.status", {})
            t.join()
            assert result_holder["r"]["ok"] is True


def test_no_phone_immediate_error():
    with TestClient(app) as client:
        r = client.portal.call(hub.call_phone_tool, "phone.status", {})
        assert r["ok"] is False and "no phone" in r["error"]


def test_disconnect_fails_pending_call_promptly():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps(HELLO))
            fut = client.portal.start_task_soon(hub.call_phone_tool, "phone.status", {})
            req = recv_frame(ws)
            assert req["type"] == "phone_tool_request"
            ws.close()
            # The property under test is "a disconnect fails the pending call
            # immediately instead of waiting out the 30s phone-tool timeout".
            # 15s still proves that decisively -- a regression would hang for
            # the full 30 -- while surviving a cold run, where first-import
            # overhead (antivirus scanning freshly-written .py files, most
            # often) was pushing a 5s bound over the edge and making this fail
            # intermittently for reasons unrelated to the code.
            r = fut.result(timeout=15)
            assert r["ok"] is False and "disconnected" in r["error"]


def test_malformed_frame_ignored_connection_survives():
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps(HELLO))
            ws.send_text("not json")

            def phone_side():
                req = recv_frame(ws)
                ws.send_text(json.dumps({
                    "type": "phone_tool_result",
                    "request_id": req["request_id"],
                    "tool": req["tool"],
                    "result": {"ok": True},
                }))

            t = threading.Thread(target=phone_side)
            t.start()
            r = client.portal.call(hub.call_phone_tool, "phone.status", {})
            t.join()
            assert r["ok"] is True
