"""Mimir on Discord: the conversation channel.

Why Discord rather than the app's own socket (docs/RCA_WHY_STUCK_2026-09-30.md):
a reply used to need nine links to hold, the last being "the chat screen
happens to be open". Discord delivers with a buzz and a reply box, the Pi
connects OUT to it so the phone needs no Tailscale, and a DM doesn't cover a
game the way an overlay would. Triamb is on Discord whenever he plays.

Only the bot's owner -- whoever created the application in the developer
portal -- is answered. Everyone else is ignored without a reply.
"""

import asyncio
import contextlib
import io
import logging
import re
import time

import discord

from . import brain, files, vision, voice
from .config import settings
from .state import store

log = logging.getLogger("mimir.gateway.discord")

#: One brain session for the whole relationship. A fresh session per
#: chat-screen open is how Mimir forgot everything; this key never changes.
SESSION = "discord"

#: Discord rejects messages longer than this.
LIMIT = 2000

# One brain turn at a time: two messages sent in quick succession must not run
# concurrently against the same opencode session.
_lock = asyncio.Lock()

_bot: "MimirBot | None" = None


def chunks(text: str) -> list[str]:
    return [text[i:i + LIMIT] for i in range(0, len(text), LIMIT)] or ["(empty reply)"]


#: "claude: ..." talks to the Desktop session; "claude accountify: ..." to that
#: project's. Both skip Mimir's brain, and the reply comes back word for word.
CLAUDE_PREFIX = re.compile(r"^claude(?:\s+([#\w.-]+))?\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)

#: The last "claude sessions" list, so "claude #2: ..." means what he saw.
_listed_sessions: list[dict] = []


async def send_owner(text: str) -> bool:
    """Straight to his DMs, no brain in between. True only if Discord took it
    (reminders are marked delivered on this)."""
    if _bot is None or _bot.owner_id is None:
        return False
    user = await _bot.fetch_user(_bot.owner_id)
    for part in chunks(text):
        await user.send(part)
    return True


#: "live: ..." goes to the Claude Code session open on his PC
#: (voice/live_channel.py long-polls this), through Mimir's bot: no second bot.
_live: asyncio.Queue | None = None
_live_polled_at = float("-inf")


def _live_q() -> asyncio.Queue:
    global _live
    if _live is None:
        _live = asyncio.Queue()
    return _live


async def live_poll(wait: float) -> list[str]:
    """Held open until he sends something or `wait` passes."""
    global _live_polled_at
    _live_polled_at = time.monotonic()
    try:
        batch = [await asyncio.wait_for(_live_q().get(), wait)]
    except asyncio.TimeoutError:
        return []
    while not _live_q().empty():
        batch.append(_live_q().get_nowait())
    return batch


#: How long Claude waits for his tap before the command counts as denied.
APPROVAL_SECONDS = 600
_approvals: dict[str, asyncio.Future] = {}


class _Approval(discord.ui.View):
    """Approve / Deny under a command Claude Code wants to run on his PC."""

    def __init__(self, future: asyncio.Future) -> None:
        super().__init__(timeout=APPROVAL_SECONDS)
        self.future = future

    async def _decide(self, interaction: discord.Interaction, allow: bool) -> None:
        if not self.future.done():
            self.future.set_result(allow)
        await interaction.response.edit_message(
            content=f"{interaction.message.content}\n{'Approved.' if allow else 'Denied.'}", view=None)

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, _button) -> None:
        await self._decide(interaction, True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction: discord.Interaction, _button) -> None:
        await self._decide(interaction, False)

    async def on_timeout(self) -> None:
        if not self.future.done():
            self.future.set_result(False)


