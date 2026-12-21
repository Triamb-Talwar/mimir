"""Calendar reads.

Two things matter beyond "does it parse": that a calendar which cannot be read
never breaks a reply, and that all-day events are not described as happening at
midnight -- the kind of small wrongness that makes an assistant feel unreliable.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from gateway import calendar_api


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(calendar_api, "TOKEN_PATH", str(tmp_path / "absent.json"))
    calendar_api._access.update({"token": None, "expires_at": 0.0})
    yield


def test_an_unconnected_calendar_fails_softly_and_says_how_to_fix_it():
    out = run(calendar_api.today())
    assert out["ok"] is False
    assert out["connected"] is False
    assert "google_calendar_auth" in out["error"]


def test_is_connected_is_false_without_a_token_file():
    assert calendar_api.is_connected() is False


def test_a_token_file_without_a_refresh_token_does_not_count(tmp_path, monkeypatch):
    """An access token alone expires in an hour and cannot be renewed, so it is
    not a connection -- treating it as one means silent failure later."""
    import json
    path = tmp_path / "tok.json"
    path.write_text(json.dumps({"client_id": "x", "client_secret": "y"}), encoding="utf-8")
    monkeypatch.setattr(calendar_api, "TOKEN_PATH", str(path))
    assert calendar_api.is_connected() is False


def test_all_day_events_are_marked_rather_than_timed():
    described = calendar_api._describe({
        "summary": "Holiday",
        "start": {"date": "2026-09-05"},
        "end": {"date": "2026-09-06"},
    })
    assert described["all_day"] is True
    assert described["start"] == "2026-09-05"


def test_timed_events_keep_their_time():
    described = calendar_api._describe({
        "summary": "Standup",
        "start": {"dateTime": "2026-09-05T10:00:00+05:30"},
        "end": {"dateTime": "2026-09-05T10:15:00+05:30"},
    })
    assert described["all_day"] is False
    assert described["start"].startswith("2026-09-05T10:00")


def test_an_event_without_a_title_still_reads_sensibly():
    assert calendar_api._describe({"start": {}, "end": {}})["summary"] == "(no title)"


def test_upcoming_hours_is_clamped_to_something_sane(monkeypatch):
    seen = {}

    async def fake(start, end, limit=20):
        seen["span"] = end - start
        return {"ok": True, "events": []}

    monkeypatch.setattr(calendar_api, "events_between", fake)
    run(calendar_api.upcoming({"hours": 99999}))
    assert seen["span"] <= timedelta(days=14)
    run(calendar_api.upcoming({"hours": -5}))
    assert seen["span"] >= timedelta(hours=1)
    run(calendar_api.upcoming({"hours": "nonsense"}))
    assert seen["span"] == timedelta(hours=12)


def test_busy_now_ignores_all_day_events(monkeypatch):
    """Otherwise a public holiday reads as "he is in a meeting" all day."""
    now = datetime.now(timezone.utc).astimezone()

    async def fake(start, end, limit=20):
        return {"ok": True, "events": [{
            "summary": "Holiday", "all_day": True,
            "start": now.date().isoformat(), "end": now.date().isoformat(),
        }]}

    monkeypatch.setattr(calendar_api, "events_between", fake)
    assert run(calendar_api.busy_now())["busy"] is False


def test_busy_now_finds_a_meeting_in_progress(monkeypatch):
    now = datetime.now(timezone.utc).astimezone()

    async def fake(start, end, limit=20):
        return {"ok": True, "events": [{
            "summary": "Standup", "all_day": False,
            "start": (now - timedelta(minutes=5)).isoformat(),
            "end": (now + timedelta(minutes=10)).isoformat(),
        }]}

    monkeypatch.setattr(calendar_api, "events_between", fake)
    out = run(calendar_api.busy_now())
    assert out["busy"] is True
    assert out["event"]["summary"] == "Standup"
