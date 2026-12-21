"""Noticing that Mimir is broken.

The hard part is not detection, it is not becoming noise. An alert that repeats
every two minutes while the PC is off trains you to ignore the channel that was
supposed to tell you something was wrong -- so most of these test restraint.
"""

import asyncio

import pytest

from gateway import health
from gateway.phone_hub import hub
from gateway.state import store


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "h.db")))
    yield


@pytest.fixture
def pushed(monkeypatch):
    sent = []

    async def fake_push(msg):
        sent.append(msg)
        return 1

    monkeypatch.setattr(hub, "push", fake_push)
    return sent


def test_a_single_blip_is_not_worth_mentioning(pushed):
    """One miss is usually a restart or a wifi hiccup."""
    run(health.check_once({"brain": False, "phone": True}))
    assert pushed == []


def test_it_speaks_only_after_repeated_failures(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING - 1):
        run(health.check_once({"brain": False, "phone": True}))
    assert pushed == []
    out = run(health.check_once({"brain": False, "phone": True}))
    assert len(pushed) == 1
    assert out[0]["state"] == "down"
    assert "brain" in pushed[0]["text"].lower()


def test_it_does_not_repeat_itself_while_still_broken(pushed):
    for _ in range(20):
        run(health.check_once({"brain": False, "phone": True}))
    assert len(pushed) == 1, "one alert per outage, not one per check"


def test_recovery_is_announced(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": False, "phone": True}))
    run(health.check_once({"brain": True, "phone": True}))
    assert len(pushed) == 2
    assert "back" in pushed[1]["text"].lower()


def test_recovery_is_silent_if_nothing_was_ever_announced(pushed):
    """A blip that healed before crossing the threshold is not news."""
    run(health.check_once({"brain": False, "phone": True}))
    run(health.check_once({"brain": True, "phone": True}))
    assert pushed == []


def test_a_second_outage_alerts_again(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": False, "phone": True}))
    run(health.check_once({"brain": True, "phone": True}))
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": False, "phone": True}))
    downs = [m for m in pushed if "down" in m["text"].lower() or "can't think" in m["text"]]
    assert len(downs) == 2, "the counter must reset on recovery"


def test_components_are_tracked_independently(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": False, "phone": False}))
    assert len(pushed) == 2
    sources = {m["source"] for m in pushed}
    assert sources == {"health"}


def test_everything_healthy_says_nothing(pushed):
    for _ in range(5):
        run(health.check_once({"brain": True, "phone": True}))
    assert pushed == []


# ---- accessibility: the component that silently takes everything with it ----

def test_a_dead_accessibility_service_is_announced(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": True, "phone": True, "accessibility": False}))
    assert len(pushed) == 1
    text = pushed[0]["text"].lower()
    assert "nothing is being" in text and "blocked" in text
    assert "toggle" in text, "must say how to fix it, not just that it broke"


def test_an_unreachable_phone_does_not_imply_dead_accessibility(monkeypatch, pushed):
    """probe() omits accessibility when it cannot be checked. Reporting it as
    broken would raise a second false alarm on every phone disconnect."""
    monkeypatch.setattr(type(hub), "connection_count", property(lambda self: 0))
    state = run(health.probe())
    assert "accessibility" not in state


def test_accessibility_recovery_is_announced(pushed):
    for _ in range(health.FAILURES_BEFORE_ALERTING):
        run(health.check_once({"brain": True, "phone": True, "accessibility": False}))
    run(health.check_once({"brain": True, "phone": True, "accessibility": True}))
    assert "back" in pushed[-1]["text"].lower()
