"""Only Triamb's DMs reach the brain, always on the same session."""

import asyncio
import contextlib
from types import SimpleNamespace

from gateway import discord_bot

OWNER = 42


def _message(author_id, content="hi", guild=None, attachments=()):
    sent = []

    async def send(text, file=None):
        sent.append(text)

    channel = SimpleNamespace(send=send, typing=contextlib.nullcontext)
    return SimpleNamespace(author=SimpleNamespace(id=author_id), content=content, guild=guild,
                           channel=channel, attachments=list(attachments)), sent


def test_only_owner_dms_reach_the_brain(monkeypatch):
    calls = []

    async def fake_chat(text, session):
        calls.append((text, session))
        return "x" * 4500

    monkeypatch.setattr(discord_bot.brain, "chat", fake_chat)

    stranger, stranger_sent = _message(7)
    in_server, server_sent = _message(OWNER, guild=object())
    mine, mine_sent = _message(OWNER, "  block reddit  ")
    for msg in (stranger, in_server, mine):
        asyncio.run(discord_bot.handle(msg, OWNER))

    assert calls == [("block reddit", discord_bot.SESSION)]
    assert stranger_sent == [] and server_sent == []
    assert [len(p) for p in mine_sent] == [2000, 2000, 500]


def test_an_unheard_voice_note_asks_him_to_repeat_or_type(monkeypatch):
    async def no_pc(_audio):
        return None

    async def read():
        return b"ogg"

    monkeypatch.setattr(discord_bot.voice, "hear", no_pc)
    note = SimpleNamespace(content_type="audio/ogg", read=read)
    msg, sent = _message(OWNER, "", attachments=[note])
    asyncio.run(discord_bot.handle(msg, OWNER))
    assert len(sent) == 1 and "type it" in sent[0]


def test_claude_prefix_goes_straight_to_claude(monkeypatch):
    from gateway import tools
    calls = []

    async def fake_run_tool(name, args):
        calls.append((name, args))
        return {"ok": True}

    async def no_brain(*a):
        raise AssertionError("claude: messages must not go through Mimir's brain")

    monkeypatch.setattr(tools, "run_tool", fake_run_tool)
    monkeypatch.setattr(discord_bot.brain, "chat", no_brain)
    for text, project in (("claude: what's left in accountify?", "desktop"),
                          ("Claude accountify: fix the login bug", "accountify")):
        msg, sent = _message(OWNER, text)
        asyncio.run(discord_bot.handle(msg, OWNER))
        assert calls[-1][1]["project"] == project and calls[-1][1]["direct"] is True
        assert "Passed to Claude" in sent[0]


def test_bot_retries_a_failed_first_login(monkeypatch):
    """The Pi booted before DNS was up; one failed login must not end the bot."""
    attempts = []

    async def start(self, token):
        attempts.append(token)
        if len(attempts) < 3:
            raise OSError("Temporary failure in name resolution")
        raise asyncio.CancelledError  # stand-in for shutdown after a good run

    async def close(self):
        pass

    async def no_wait(_):
        pass

    monkeypatch.setattr(discord_bot.MimirBot, "start", start)
    monkeypatch.setattr(discord_bot.MimirBot, "close", close)
    monkeypatch.setattr(discord_bot.asyncio, "sleep", no_wait)
    try:
        asyncio.run(discord_bot.run("token"))
    except asyncio.CancelledError:
        pass
    assert len(attempts) == 3
