"""The walls: with its own token the brain can do most things, but loosening his
limits needs his Discord tap (even hidden in a scheduled action), /freeze stops
everything, and the brain never gets the shared token or his other secrets."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from gateway import app as app_mod
from gateway import brain, policy
from gateway.config import settings
from gateway.state import store

client = TestClient(app_mod.app)
SHARED = {"X-Mimir-Token": settings.shared_token}
BRAIN = {"X-Mimir-Token": "brain-test-token"}


@pytest.fixture(autouse=True)
def taps(tmp_path, monkeypatch):
    import gateway.state as state_mod
    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    monkeypatch.setattr(settings, "brain_token", "brain-test-token")
    asked, answer = [], ["deny"]

    async def approval(request_id, title, detail, wait):
        text = f"{title}\n{detail}"
        asked.append(text)
        return answer[0]

    monkeypatch.setattr(app_mod.approvals, "ask", approval)
    return asked, answer


def test_ordinary_tools_need_no_tap(taps):
    asked, _ = taps
    r = client.post("/tools/policy/extend_today", json={"minutes": 5, "reason": "HR chat"}, headers=BRAIN)
    assert r.json()["ok"] is True and asked == []


def test_loosening_a_limit_needs_his_tap(taps):
    asked, answer = taps
    base = policy.get()["daily_quota_seconds"]
    out = client.post("/tools/policy/set_quota", json={"minutes": 300}, headers=BRAIN).json()
    assert out["ok"] is False and "didn't approve" in out["error"] and len(asked) == 1
    assert policy.get()["daily_quota_seconds"] == base
    answer[0] = "allow"
    client.post("/tools/policy/set_quota", json={"minutes": 45}, headers=BRAIN)
    assert policy.get()["daily_quota_seconds"] == 45 * 60


def test_it_cant_hide_in_a_scheduled_action(taps):
    asked, _ = taps
    out = client.post("/tools/remind", json={"at": "2099-01-01T10:00", "text": "x",
                                              "action": {"tool": "policy.unblock",
                                                         "args": {"package": "com.examplesocial"}}},
                      headers=BRAIN).json()
    assert out["ok"] is False and len(asked) == 1
    assert not store().get("reminders", [])


def test_freeze_stops_every_brain_tool_but_not_the_gateway(taps):
    store().put("frozen", True)
    out = client.post("/tools/usage/today", json={}, headers=BRAIN).json()
    assert out["ok"] is False and "frozen" in out["error"]
    assert client.post("/tools/usage/today", json={}, headers=SHARED).json()["ok"] is True


def test_the_brain_token_opens_tools_only():
    assert client.post("/phone/event", json={"kind": "poll"}, headers=BRAIN).status_code == 401
    assert client.get("/policy", headers=BRAIN).status_code == 401


def test_the_brain_process_gets_an_env_allowlist(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "would-bill-the-api")
    seen = {}

    class Proc:
        returncode = 0

        async def communicate(self, prompt):
            return b'{"result": "hi", "session_id": "s"}', b""

    async def spawn(*args, env=None, **_):
        seen["env"], seen["args"] = env, args
        return Proc()

    monkeypatch.setattr(brain.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(brain, "_claude_system", lambda: "persona")
    asyncio.run(brain._claude("hi", "test"))
    env = seen["env"]
    assert "DISCORD_BOT_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert env["MIMIR_BRAIN_TOKEN"] == "brain-test-token" and settings.shared_token not in env.values()
    args = list(seen["args"])
    assert args[args.index("--permission-mode") + 1] == "dontAsk" and "--tools" not in args


def test_session_list_survives_the_pc_being_off(monkeypatch):
    from gateway import tools

    async def offline(*a, **k):
        return None

    monkeypatch.setattr(tools.pc_link, "call", offline)
    assert asyncio.run(tools.run_tool("pc.claude_sessions", {}))["ok"] is False  # nothing cached yet
    client.post("/pc/claude/digest", json={"sessions": [{"id": "s1", "title": "Accountify release",
                                                         "last_reply": "Patch 2 is live"}]}, headers=SHARED)
    out = asyncio.run(tools.run_tool("pc.claude_sessions", {}))
    assert out["ok"] and out["sessions"][0]["last_reply"] == "Patch 2 is live" and "offline" in out["note"]
