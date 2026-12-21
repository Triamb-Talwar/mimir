"""Night lock: off until set, active across midnight, TV kept off, games
blocked, one message if he fights it, skipping takes a reason, and setting the
hours needs his tap."""

import asyncio
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from gateway import app as app_mod
from gateway import discord_bot, night, policy, tools, tv
from gateway.config import settings
from gateway.state import store


@pytest.fixture
def home(tmp_path, monkeypatch):
    import gateway.state as state_mod
    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    tv_on, sent, ran = [True], [], []

    async def state():
        return "on" if tv_on[0] else "standby"

    async def cmd(args):
        tv_on[0] = False
        return {"ok": True}

    async def dm(text):
        sent.append(text)
        return True

    async def tool(name, args):
        ran.append(name)
        return {"ok": True}

    monkeypatch.setattr(tv, "_state", state)
    monkeypatch.setattr(tv, "command", cmd)
    monkeypatch.setattr(discord_bot, "send_auto", dm)
    monkeypatch.setattr(tools, "run_tool", tool)
    return tv_on, sent, ran


def at(h, m=0, day=10):
    return datetime(2026, 11, day, h, m)


def test_off_until_set(home):
    assert night.active(at(23)) is False


def test_lights_out_then_kept_off(home):
    tv_on, sent, ran = home
    policy.config_set({"key": "night_start_hour", "value": 23})
    policy.config_set({"key": "night_end_hour", "value": 6})
    assert night.active(at(23)) and night.active(at(2)) and not night.active(at(7))
    asyncio.run(night.tick(at(23, 1)))
    assert tv_on == [False] and "Lights out" in sent[0] and "pc.block" in ran
    tv_on[0] = True  # he turns it back on
    asyncio.run(night.tick(at(23, 2)))
    asyncio.run(night.tick(at(23, 3)))
    assert tv_on == [False] and len(sent) == 2 and "turned it off again" in sent[1]
    tv_on[0] = True
    asyncio.run(night.tick(at(1, 7, day=11)))  # after midnight: same night, no new lights-out
    assert len(sent) == 2


def test_skipping_takes_a_reason(home):
    policy.config_set({"key": "night_start_hour", "value": 23})
    assert night.skip({})["ok"] is False
    assert night.skip({"reason": "India match goes to a super over"})["ok"]
    assert night.status({})["skipped_night_of"]  # recorded; which evening depends on the clock


def test_setting_the_hours_needs_his_tap(home, monkeypatch):
    asked = []

    async def approval(request_id, title, detail, wait):
        text = f"{title}\n{detail}"
        asked.append(text)
        return "deny"

    monkeypatch.setattr(app_mod.approvals, "ask", approval)
    monkeypatch.setattr(settings, "brain_token", "b")
    out = TestClient(app_mod.app).post("/tools/config/set", json={"key": "night_start_hour", "value": -1},
                                       headers={"X-Mimir-Token": "b"}).json()
    assert out["ok"] is False and len(asked) == 1
