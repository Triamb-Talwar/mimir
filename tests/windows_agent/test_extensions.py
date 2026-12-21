"""The negotiable band, and proof the wall at the end of it holds.

These tests exist because the ceiling is the only part of this feature that
cannot be allowed to fail. Everything else is a conversation; this is the thing
that has to survive a determined person at 1am, and a persuaded agent.
"""

import importlib
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

# windows_agent imports psutil, which lives in that component's own venv rather
# than the repo environment. Nothing here touches a process -- this is pure
# quota arithmetic -- so a stub keeps these runnable anywhere, including CI.
if "psutil" not in sys.modules:
    _stub = types.ModuleType("psutil")
    _stub.process_iter = lambda *a, **k: iter(())

    class _NoSuchProcess(Exception):
        pass

    class _AccessDenied(Exception):
        pass

    _stub.NoSuchProcess = _NoSuchProcess
    _stub.AccessDenied = _AccessDenied
    sys.modules["psutil"] = _stub


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("MIMIR_PC_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setenv("MIMIR_PC_DAILY_QUOTA_SECONDS", "7200")     # 2h base
    monkeypatch.setenv("MIMIR_PC_HARD_CEILING_SECONDS", "14400")   # 4h wall
    monkeypatch.setenv("MIMIR_PC_MAX_EXTENSION_SECONDS", "2700")   # 45m each
    monkeypatch.setenv("MIMIR_PC_MAX_EXTENSIONS_PER_DAY", "3")
    import windows_agent.agent as mod
    return importlib.reload(mod)


def _fresh(agent, used_seconds=0):
    state = agent.load_state()
    state["used_seconds"] = used_seconds
    return state


def test_a_reasonable_ask_is_granted(agent):
    state = _fresh(agent, used_seconds=7200)
    out = agent.grant_extension(state, 45, "long weekend, deploy running, work done")
    assert out["ok"] is True
    assert out["granted_minutes"] == 45
    assert agent.effective_quota(state) == 7200 + 2700


def test_extensions_raise_the_allowance_and_never_rewind_the_clock(agent):
    """The old /games/grace rewound used_seconds, which made any ceiling
    unenforceable. Time played must stay truthful."""
    state = _fresh(agent, used_seconds=7200)
    agent.grant_extension(state, 45, "reason")
    assert state["used_seconds"] == 7200, "time actually played must not be rewritten"
    assert state["granted_seconds"] == 2700


def test_a_single_ask_is_capped(agent):
    state = _fresh(agent, used_seconds=7200)
    out = agent.grant_extension(state, 600, "just give me the whole evening")
    assert out["ok"] is True
    assert out["granted_minutes"] == 45, "one ask cannot buy the night"
    assert out["clamped"] is True


def test_the_hard_ceiling_cannot_be_reached_by_repeated_asking(agent):
    """Three 45-minute grants on top of a 2h base is 4h15m of allowance, but the
    ceiling is 4h -- so the total granted must stop exactly at the wall."""
    state = _fresh(agent, used_seconds=7200)
    for i in range(3):
        agent.grant_extension(state, 45, f"reason {i}")
    assert agent.effective_quota(state) == 14400, "allowance must stop at the ceiling"


def test_asking_a_fourth_time_is_refused_with_a_reason(agent):
    state = _fresh(agent, used_seconds=7200)
    for i in range(3):
        assert agent.grant_extension(state, 20, f"reason {i}")["ok"] is True
    out = agent.grant_extension(state, 20, "one more, genuinely the last")
    assert out["ok"] is False
    assert "limit" in out["reason_refused"]


def test_at_the_ceiling_nothing_is_granted_at_all(agent):
    state = _fresh(agent, used_seconds=14400)
    out = agent.grant_extension(state, 15, "it is a holiday and I finished everything")
    assert out["ok"] is False
    assert "only a cheat day" in out["reason_refused"]
    assert out["granted_minutes"] == 0


def test_a_persuaded_agent_still_cannot_exceed_the_ceiling(agent):
    """The scenario this whole design exists for: assume the agent is fully
    talked around and grants everything it is asked for, repeatedly."""
    state = _fresh(agent, used_seconds=7200)
    for _ in range(50):
        agent.grant_extension(state, 600, "trust me")
    assert agent.effective_quota(state) <= 14400
    assert state["granted_seconds"] <= 14400 - 7200


def test_zero_and_negative_asks_are_rejected(agent):
    state = _fresh(agent, used_seconds=7200)
    assert agent.grant_extension(state, 0, "x")["ok"] is False
    assert agent.grant_extension(state, -60, "x")["ok"] is False


def test_a_grant_rearms_the_warning_cycle(agent):
    """Otherwise the watcher goes straight to closing at the new boundary
    without ever warning."""
    state = _fresh(agent, used_seconds=7200)
    state.update({"grace_used": True, "warned": True, "final_warned_at": 123})
    agent.grant_extension(state, 30, "reason")
    assert state["grace_used"] is False
    assert state["warned"] is False
    assert state["final_warned_at"] is None


def test_the_reason_is_recorded_so_patterns_are_visible(agent):
    state = _fresh(agent, used_seconds=7200)
    agent.grant_extension(state, 30, "work is done")
    agent.grant_extension(state, 30, "work is done")
    reasons = [e["reason"] for e in state["extensions"]]
    assert reasons == ["work is done", "work is done"]


# ---- open is not the same as playing ------------------------------------

def test_only_the_focused_game_counts(agent, monkeypatch):
    """CS2 left open in the background burned quota as fast as an actual match.
    A quota that charges for a game you are not playing feels arbitrary, and an
    arbitrary rule stops being respected."""
    games = [{"pid": 100, "name": "cs2.exe"}, {"pid": 200, "name": "valorant.exe"}]
    monkeypatch.setattr(agent, "foreground_pid", lambda: 100)
    assert agent.focused_games(games) == [games[0]]


def test_nothing_counts_when_the_game_is_not_in_front(agent, monkeypatch):
    games = [{"pid": 100, "name": "cs2.exe"}]
    monkeypatch.setattr(agent, "foreground_pid", lambda: 999)  # a browser, say
    assert agent.focused_games(games) == []


def test_unreadable_focus_fails_CLOSED_and_still_counts(agent, monkeypatch):
    """Failing open would hand unlimited game time to anyone whose focus check
    errors, which is the wrong direction for a quota to fail in."""
    games = [{"pid": 100, "name": "cs2.exe"}]
    monkeypatch.setattr(agent, "foreground_pid", lambda: None)
    assert agent.focused_games(games) == games


def test_no_games_means_nothing_to_focus(agent, monkeypatch):
    monkeypatch.setattr(agent, "foreground_pid", lambda: 100)
    assert agent.focused_games([]) == []