async def approval(request_id: str, text: str, wait: float) -> str:
    """DM him the buttons once per request id, then wait up to `wait` seconds
    for his tap: "allow", "deny", or "pending" (the PC asks again). Only he
    can see the DM, so only he can tap."""
    future = _approvals.get(request_id)
    if future is None:
        if _bot is None or _bot.owner_id is None:
            return "deny"
        future = _approvals[request_id] = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_later(APPROVAL_SECONDS + 120, _approvals.pop, request_id, None)
        user = await _bot.fetch_user(_bot.owner_id)
        await user.send(text[:LIMIT], view=_Approval(future))
    try:
        allow = await asyncio.wait_for(asyncio.shield(future), wait)
    except asyncio.TimeoutError:
        return "pending"
    return "allow" if allow else "deny"


async def handle(message, owner_id: int | None) -> None:
    if owner_id is None or message.author.id != owner_id or message.guild is not None:
        return
    text = message.content.strip()
    if text.lower() in ("/freeze", "/unfreeze"):
        # The kill switch: Mimir's tools refuse everything while frozen. In code,
        # not the prompt, so it holds whatever the brain thinks.
        frozen = text.lower() == "/freeze"
        store().put("frozen", frozen)
        await message.channel.send("Frozen: my tools are off until you send /unfreeze. I can still talk."
                                   if frozen else "Unfrozen: tools are back on.")
        return
    if text.lower().startswith("live:"):
        if time.monotonic() - _live_polled_at > 60:
            await message.channel.send("No live Claude session is open on your PC. "
                                       "Start one with scripts\\claude_live.cmd.")
        else:
            _live_q().put_nowait(text[5:].strip())
            await message.channel.send("Sent to your live Claude session.")
        return
    if text.lower() == "claude sessions":
        from .tools import run_tool
        out = await run_tool("pc.claude_sessions", {})
        _listed_sessions[:] = out.get("sessions") or []
        folder = lambda s: re.split(r"[\\/]", s["cwd"].rstrip("\\/"))[-1]
        await message.channel.send("\n".join(
            f"**#{i}** {s['title']} ({folder(s)}, "
            f"{s['age_minutes']} min ago)" for i, s in enumerate(_listed_sessions, 1))
            + "\nReply `claude #N: ...` to continue one." if _listed_sessions
            else f"Couldn't list sessions: {out.get('error') or 'none found'}")
        return
    direct = CLAUDE_PREFIX.match(text)
    if direct:
        from .tools import run_tool
        target = direct.group(1) or "desktop"
        args = {"project": target, "task": direct.group(2).strip(), "direct": True}
        if target.startswith("#"):
            n = int(target[1:]) if target[1:].isdigit() else 0
            if not 1 <= n <= len(_listed_sessions):
                await message.channel.send("Send `claude sessions` first, then pick a number from it.")
                return
            args["session"] = _listed_sessions[n - 1]["id"]
            target = _listed_sessions[n - 1]["title"]
        out = await run_tool("pc.claude", args)
        await message.channel.send(
            f"Passed to Claude ({target}). Its reply will come straight here."
            if out.get("ok") else f"Couldn't reach Claude: {out.get('error')}")
        return
    note = next((a for a in message.attachments
                 if (a.content_type or "").startswith("audio/")), None)
    heard = None
    if note is not None:
        heard = await voice.hear(await note.read())
        if heard is None:
            await message.channel.send(
                "Couldn't make out that voice note, brother. Say it again or type it to me.")
            return
        # It'll be spoken back, and a voice note wants a voice-sized answer.
        text = (f"[He sent a voice note; your reply will be spoken aloud, so keep it to "
                f"one or two short sentences.] {text} {heard}").strip()
    for a in message.attachments:
        if a is note:
            continue
        # Claude reads images itself; the old brain needs them described.
        if settings.brain_engine != "claude" and (a.content_type or "").startswith("image/"):
            try:
                seen = await vision.describe(a.url, text)
                text = f"[He sent an image. It shows: {seen}] {text}".strip()
            except Exception as exc:
                log.warning("could not read image: %s", exc)
                text = f"[He sent an image, but I couldn't read it ({exc.__class__.__name__}).] {text}".strip()
        elif a.size > 25 * 1024 * 1024:
            text = f"[He sent {a.filename}, too big to keep on the Pi (over 25 MB).] {text}".strip()
        else:
            text = f"[He sent a file: {files.save(a.filename, await a.read())}] {text}".strip()
    if not text:
        return
    started = time.time()
    async with _lock:
        async with message.channel.typing():
            reply = await brain.chat(_with_recent_auto(text), SESSION)
            # A voice note gets a voice note back; typing gets text.
            clip = await voice.speak(reply) if heard else None
    if heard:
        reply = f"> {heard}\n{reply}"  # show what was heard, so a mishearing is obvious
    parts = chunks(reply)
    made = [discord.File(p) for p in files.outputs_since(started)][:9]
    for i, part in enumerate(parts):
        if i < len(parts) - 1:
            await message.channel.send(part)
            continue
        attach = made + ([discord.File(io.BytesIO(clip), "mimir.ogg")] if clip else [])
        await (message.channel.send(part, files=attach) if attach else message.channel.send(part))
        if clip:
            log.info("voice reply sent (%d bytes)", len(clip))


