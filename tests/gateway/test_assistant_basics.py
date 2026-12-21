"""Reminders that fire, limits.today, config.set, overnight lockdown, vision,
quiet hours, watchdog, backup, and "never reply with silence"."""

import asyncio
import contextlib
import io
import socket
import tarfile
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gateway import app as app_mod, discord_bot, health, policy, scheduler, vision
from gateway.config import settings
from gateway.state import store

client = TestClient(app_mod.app)
TOKEN = {"X-Mimir-Token": settings.shared_token}
run = asyncio.run


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    import gateway.state as state_mod

    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))


def _in(minutes):
    return (scheduler._now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")


def _due_now():
    """Add a reminder, then move its time into the past."""
    rid = scheduler.add("bins", _in(5))["id"]
    items = store().get("reminders")
    items[0]["fire_at"] = (scheduler._now() - timedelta(seconds=10)).isoformat()
    store().put("reminders", items)
    return rid


# ---- scheduler -----------------------------------------------------------

def test_reminder_returns_proof_and_rejects_the_past():
    out = scheduler.add("call the plumber", _in(135))
    assert out["ok"] and out["in"] in ("2h 14m", "2h 15m") and out["fires_at"]
    bad = scheduler.add("x", "2020-01-01T09:00")
    assert not bad["ok"] and "It is now" in bad["error"]
    assert not scheduler.add("x", "tonight")["ok"]
    assert [r["status"] for r in scheduler.listing()["reminders"]] == ["pending"]


def test_reminder_fires_once(monkeypatch):
    sent = []

    async def ok(text):
        sent.append(text)
        return True

    monkeypatch.setattr(discord_bot, "send_owner", ok)
    _due_now()
    assert run(scheduler.tick()) == 1 and run(scheduler.tick()) == 0
    assert sent == ["Reminder: bins"]
    assert store().get("reminders")[0]["status"] == "delivered"


def test_a_reminder_added_during_a_send_is_not_lost(monkeypatch):
    async def ok(text):
        scheduler.add("added mid-send", _in(60))  # e.g. Mimir handling a DM meanwhile
        return True

    monkeypatch.setattr(discord_bot, "send_owner", ok)
    _due_now()
    run(scheduler.tick())
    statuses = {r["text"]: r["status"] for r in store().get("reminders")}
    assert statuses == {"bins": "delivered", "added mid-send": "pending"}


def test_a_scheduled_action_runs_the_tool_once(monkeypatch):
    from gateway import tools
    ran, sent = [], []

    async def fake_tool(name, args):
        ran.append((name, args))
        return {"ok": True}

    async def ok(text):
        sent.append(text)
        return True

    monkeypatch.setattr(tools, "run_tool", fake_tool)
    monkeypatch.setattr(discord_bot, "send_owner", ok)
    monkeypatch.setattr(policy, "is_quiet", lambda: False)
    assert not scheduler.add("", _in(5), {"tool": "web.search"})["ok"]  # only state-changing tools
    rid = scheduler.add("night lock", _in(5), {"tool": "limits.today",
                                               "args": {"total_minutes": 60, "reason": "night"}})["id"]
    items = store().get("reminders")
    items[0]["fire_at"] = (scheduler._now() - timedelta(seconds=10)).isoformat()
    store().put("reminders", items)
    run(scheduler.tick())
    run(scheduler.tick())
    assert ran == [("limits.today", {"total_minutes": 60, "reason": "night"})]
    assert sent == ["Scheduled: night lock: done"] and rid


def test_reminder_retries_until_discord_takes_it(monkeypatch):
    results = iter([False, RuntimeError("down"), True])

    async def flaky(text):
        r = next(results)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(discord_bot, "send_owner", flaky)
    _due_now()
    assert [run(scheduler.tick()) for _ in range(3)] == [0, 0, 1]


def test_overdue_after_a_reboot_is_sent_as_late(monkeypatch):
    sent = []

    async def ok(text):
        sent.append(text)
        return True

    monkeypatch.setattr(discord_bot, "send_owner", ok)
    _due_now()
    items = store().get("reminders")
    items[0]["fire_at"] = (scheduler._now() - timedelta(hours=3)).isoformat()
    store().put("reminders", items)
    run(scheduler.tick())
    assert "late" in sent[0] and store().get("reminders")[0]["status"] == "late"


def test_old_free_text_reminders_become_unscheduled_and_never_fire(monkeypatch):
    async def boom(text):
        raise AssertionError("must not send")

    monkeypatch.setattr(discord_bot, "send_owner", boom)
    store().put("reminders", [{"id": "a", "text": "old", "when": "tonight"}])
    run(scheduler.tick())
    assert store().get("reminders")[0]["status"] == "unscheduled"


def test_cancel():
    rid = scheduler.add("x", _in(5))["id"]
    assert scheduler.cancel(rid)["ok"] and not scheduler.cancel(rid)["ok"]


# ---- policy --------------------------------------------------------------

def test_limits_today_sets_the_total_and_leaves_the_base_alone():
    base = policy.get()["daily_quota_seconds"] // 60
    assert not policy.limits_today({"total_minutes": 60})["ok"]  # needs a reason
    assert policy.limits_today({"total_minutes": 60, "reason": "x"})["limit_today_minutes"] == 60
    assert policy.today()["daily_quota_seconds"] == 3600
    assert policy.get()["daily_quota_seconds"] == base * 60
    assert not policy.limits_today({"total_minutes": base + 121, "reason": "x"})["ok"]
    assert not policy.limits_today({"total_minutes": -1, "reason": "x"})["ok"]
    assert policy.limits_today({"total_minutes": 0, "reason": "x"})["ok"]
    assert policy.today()["daily_quota_seconds"] == 0


def test_config_set_bounds():
    assert policy.config_set({"key": "checkin_minutes", "value": 45})["ok"]
    assert policy.get()["checkin_seconds"] == 2700
    for key, bad in [("checkin_minutes", 5), ("checkin_minutes", 241), ("quiet_start_hour", 24),
                     ("heartbeat_minutes", 5), ("brief_hour", -2), ("nope", 1), ("brief_hour", "x")]:
        assert not policy.config_set({"key": key, "value": bad})["ok"], (key, bad)
    assert policy.config_set({"key": "brief_hour", "value": -1})["ok"]
    assert policy.config_set({"key": "heartbeat_minutes", "value": 0})["ok"]
    assert policy.config_get({})["config"]["checkin_minutes"] == 45
    assert policy.get()["quiet_start_hour"] == 1 and policy.get()["quiet_end_hour"] == 9


def test_overnight_lockdown_and_empty_window():
    assert policy.in_window(22, 6, 23) and policy.in_window(22, 6, 3) and not policy.in_window(22, 6, 12)
    assert policy.in_window(6, 8, 7) and not policy.in_window(6, 8, 8)
    assert not policy.in_window(5, 5, 5)


def test_block_reason_prefers_the_phones_and_never_invents_study(monkeypatch):
    p = policy.get()
    monkeypatch.setattr(app_mod, "datetime", SimpleNamespace(now=lambda: SimpleNamespace(hour=12)))
    assert "study" in app_mod._block_reason(0, p, "study")
    assert "daily limit" in app_mod._block_reason(0, p, "quota")
    assert "lockdown" in app_mod._block_reason(0, p, "lockdown")
    assert app_mod._block_reason(0, p) == "the phone didn't say why"
    assert "daily limit" in app_mod._block_reason(10 ** 6, p)
    p.update(lockdown_start_hour=22, lockdown_end_hour=6)
    monkeypatch.setattr(app_mod, "datetime", SimpleNamespace(now=lambda: SimpleNamespace(hour=2)))
    assert "lockdown" in app_mod._block_reason(0, p)


def test_phone_event_reply_carries_all_the_policy():
    body = client.post("/phone/event", json={"kind": "poll"}, headers=TOKEN).json()
    p = policy.today()
    assert body["blocked_apps"] == p["blocked_apps"] and body["blocked_sites"] == p["blocked_sites"]
    assert (body["lockdown_start_hour"], body["lockdown_end_hour"]) == (6, 8)
    assert body["policy_version"] == p["version"]


# ---- quiet hours, watchdog, backup ---------------------------------------

def test_health_is_silent_in_quiet_hours(monkeypatch):
    sent = []

    async def dm(text):
        sent.append(text)

    monkeypatch.setattr(discord_bot, "send_owner", dm)
    monkeypatch.setattr(policy, "is_quiet", lambda hour=None: True)
    run(health._announce("brain down"))
    assert sent == []
    monkeypatch.setattr(policy, "is_quiet", lambda hour=None: False)
    run(health._announce("brain down"))
    assert sent == ["[Mimir health] brain down"]


def test_pet_writes_to_notify_socket(monkeypatch, tmp_path):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("no AF_UNIX here")
    path = str(tmp_path / "notify")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(path)
    srv.settimeout(1)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    health._pet()
    assert srv.recv(64) == b"WATCHDOG=1"
    monkeypatch.delenv("NOTIFY_SOCKET")
    health._pet()  # no-op, no error


def test_watchdog_stops_petting_and_dms_once_after_three_failures(monkeypatch):
    pets, dms, calls = [], [], []
    monkeypatch.setattr(health, "_pet", lambda: pets.append(1))
    monkeypatch.setattr(health, "WATCHDOG_SECONDS", 0)

    async def dm(text):
        dms.append(text)

    monkeypatch.setattr(discord_bot, "send_owner", dm)

    def get(_k):
        calls.append(1)
        if len(calls) > 1:
            raise OSError("disk gone")

    monkeypatch.setattr(health.store(), "get", get)

    async def go():
        task = asyncio.create_task(health.watchdog())
        await asyncio.sleep(0.2)
        task.cancel()

    run(go())
    assert len(pets) == 1 and len(dms) == 1 and "disk gone" in dms[0]


def test_backup_is_token_checked_and_holds_the_db():
    store().put("k", 1)
    assert client.get("/pc/backup").status_code == 401
    r = client.get("/pc/backup", headers=TOKEN)
    assert r.headers["content-type"] == "application/gzip"
    with tarfile.open(fileobj=io.BytesIO(r.content)) as tar:
        assert "mimir.db" in tar.getnames()


# ---- vision --------------------------------------------------------------

def test_vision_calls_openrouter(monkeypatch):
    seen = {}

    class Resp:
        def raise_for_status(self): ...
        def json(self): return {"choices": [{"message": {"content": " a cat "}}]}

    class Client:
        def __init__(self, **kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): ...
        async def post(self, url, headers, json):
            seen.update(url=url, headers=headers, json=json)
            return Resp()

    monkeypatch.setattr(vision.httpx, "AsyncClient", Client)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("MIMIR_VISION_MODEL", raising=False)
    with pytest.raises(RuntimeError):
        run(vision.describe("data:image/jpeg;base64,AA", "what"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert run(vision.describe("data:image/jpeg;base64,AA", "what is it")) == "a cat"
    assert seen["json"]["model"] == "google/gemini-2.5-flash"
    assert seen["headers"]["Authorization"] == "Bearer k"
    assert seen["json"]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:")


def test_phone_look_describes_the_screenshot(monkeypatch):
    from gateway import tools

    async def shot(name, args, confirmed=False):
        assert name == "phone.screenshot"
        return {"ok": True, "jpeg_b64": "AAAA"}

    async def fake(image, question):
        assert image == "data:image/jpeg;base64,AAAA" and question == "which app"
        return "ExampleSocial"

    monkeypatch.setattr(tools.hub, "call_phone_tool", shot)
    monkeypatch.setattr(tools.vision, "describe", fake)
    assert run(tools.run_tool("phone.look", {"question": "which app"})) == {"ok": True, "description": "ExampleSocial"}


# ---- discord: never silent -----------------------------------------------

def test_an_unexpected_failure_still_gets_a_reply(monkeypatch):
    sent = []

    async def send(text, file=None):
        sent.append(text)

    async def boom(message, owner_id):
        raise RuntimeError("database is locked\nsecond line")

    monkeypatch.setattr(discord_bot, "handle", boom)
    bot = discord_bot.MimirBot.__new__(discord_bot.MimirBot)
    bot.owner_id = 42
    channel = SimpleNamespace(send=send, typing=contextlib.nullcontext)
    mine = SimpleNamespace(author=SimpleNamespace(id=42), guild=None, channel=channel)
    stranger = SimpleNamespace(author=SimpleNamespace(id=7), guild=None, channel=channel)
    run(bot.on_message(mine))
    run(bot.on_message(stranger))
    assert sent == ["I'm having trouble: database is locked"]
