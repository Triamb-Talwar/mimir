"""Claude Code's commands wait for his tap on Discord."""

import asyncio

from gateway import discord_bot


class _User:
    def __init__(self):
        self.sent = []

    async def send(self, text, view=None):
        self.sent.append((text, view))


class _Bot:
    owner_id = 1

    def __init__(self):
        self.user = _User()

    async def fetch_user(self, _id):
        return self.user


def test_one_dm_per_request_then_his_tap_decides(monkeypatch):
    async def scenario():
        bot = _Bot()
        monkeypatch.setattr(discord_bot, "_bot", bot)
        assert await discord_bot.approval("r1", "rm -rf build", 0.01) == "pending"
        assert await discord_bot.approval("r1", "rm -rf build", 0.01) == "pending"
        assert len(bot.user.sent) == 1  # the PC asking again doesn't DM again
        bot.user.sent[0][1].future.set_result(True)  # he taps Approve
        assert await discord_bot.approval("r1", "rm -rf build", 0.01) == "allow"
        await discord_bot.approval("r2", "git push --force", 0.01)
        await bot.user.sent[1][1].on_timeout()  # ten minutes, no answer
        assert await discord_bot.approval("r2", "git push --force", 0.01) == "deny"

    asyncio.run(scenario())


def test_no_bot_means_no(monkeypatch):
    monkeypatch.setattr(discord_bot, "_bot", None)
    assert asyncio.run(discord_bot.approval("r3", "ls", 0.01)) == "deny"
