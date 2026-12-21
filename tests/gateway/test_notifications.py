"""Notification triage.

The bar for interrupting is deliberately high. This whole system exists to
reduce phone use, so a classifier that surfaces generously defeats it -- these
tests pin the strictness as much as the behaviour.
"""

import pytest

from gateway import notifications


def ev(package, title="", text="", sub=""):
    return {"package": package, "title": title, "text": text, "subText": sub}


# ---- the point of the whole thing ---------------------------------------

def test_blocked_apps_are_never_surfaced():
    for pkg in ["com.examplesocial", "com.google.android.youtube",
                "com.reddit.frontpage", "com.zhiliaoapp.musically"]:
        assert notifications.classify(ev(pkg, "Someone", "tagged you"))["classification"] == "ignore"


def test_an_urgent_sounding_examplesocial_dm_is_still_examplesocial():
    """The bypass a naive keyword rule would open: noise is checked before
    keywords, so 'urgent' in a blocked app cannot buy an unlock."""
    out = notifications.classify(ev("com.examplesocial", "DM", "URGENT reply now!!"))
    assert out["classification"] == "ignore"


def test_unknown_apps_are_not_a_reason_to_interrupt():
    assert notifications.classify(ev("com.random.game", "Chest ready!"))["classification"] == "ignore"


def test_mimir_does_not_react_to_itself():
    out = notifications.classify(ev("com.triamb.mimir_app", "Mimir", "listening"))
    assert out["classification"] == "ignore"


def test_missing_package_is_ignored_not_crashed():
    assert notifications.classify({})["classification"] == "ignore"
    assert notifications.classify({"package": ""})["classification"] == "ignore"


# ---- worth knowing, not worth unlocking ---------------------------------

def test_a_person_messaging_is_readable_without_opening_the_app():
    out = notifications.classify(ev("com.whatsapp", "Dipesh", "you around?"))
    assert out["classification"] == "show_inside_mimir"
    assert "unlock_seconds" not in out


def test_ordinary_messages_do_not_unlock_the_phone():
    for text in ["lunch?", "sent the file", "haha", "call me later"]:
        out = notifications.classify(ev("com.whatsapp", "Someone", text))
        assert out["classification"] == "show_inside_mimir", text


# ---- the rare genuine interrupt -----------------------------------------

def test_an_incoming_call_unlocks():
    out = notifications.classify(ev("com.samsung.android.dialer", "Incoming call", "Mum"))
    assert out["classification"] == "temporary_unlock"
    assert out["unlock_seconds"] == notifications.UNLOCK_SECONDS


def test_a_person_saying_something_genuinely_urgent_unlocks():
    for text in ["URGENT call me", "dad is in hospital", "prod down", "sev 1 page"]:
        out = notifications.classify(ev("com.whatsapp", "Someone", text))
        assert out["classification"] == "temporary_unlock", text


def test_urgent_matching_is_whole_word():
    """'burgundy' contains 'urgent' as a substring; it must not unlock."""
    out = notifications.classify(ev("com.whatsapp", "Shop", "the burgundy one arrived"))
    assert out["classification"] == "show_inside_mimir"


def test_the_unlock_window_is_short_enough_to_answer_and_not_to_scroll():
    assert notifications.UNLOCK_SECONDS <= 600
