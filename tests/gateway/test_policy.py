"""Server-owned policy.

The point is that Mimir can change a rule on the spot, without an app release.
The constraint is that the phone must still enforce it with the Pi unreachable,
so policy is synced and cached rather than queried at enforcement time.
"""

import asyncio

import pytest

from gateway import policy, tools


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "p.db")))
    yield


def test_defaults_match_what_was_hardcoded_in_the_app():
    """A phone syncing before anything is customised must behave as before."""
    p = policy.get()
    assert "com.examplesocial" in p["blocked_apps"]
    assert "examplesocial.example.com" in p["blocked_sites"]
    assert p["daily_quota_seconds"] == 1800


def test_blocking_an_app_takes_effect_without_a_rebuild():
    out = run(tools.run_tool("policy.block", {"package": "com.linkedin.android"}))
    assert out["ok"] is True
    assert "com.linkedin.android" in policy.get()["blocked_apps"]


def test_blocking_a_site_normalises_what_a_person_would_type():
    for typed in ["https://www.linkedin.com/feed", "www.linkedin.com", "LinkedIn.com"]:
        run(tools.run_tool("policy.unblock", {"site": "linkedin.com"}))
        out = run(tools.run_tool("policy.block", {"site": typed}))
        assert out["ok"] is True, typed
        assert "linkedin.com" in policy.get()["blocked_sites"], typed


def test_the_version_moves_on_every_change():
    """So the phone can tell 'unchanged' from 'changed and changed back'."""
    first = policy.get()["version"]
    run(tools.run_tool("policy.block", {"package": "com.linkedin.android"}))
    second = policy.get()["version"]
    run(tools.run_tool("policy.unblock", {"package": "com.linkedin.android"}))
    third = policy.get()["version"]
    assert first < second < third
    # Set comparison: ordering is not semantic here, membership is.
    assert set(policy.get()["blocked_apps"]) == set(policy.DEFAULT_POLICY["blocked_apps"])


def test_unblocking_something_that_was_not_blocked_says_so():
    out = run(tools.run_tool("policy.unblock", {"package": "com.notblocked.app"}))
    assert out["ok"] is False


def test_nonsense_is_refused_rather_than_stored():
    assert run(tools.run_tool("policy.block", {"package": "not a package"}))["ok"] is False
    assert run(tools.run_tool("policy.block", {"site": "not a domain"}))["ok"] is False
    assert run(tools.run_tool("policy.block", {}))["ok"] is False


def test_quota_can_be_changed_in_minutes():
    out = run(tools.run_tool("policy.set_quota", {"minutes": 45}))
    assert out["ok"] is True
    assert policy.get()["daily_quota_seconds"] == 45 * 60


def test_quota_has_a_ceiling_so_it_cannot_be_talked_away():
    """'set my quota to 9999' is the same move the game negotiation guards."""
    out = run(tools.run_tool("policy.set_quota", {"minutes": 9999}))
    assert out["ok"] is False
    assert policy.get()["daily_quota_seconds"] == 1800


def test_lockdown_hours_are_validated():
    assert run(tools.run_tool("policy.set_lockdown", {"start_hour": 6, "end_hour": 9}))["ok"] is True
    assert policy.get()["lockdown_start_hour"] == 6
    assert run(tools.run_tool("policy.set_lockdown", {"start_hour": 99, "end_hour": 9}))["ok"] is False


def test_policy_is_readable_as_a_whole():
    out = run(tools.run_tool("policy.get", {}))
    assert out["ok"] is True
    assert set(out["policy"]) >= {
        "blocked_apps", "blocked_sites", "daily_quota_seconds",
        "lockdown_start_hour", "lockdown_end_hour", "version",
    }
