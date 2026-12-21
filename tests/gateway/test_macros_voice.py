"""Macros replay saved steps and count failures, and can't smuggle a wall;
voice notes fall back to the cloud only when the PC can't transcribe."""

import asyncio

import pytest

from gateway import tools, voice
from gateway.config import settings


@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    import gateway.state as state_mod
    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))


def run(name, args):
    return asyncio.run(tools.run_tool(name, args))


def test_a_saved_macro_replays_and_counts():
    assert run("macro.save", {"name": "Check usage", "steps": [{"tool": "usage.today", "args": {}}],
                              "note": "how much scroll is left"})["ok"]
    assert run("macro.run", {"name": "check usage"})["ok"] is True
    listed = run("macro.list", {})["macros"]["check usage"]
    assert listed == {"note": "how much scroll is left", "steps": [{"tool": "usage.today", "args": {}}], "runs": 1, "fails": 0}


def test_a_failing_step_stops_the_replay_and_says_what_to_do():
    run("macro.save", {"name": "bad", "steps": [{"tool": "no.such_tool", "args": {}},
                                                {"tool": "usage.today", "args": {}}]})
    out = run("macro.run", {"name": "bad"})
    assert out["ok"] is False and out["failed_step"] == 1 and "update the routine" in out["note"]
    assert run("macro.list", {})["macros"]["bad"]["fails"] == 1


def test_a_macro_cant_hold_a_wall():
    for step in ({"tool": "policy.unblock", "args": {"package": "com.examplesocial"}},
                 {"tool": "operator.run_steps", "args": {}}):
        assert run("macro.save", {"name": "x", "steps": [step]})["ok"] is False


def test_voice_falls_back_to_the_cloud_only_when_the_pc_cant(monkeypatch):
    async def pc_off(*a, **k):
        return None

    async def cloud(audio):
        return "give me 20 minutes"

    monkeypatch.setattr(voice.pc_link, "call", pc_off)
    monkeypatch.setattr(settings, "voice_url", "")
    monkeypatch.setattr(voice, "_cloud_hear", cloud)
    assert asyncio.run(voice.hear(b"ogg")) == "give me 20 minutes"

    async def pc_heard(*a, **k):
        return {"status": 200, "json": {"text": "from the PC"}}

    monkeypatch.setattr(voice.pc_link, "call", pc_heard)
    assert asyncio.run(voice.hear(b"ogg")) == "from the PC"


def test_tap_match_taps_the_exact_name_not_a_lookalike(monkeypatch):
    tapped = []

    async def screen(name, args):
        if name == "phone.describe_screen":
            return {"ok": True, "elements": [{"id": "e1", "label": "‎TRIAMB‎, Device settings"},
                                             {"id": "e2", "label": "soundbar"},
                                             {"id": "e3", "label": "Triamb, Device settings"}]}
        return {"ok": True}

    async def tap(args):
        tapped.append(args["id"])
        return {"ok": True}

    monkeypatch.setattr(tools, "run_tool", screen)
    monkeypatch.setattr(tools, "_tap_element", tap)
    out = asyncio.run(tools._tap_match({"text": "Triamb"}))
    assert out["ok"] and tapped == ["e3"]  # his bar, not TRIAMB or the friend's soundbar
    assert "macro.save" in tools.NEEDS_TAP  # a new routine needs his tap


def test_tap_match_in_row_taps_the_nameless_row_not_the_gear(monkeypatch):
    tapped = []

    async def screen(name, args):
        return {"ok": True, "elements": [
            {"id": "e4", "label": "android.widget.LinearLayout", "bounds": {"center_x": 400, "center_y": 900}},
            {"id": "e5", "label": "Triamb, Device settings", "bounds": {"center_x": 990, "center_y": 905}},
            {"id": "e6", "label": "android.widget.LinearLayout", "bounds": {"center_x": 400, "center_y": 1100}}]}

    async def tap(args):
        tapped.append(args["id"])
        return {"ok": True}

    monkeypatch.setattr(tools, "run_tool", screen)
    monkeypatch.setattr(tools, "_tap_element", tap)
    asyncio.run(tools._tap_match({"text": "Triamb", "in_row": True}))
    asyncio.run(tools._tap_match({"text": "Triamb"}))
    assert tapped == ["e4", "e5"]  # the row (connects) vs the gear (opens its settings)
