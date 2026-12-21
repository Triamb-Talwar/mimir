"""The Claude brain keeps Claude Code's own prompt, rolls daily, survives a
textless turn, and meters usage. A fake `claude` stands in for the real one."""

import asyncio
import json

import pytest

from gateway import brain, discord_bot
from gateway.config import settings
from gateway.state import store


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "t.db")))
    d = tmp_path / "brain"
    (d / ".opencode" / "agent").mkdir(parents=True)
    (d / "files").mkdir()
    (d / ".opencode" / "agent" / "mimir.md").write_text("---\nx: 1\n---\nYou are Mimir.", encoding="utf-8")
    for f, body in (("SELF.md", "How you're built."), ("AGENTS.md", "His rules."), ("MEMORY.md", "- fact")):
        (d / f).write_text(body, encoding="utf-8")
    monkeypatch.setattr(settings, "brain_dir", str(d))
    calls, replies = [], []

    class Proc:
        returncode = 0

        def __init__(self, args, env):
            self.args, self.env = args, env

        async def communicate(self, prompt):
            calls.append({"args": self.args, "env": self.env, "prompt": prompt.decode()})
            return json.dumps(replies.pop(0)).encode(), b""

    async def spawn(*args, env=None, **_):
        return Proc(list(args), env)

    monkeypatch.setattr(brain.asyncio, "create_subprocess_exec", spawn)
    return calls, replies


def turn(text="hi"):
    return asyncio.run(brain._claude(text, "discord"))


def test_appends_to_claude_codes_prompt_and_resumes(fake_claude):
    calls, replies = fake_claude
    replies += [{"result": "hello", "session_id": "s1", "usage": {"cache_read_input_tokens": 900}},
                {"result": "again", "session_id": "s1"}]
    assert turn() == "hello" and turn() == "again"
    first, second = calls
    assert "--system-prompt" not in first["args"]  # that flag replaces the harness prompt
    system = first["args"][first["args"].index("--append-system-prompt") + 1]
    assert "You are Mimir." in system and "How you're built." in system and "His rules." in system
    assert "x: 1" not in system  # opencode frontmatter stripped
    assert first["args"][first["args"].index("--system-prompt-snapshot") + 1] == "off"
    assert "--resume" not in first["args"] and second["args"][second["args"].index("--resume") + 1] == "s1"
    assert first["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == brain._COMPACT_AT
    [day] = store().get(brain._USAGE_KEY).values()
    assert day["turns"] == 2 and day["cached"] == 900


def test_a_textless_turn_keeps_the_session(fake_claude):
    calls, replies = fake_claude
    replies += [{"result": "", "session_id": "s1"}, {"result": "ok", "session_id": "s1"}]
    assert turn() == "Done."
    turn()
    assert "--resume" in calls[1]["args"]


def test_an_error_forgets_the_session(fake_claude):
    calls, replies = fake_claude
    replies += [{"result": "a", "session_id": "s1"}, {"is_error": True, "result": "x"},
                {"result": "b", "session_id": "s2"}]
    turn()
    assert turn() is None  # caller falls back to the backup brain
    turn()
    assert "--resume" not in calls[2]["args"]


def test_a_new_day_starts_a_fresh_session(fake_claude, monkeypatch):
    calls, replies = fake_claude
    replies += [{"result": "a", "session_id": "s1"}, {"result": "b", "session_id": "s2"}]
    monkeypatch.setattr(brain.memory_jobs, "should_roll", lambda now, last: False)
    turn()
    monkeypatch.setattr(brain.memory_jobs, "should_roll", lambda now, last: True)  # a new day (any clock)
    turn()
    assert "--resume" not in calls[1]["args"]


def test_his_reply_carries_the_automatic_messages_once(monkeypatch):
    sent = []

    async def owner(text):
        sent.append(text)
        return True

    monkeypatch.setattr(discord_bot, "send_owner", owner)
    asyncio.run(discord_bot.send_auto("15 min of game time left"))
    first = discord_bot._with_recent_auto("give 20")
    assert "15 min of game time left" in first and first.endswith("give 20")
    assert discord_bot._with_recent_auto("thanks") == "thanks"


def test_a_usage_limit_keeps_the_session(fake_claude):
    calls, replies = fake_claude
    replies += [{"result": "a", "session_id": "s1"},
                {"is_error": True, "api_error_status": 429, "result": "You've hit your 5-hour limit"},
                {"result": "b", "session_id": "s1"}]
    turn()
    assert turn() is None  # the backup answers this one
    turn()
    assert calls[2]["args"][calls[2]["args"].index("--resume") + 1] == "s1"  # context survived


def test_deepseek_first_claude_only_as_backup(monkeypatch):
    import asyncio
    from gateway import brain
    monkeypatch.setattr(brain.settings, "brain_engine", "opencode")
    calls = []

    async def oc(text, session):
        calls.append("deepseek")
        return "Brain error: 502" if "fail" in text else "done by deepseek"

    async def cl(text, session):
        calls.append("claude")
        return "done by claude"
    monkeypatch.setattr(brain, "_opencode_chat", oc)
    monkeypatch.setattr(brain, "_claude", cl)
    assert asyncio.run(brain.chat("play music")) == "done by deepseek" and calls == ["deepseek"]
    assert asyncio.run(brain.chat("fail please")) == "done by claude" and calls[-2:] == ["deepseek", "claude"]