_AUTO_KEY = "recent_auto"


async def send_auto(text: str) -> bool:
    """Something happened that he didn't type (a block, a game warning, a
    heartbeat). Worded by a template, not the brain: those were ~60% of brain
    turns, mostly answered NOTHING (2026-11-09). Kept in recent_auto so that
    when he replies, the brain sees what was sent."""
    try:
        sent = await send_owner(text)
    except Exception:
        log.exception("send_auto failed")  # fire-and-forget: don't let it vanish
        return False
    if sent:
        recent = store().get(_AUTO_KEY, [])[-9:]
        store().put(_AUTO_KEY, [*recent, f"{time.strftime('%H:%M')} {text}"])
    return sent


def _with_recent_auto(text: str) -> str:
    recent = store().get(_AUTO_KEY, [])
    if not recent:
        return text
    store().put(_AUTO_KEY, [])
    return ("[Automatic messages you (Mimir) sent him since his last message:\n"
            + "\n".join(f"- {r}" for r in recent) + "]\n\n" + text)


class MimirBot(discord.Client):
    def __init__(self) -> None:
        # Default intents include DMs, and DM content arrives without the
        # privileged message-content intent, so nothing to enable in the portal.
        super().__init__(intents=discord.Intents.default())
        self.owner_id: int | None = None

    async def setup_hook(self) -> None:
        self.owner_id = (await self.application_info()).owner.id
        log.info("discord bot answering owner %s", self.owner_id)

    async def on_message(self, message) -> None:
        try:
            await handle(message, self.owner_id)
        except Exception as exc:
            log.exception("discord message failed")
            # Silence is the worst failure: on 2026-10-27 a DB outage left his
            # "Is phone connected?" unanswered. Owner DMs always get a reply.
            if message.author.id == self.owner_id and message.guild is None:
                with contextlib.suppress(Exception):
                    await message.channel.send(
                        f"I'm having trouble: {str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__}")


async def run(token: str) -> None:
    """Background task that never gives up. discord.py reconnects after drops
    once logged in, but NOT if the first login fails, and on 2026-10-25 the Pi
    rebooted, the gateway started before DNS was up, login failed once and the
    bot stayed dead all day. So retry forever, backing off to 5 min. Only a
    rejected token stops it (retrying can't fix that)."""
    global _bot
    delay = 5
    while True:
        bot = _bot = MimirBot()
        try:
            await bot.start(token)
            delay = 5  # a clean exit after a good run: start over quickly
        except asyncio.CancelledError:
            raise
        except discord.LoginFailure:
            log.error("discord rejected the bot token; not retrying")
            return
        except Exception:
            log.exception("discord bot down; retrying in %ss", delay)
        finally:
            await bot.close()
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)
