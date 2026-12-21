"""Mimir speaking first.

Most of these test SILENCE. An assistant that chatters gets muted, and a muted
assistant is worse than none -- the one message that mattered goes unread with
the rest. The restraint is the feature, so it is what gets pinned.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from gateway import proactive
from gateway.phone_hub import hub
from gateway.state import store


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "t.db")))
    yield


def _note(who, classification="show_inside_mimir", package="com.whatsapp"):
    store().log_event("notification", {
        "package": package, "title": who, "text": "hi",
        "classification": classification,
    })


@pytest.fixture
def connected(monkeypatch):
    pushed = []

    async def fake_push(msg):
        pushed.append(msg)
        return 1

    monkeypatch.setattr(hub, "push", fake_push)
    monkeypatch.setattr(type(hub), "connection_count", property(lambda self: 1))
    return pushed


# ---- silence, which is most of the job ----------------------------------

def test_says_nothing_when_nothing_happened(connected):
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is False
    assert out["reason"] == "nothing worth saying"
    assert connected == []


def test_says_nothing_during_quiet_hours(connected):
    _note("Dipesh")
    out = run(proactive.maybe_speak(local_hour=3))
    assert out["spoke"] is False
    assert out["reason"] == "quiet hours"
    assert connected == []


def test_says_nothing_when_the_phone_is_not_connected(monkeypatch):
    _note("Dipesh")
    monkeypatch.setattr(type(hub), "connection_count", property(lambda self: 0))
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is False
    assert out["reason"] == "phone not connected"


def test_does_not_nudge_twice_in_quick_succession(connected):
    _note("Dipesh")
    assert run(proactive.maybe_speak(local_hour=14))["spoke"] is True
    _note("Mum")
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is False
    assert "too soon" in out["reason"]
    assert len(connected) == 1


def test_ignored_and_unlocking_notifications_are_not_repeated(connected):
    # Ignored ones were noise; unlocking ones already interrupted at the time.
    _note("ExampleSocial", classification="ignore", package="com.examplesocial")
    _note("Mum", classification="temporary_unlock", package="com.samsung.android.dialer")
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is False
    assert out["reason"] == "nothing worth saying"


def test_a_silent_pass_does_not_consume_the_watermark(connected):
    """Nothing was said, so nothing should be marked as seen -- otherwise a
    quiet-hours pass would swallow the messages it declined to mention."""
    _note("Dipesh")
    run(proactive.maybe_speak(local_hour=3))          # quiet hours
    out = run(proactive.maybe_speak(local_hour=14))   # later, awake
    assert out["spoke"] is True
    assert "Dipesh" in out["text"]


# ---- and when it does speak ---------------------------------------------

def test_one_person(connected):
    _note("Dipesh")
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is True
    assert out["text"] == "Dipesh got in touch."
    assert connected[0]["type"] == "nudge"


def test_repeat_messages_from_one_person_are_one_person(connected):
    for _ in range(4):
        _note("Dipesh")
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["text"] == "Dipesh got in touch."


def test_several_people_are_summarised_not_listed_endlessly(connected):
    for who in ["Dipesh", "Mum", "Vishu", "Kunal", "Shreyas"]:
        _note(who)
    out = run(proactive.maybe_speak(local_hour=14))
    assert "others got in touch" in out["text"]
    assert len(out["text"]) < 80


def test_already_mentioned_people_are_not_mentioned_again(connected, monkeypatch):
    _note("Dipesh")
    assert run(proactive.maybe_speak(local_hour=14))["spoke"] is True
    # Move past the gap; nothing new has arrived since.
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    store().put("proactive_last_nudge_at", past)
    out = run(proactive.maybe_speak(local_hour=14))
    assert out["spoke"] is False
    assert out["reason"] == "nothing worth saying"


# ---- the quiet-hours window itself --------------------------------------

def test_quiet_hours_wrap_past_midnight():
    assert proactive.in_quiet_hours(2) is True
    assert proactive.in_quiet_hours(8) is True
    assert proactive.in_quiet_hours(14) is False
    assert proactive.in_quiet_hours(23) is False


def test_compose_returns_nothing_for_nothing():
    assert proactive.compose([]) is None
