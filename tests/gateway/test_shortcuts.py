"""Mimir extending itself without being able to write code.

A shortcut is a name plus a URL template; running one is just open_url. The
tests below care most about the boundary: what a saved shortcut is allowed to
be, and that filling one cannot silently produce a broken or different URL.
"""

import asyncio

import pytest

from gateway import shortcuts, tools
from gateway.phone_hub import hub


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "s.db")))
    yield


def test_defining_a_shortcut_makes_it_immediately_callable(monkeypatch):
    calls = []

    async def fake(name, args, confirmed=False):
        calls.append((name, args))
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake)

    out = shortcuts.define({
        "name": "liked_songs",
        "url_template": "spotify:collection:tracks",
        "description": "open my liked songs",
    })
    assert out["ok"] is True
    assert out["call_as"] == "shortcut.liked_songs"

    run(tools.run_tool("shortcut.liked_songs", {}))
    assert calls[0][0] == "phone.open_url"
    assert calls[0][1]["url"] == "spotify:collection:tracks"


def test_placeholders_are_declared_and_filled(monkeypatch):
    captured = {}

    async def fake(name, args, confirmed=False):
        captured.update(args)
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake)

    out = shortcuts.define({"name": "yt", "url_template": "https://youtube.com/results?q={query}"})
    assert out["params"] == ["query"]

    run(tools.run_tool("shortcut.yt", {"query": "god of war mimir"}))
    assert "god%20of%20war%20mimir" in captured["url"]


def test_values_are_encoded_so_a_url_cannot_be_truncated(monkeypatch):
    """An unencoded & or space would silently cut the URL at the hole."""
    captured = {}

    async def fake(name, args, confirmed=False):
        captured.update(args)
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake)
    shortcuts.define({"name": "srch", "url_template": "https://x.com/a?q={q}&safe=1"})
    run(tools.run_tool("shortcut.srch", {"q": "a&b c"}))
    assert captured["url"] == "https://x.com/a?q=a%26b%20c&safe=1"


def test_a_missing_value_is_refused_rather_than_guessed():
    shortcuts.define({"name": "yt", "url_template": "https://youtube.com/results?q={query}"})
    out = run(tools.run_tool("shortcut.yt", {}))
    assert out["ok"] is False
    assert "query" in out["error"]


def test_unknown_shortcuts_fail_clearly():
    out = run(tools.run_tool("shortcut.nope", {}))
    assert out["ok"] is False
    assert "nope" in out["error"]


# ---- the boundary -------------------------------------------------------

def test_dangerous_schemes_cannot_be_saved():
    for url in ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,x"]:
        out = shortcuts.define({"name": "bad", "url_template": url})
        assert out["ok"] is False, url
        assert "not allowed" in out["error"]


def test_a_template_without_a_scheme_is_refused():
    out = shortcuts.define({"name": "bad", "url_template": "just some text"})
    assert out["ok"] is False
    assert "scheme" in out["error"]


def test_names_are_constrained_to_something_addressable():
    # Single characters and over-long names are refused; a name has to be
    # something you would willingly type after "shortcut.".
    for bad in ["Has Space", "x", "a" * 60, "semi;colon", "9lives"]:
        assert shortcuts.define({"name": bad, "url_template": "https://x.com"})["ok"] is False, bad


def test_names_are_normalised_rather_than_rejected_for_case():
    out = shortcuts.define({"name": "  LikedSongs  ", "url_template": "spotify:x"})
    assert out["ok"] is True
    assert out["name"] == "likedsongs"


def test_shortcuts_can_be_listed_and_deleted():
    shortcuts.define({"name": "aa", "url_template": "https://a.com"})
    shortcuts.define({"name": "bb", "url_template": "https://b.com"})
    assert len(shortcuts.listing()["shortcuts"]) == 2
    assert shortcuts.delete({"name": "aa"})["ok"] is True
    assert len(shortcuts.listing()["shortcuts"]) == 1
    assert shortcuts.delete({"name": "aa"})["ok"] is False


# ---- things needing real code become proposals, not code ----------------

def test_repeated_walls_are_counted_not_duplicated():
    """What Mimir keeps failing at is the best argument for building it."""
    for _ in range(4):
        shortcuts.propose({"purpose": "read my bank balance", "trigger": "asked about money"})
    items = shortcuts.proposals()["proposals"]
    assert len(items) == 1
    assert items[0]["hit_count"] == 4


def test_proposals_are_ranked_by_how_often_they_are_hit():
    shortcuts.propose({"purpose": "rare thing"})
    for _ in range(5):
        shortcuts.propose({"purpose": "common thing"})
    assert shortcuts.proposals()["proposals"][0]["purpose"] == "common thing"


def test_a_proposal_needs_a_purpose():
    assert shortcuts.propose({})["ok"] is False
