"""The Stop hook sends Mimir back when its last real-world action went unchecked."""

import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("verify_hook", Path(__file__).parents[2] / "brain" / "verify_hook.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def line(kind, *parts, text=None):
    if text is not None:
        return json.dumps({"type": kind, "message": {"content": text}})
    return json.dumps({"type": kind, "message": {"content": list(parts)}})


def call(name, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


def result(content):
    return {"type": "tool_result", "content": content}


def test_tap_then_reply_is_sent_back():
    t = [line("user", text="play on the soundbar"),
         line("assistant", call("mcp__mimir__phone", tool="tap_match")), line("user", result("{\"ok\":true}"))]
    assert hook.unverified(t) == "mcp__mimir__phone:tap_match"


def test_tap_then_look_is_fine():
    t = [line("user", text="x"), line("assistant", call("mcp__mimir__phone", tool="tap_match")),
         line("assistant", call("mcp__mimir__phone", tool="describe_screen"))]
    assert hook.unverified(t) is None


def test_a_self_verifying_result_counts():
    t = [line("user", text="x"), line("assistant", call("mcp__mimir__spotify", action="play")),
         line("user", result("{\"ok\":true,\"verified\":{\"device\":\"TV1\"}}"))]
    assert hook.unverified(t) is None


def test_only_this_turn_counts():
    t = [line("assistant", call("mcp__mimir__tv", action="power_off")), line("user", text="what's the weather")]
    assert hook.unverified(t) is None


def _job(*tools):
    return [line("user", text="play it on the soundbar")] + [line("assistant", call("mcp__mimir__phone", tool=t)) for t in tools]


def test_a_multi_step_device_job_gets_a_routine_offer():
    assert hook.worth_saving(_job("shizuku.shell", "shizuku.shell", "tap_match", "wait", "shizuku.shell"))


def test_no_offer_after_a_routine_or_for_a_small_job():
    assert not hook.worth_saving(_job("macro.run", "tap_match", "shizuku.shell", "shizuku.shell"))
    assert not hook.worth_saving(_job("status", "tap_text", "describe_screen"))


def test_a_read_after_a_verified_action_keeps_it_verified():
    # 2026-11-10: tv power_off verified itself, then calendar calls; the hook sent it back anyway
    t = [line("user", text="tv off and add an event"), line("assistant", call("mcp__mimir__tv", action="power_off")),
         line("user", result("{\"ok\":true,\"verified\":true}")),
         line("assistant", call("mcp__mimir__mimir", tool="calendar.add"))]
    assert hook.unverified(t) is None
