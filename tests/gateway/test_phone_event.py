"""The phone reports moments, Mimir speaks once, and its decision rides back."""

import pytest
from fastapi.testclient import TestClient

from gateway import app as app_mod
from gateway import policy
from gateway.config import settings

client = TestClient(app_mod.app)
TOKEN = {"X-Mimir-Token": settings.shared_token}
CHECKIN = {"kind": "checkin", "usage": {"total_seconds": 3600,
                                        "apps": {"com.examplesocial": 2520, "web:youtube.com": 1080}}}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    import gateway.state as state_mod

    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    spoken = []

    async def fake_send(text):
        spoken.append(text)
        return True

    monkeypatch.setattr(app_mod.discord_bot, "send_auto", fake_send)
    yield spoken


def test_checkin_messages_once_not_every_report(_reset):
    for _ in range(3):
        r = client.post("/phone/event", json=CHECKIN, headers=TOKEN)
        assert r.status_code == 200
    assert len(_reset) == 1
    assert "examplesocial" in _reset[0] and "NOTHING" not in _reset[0]
    assert client.post("/phone/event", json=CHECKIN).status_code == 401


def test_a_block_is_told_once_a_day_per_app(_reset):
    """The phone re-reports a block every ~20 min while he's capped."""
    for target in ("com.examplesocial", "com.examplesocial", "com.linkedin.android"):
        client.post("/phone/event", json={"kind": "blocked", "target": target, "reason": "quota",
                                          "usage": {"total_seconds": 9000}}, headers=TOKEN)
    assert len(_reset) == 2
    assert "com.examplesocial is closed: daily limit reached (150 of 30 min)" in _reset[0]


def test_extra_time_starts_from_what_he_already_used():
    from gateway.state import store
    from datetime import datetime
    base = policy.get()["daily_quota_seconds"] // 60
    store().put("phone_usage", {"total_seconds": (base + 9) * 60, "reported_at": datetime.now().astimezone().isoformat()})
    out = policy.extend_today({"minutes": 10, "reason": "she replied"})
    assert out["limit_today_minutes"] == base + 9 + 10  # not base + 10, which left him 1 min
    assert out["extra_today_minutes"] == base + 9 + 10 - base


def test_time_for_one_app_opens_only_that_app():
    from gateway.state import store
    policy.block({"package": "com.linkedin.android"})
    assert policy.allow_for({"package": "com.linkedin.android", "minutes": 10})["ok"] is False  # no reason
    out = policy.allow_for({"package": "com.linkedin.android", "minutes": 10, "reason": "HR chat"})
    assert out["ok"] is True and out["open"] == ["com.linkedin.android"]
    p = policy.get()
    assert "com.linkedin.android" not in p["blocked_apps"] and "com.examplesocial" in p["blocked_apps"]
    assert policy.today()["daily_quota_seconds"] == p["daily_quota_seconds"]  # the shared cap is untouched
    [job] = [r for r in store().get("reminders", []) if r.get("action")]
    assert job["action"] == {"tool": "policy.block", "args": {"package": "com.linkedin.android"}}


def test_exception_starts_when_the_phone_collects_it(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(policy.time, "time", lambda: clock[0])
    assert policy.grant_exception({"minutes": 20})["ok"] is False  # no reason, no time
    assert policy.grant_exception({"minutes": 600, "reason": "x"})["ok"] is False
    assert policy.grant_exception({"minutes": 2, "reason": "talking to Dipesh"})["ok"] is True
    assert policy.exception_until() == 0  # granted, not yet delivered

    clock[0] += 90  # he takes a minute and a half to reopen the app
    body = client.post("/phone/event", json={"kind": "blocked"}, headers=TOKEN).json()
    assert body["exception_until"] == clock[0] + 120  # the full 2 minutes, from now
    assert body["daily_quota_seconds"] == policy.get()["daily_quota_seconds"]


def test_an_uncollected_exception_lapses(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(policy.time, "time", lambda: clock[0])
    policy.grant_exception({"minutes": 5, "reason": "replying to a friend"})
    clock[0] += policy.DELIVERY_WINDOW_SECONDS + 1
    assert policy.deliver_exception() == 0


def test_time_left_is_computed_not_remembered():
    from gateway import tools
    import asyncio
    client.post("/phone/event", json=CHECKIN, headers=TOKEN)
    out = asyncio.run(tools.run_tool("usage.today", {}))
    limit = policy.get()["daily_quota_seconds"] // 60
    assert out["used_minutes"] == 60 and out["limit_minutes"] == limit
    assert out["minutes_left"] == max(0, limit - 60)
    assert out["per_app_minutes"]["youtube.com"] == 18


def test_game_grants_are_remembered_on_the_pi(monkeypatch):
    from gateway import tools
    import asyncio

    async def pc_ok(method, path, payload):
        return {"ok": True}

    monkeypatch.setattr(tools.windows_agent, "call", pc_ok)
    asyncio.run(tools.run_tool("pc.cheat_day", {"reason": "friend's birthday LAN", "hours": 7}))
    asyncio.run(tools.run_tool("pc.request_extension", {"minutes": 30, "reason": "ranked match"}))
    history = asyncio.run(tools.run_tool("pc.history", {}))
    assert [c["reason"] for c in history["cheat_days"]] == ["friend's birthday LAN"]
    assert history["extensions"][0]["minutes"] == 30


def test_web_search_fails_soft_without_a_key(monkeypatch):
    from gateway import tools
    import asyncio
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert asyncio.run(tools.run_tool("web.search", {"query": "tiramisu"}))["ok"] is False
    assert asyncio.run(tools.run_tool("web.search", {}))["error"] == "need a query"


def test_debug_lock_reaches_the_phone_and_polls_arent_logged():
    from gateway.state import store
    assert policy.set_debug_lock({"on": "yes"})["ok"] is False
    assert policy.set_debug_lock({"on": True})["ok"] is True
    body = client.post("/phone/event", json={"kind": "poll"}, headers=TOKEN).json()
    assert body["lock_debugging"] is True
    assert store().recent_events("phone", 10) == []


def test_extra_minutes_raise_todays_limit_only(monkeypatch):
    base = policy.get()["daily_quota_seconds"]
    assert policy.extend_today({"minutes": 10})["ok"] is False  # no reason, no time
    out = policy.extend_today({"minutes": 10, "reason": "finishing a work video"})
    assert out["ok"] is True and out["limit_today_minutes"] == base // 60 + 10
    assert policy.get()["daily_quota_seconds"] == base  # the base never moves
    body = client.post("/phone/event", json={"kind": "blocked"}, headers=TOKEN).json()
    assert body["daily_quota_seconds"] == base + 600
    assert client.get("/policy", headers=TOKEN).json()["policy"]["daily_quota_seconds"] == base + 600
    assert policy.extend_today({"minutes": 60, "reason": "x"})["ok"] is True
    assert policy.extend_today({"minutes": 60, "reason": "y"})["ok"] is False  # 120/day cap
    monkeypatch.setattr(policy, "_date", lambda: "2099-01-01")  # midnight passes
    assert policy.today()["daily_quota_seconds"] == base


def test_limits_today_with_no_args_just_reads():
    out = policy.limits_today({})
    assert out["ok"] is True and out["limit_today_minutes"] == policy.today()["daily_quota_seconds"] // 60
    assert policy.limits_today({"total_minutes": 60})["ok"] is False  # a change still needs his reason
