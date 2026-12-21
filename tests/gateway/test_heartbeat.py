"""The heartbeat's job is restraint: quiet hours, no signals, and repeats all
mean the brain is never woken."""

import asyncio
from datetime import datetime, timedelta

import pytest

from gateway import calendar_api, discord_bot, heartbeat, policy, tools
from gateway.state import store


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "t.db")))
    monkeypatch.setattr(calendar_api, "TOKEN_PATH", str(tmp_path / "absent.json"))
    calendar_api._access.update({"token": None, "expires_at": 0.0})
    spoken = []

    async def fake(event):
        spoken.append(event)
        return True

    async def plenty(name, args):
        return {"ok": True, "minutes_left": 120}

    monkeypatch.setattr(discord_bot, "send_auto", fake)
    monkeypatch.setattr(tools, "run_tool", plenty)
    # Midday, whatever the clock says, so the default 1-9 quiet window is off.
    monkeypatch.setattr(policy, "get", lambda: {"quiet_start_hour": 1, "quiet_end_hour": 2})
    yield spoken


def _iso(minutes):
    return (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat()


def test_nothing_to_report_stays_silent(clean):
    assert run(heartbeat.tick()) is False and clean == []


def test_overdue_todo_speaks_once_then_not_again(clean, monkeypatch):
    monkeypatch.setattr(heartbeat.policy, "in_window", lambda *a: False)  # not his quiet hours, whenever it runs
    store().put("todos", [{"id": "a", "text": "call plumber", "done": False, "due": _iso(-30)},
                          {"id": "b", "text": "later", "done": False, "due": _iso(600)},
                          {"id": "c", "text": "finished", "done": True, "due": _iso(-30)}])
    assert run(heartbeat.tick()) is True
    assert "call plumber" in clean[0] and "later" not in clean[0] and "finished" not in clean[0]
    assert run(heartbeat.tick()) is False and len(clean) == 1


def test_raised_signal_expires_after_three_hours():
    sig = [("k", "x")]
    assert heartbeat.fresh_only(sig, now=1000) == sig
    assert heartbeat.fresh_only(sig, now=1000 + 3600) == []
    assert heartbeat.fresh_only(sig, now=1000 + 3 * 3600 + 1) == sig


def test_quiet_hours_suppress(clean, monkeypatch):
    store().put("todos", [{"id": "a", "text": "t", "due": _iso(-30)}])
    h = datetime.now().hour
    monkeypatch.setattr(policy, "get",
                        lambda: {"quiet_start_hour": h, "quiet_end_hour": (h + 1) % 24})
    assert run(heartbeat.tick()) is False and clean == []


def test_limit_nearly_used_is_a_signal(monkeypatch):
    async def low(name, args):
        return {"ok": True, "minutes_left": 5}
    monkeypatch.setattr(tools, "run_tool", low)
    assert any(k == "limit" for k, _ in run(heartbeat.gather()))


def test_reminders_are_not_a_heartbeat_signal():
    store().put("reminders", [{"id": "r", "text": "x", "when": _iso(10), "fire_at": _iso(10)}])
    assert run(heartbeat.gather()) == []


def test_running_game_after_11pm_is_a_signal_but_not_before(monkeypatch):
    async def game(name, args):
        return {"ok": True, "running_games": ["game.exe"], "minutes_left": 120} if name == "pc.status" \
            else {"ok": True, "minutes_left": 120}
    monkeypatch.setattr(tools, "run_tool", game)
    late = datetime.now().astimezone().replace(hour=23, minute=30)
    assert any(k.startswith("pcgame") for k, _ in run(heartbeat.gather(late)))
    assert not any(k.startswith("pcgame") for k, _ in run(heartbeat.gather(late.replace(hour=20))))


def test_morning_brief_sends_once_a_day_and_respects_off(clean, monkeypatch):
    store().put("todos", [{"id": "a", "text": "file taxes", "done": False}])
    ten = datetime.now().astimezone().replace(hour=10, minute=0)
    assert run(heartbeat.brief(ten.replace(hour=8))) is False  # before brief_hour
    assert run(heartbeat.brief(ten)) is True and "file taxes" in clean[0]
    assert run(heartbeat.brief(ten)) is False and len(clean) == 1
    store().put("brief_sent", "")
    monkeypatch.setattr(policy, "get", lambda: {"brief_hour": -1, "quiet_start_hour": 1, "quiet_end_hour": 2})
    assert run(heartbeat.brief(ten)) is False
