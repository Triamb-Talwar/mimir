"""Client for the Mimir brain: an opencode headless server running the mimir agent."""

import asyncio
import base64
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

import httpx

from . import memory_jobs
from .phone_hub import hub
from .config import settings
from .state import store

log = logging.getLogger("mimir.gateway.brain")

_SESSIONS_KEY = "brain_sessions"  # phone session_id -> opencode sessionID
_ROLL_KEY = "brain_roll_date"
_CLAUDE_KEY = "claude_sessions"  # phone session_id -> Claude Code session id
_CLAUDE_ROLL_KEY = "claude_roll_date"
_USAGE_KEY = "claude_usage"  # {date: {turns, input, cached, output, cost_usd}}: a readout, never a cap
#: Claude Code compacts on its own past this (Sonnet's 1M window never would at 173k).
_COMPACT_AT = "120000"
# An allowlist, not a blocklist: no Discord/OpenRouter keys or shared token reach
# Claude (its Bash could read them), and no ANTHROPIC_* var that would bill an API
# account instead of his subscription.
_ENV_KEEP = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ")
# Everything else is denied without asking (dontAsk); the walls are in
# brain/claude-settings.json (deny rules + Bash sandbox), which the brain can't edit.
_ALLOWED = ("mcp__mimir,Skill,Read,Grep,Glob,WebSearch,WebFetch,Bash,Agent,Task,TodoWrite,"
            "Edit(./out/**),Edit(./work/**)")  # Edit rules cover Write
# ponytail: one global lock (1.8 GB Pi, one claude process at a time); per-session if replies queue up.
_claude_lock = asyncio.Lock()


def _headers() -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "x-opencode-directory": settings.brain_dir,
    }
    if settings.brain_password:
        cred = base64.b64encode(f"opencode:{settings.brain_password}".encode()).decode()
        headers["Authorization"] = f"Basic {cred}"
    return headers


def forget_session(phone_session: str) -> None:
    for key in (_SESSIONS_KEY, _CLAUDE_KEY):
        sessions: dict = store().get(key, {})
        if sessions.pop(phone_session, None):
            store().put(key, sessions)


async def _roll_session(client: httpx.AsyncClient) -> None:
    """First Discord message after 04:00: fresh opencode session seeded with yesterday's log."""
    now = datetime.now()
    if not memory_jobs.should_roll(now, store().get(_ROLL_KEY)):
        return
    store().put(_ROLL_KEY, now.date().isoformat())
    forget_session("discord")
    seed = memory_jobs.seed_message(now)
    if seed:
        sid = await _ensure_session(client, "discord")
        await client.post(
            f"{settings.brain_url}/session/{sid}/message",
            json={"agent": settings.brain_agent, "noReply": True, "parts": [{"type": "text", "text": seed}]},
            headers=_headers(),
        )


async def _ensure_session(client: httpx.AsyncClient, phone_session: str) -> str:
    sessions: dict = store().get(_SESSIONS_KEY, {})
    if phone_session in sessions:
        return sessions[phone_session]
    r = await client.post(f"{settings.brain_url}/session", json={}, headers=_headers())
    r.raise_for_status()
    session_id = r.json()["id"]
    sessions[phone_session] = session_id
    store().put(_SESSIONS_KEY, sessions)
    return session_id


_STOPWORDS = frozenset(
    "the a an to of in on at for and or is are my me you it this that with "
    "please can could would want need get set do make open send tap type say "
    "mimir jarvis".split()
)
_MAX_INJECTED_LESSONS = 3  # 6 were mostly cautions and primed it to hesitate (2026-11-09)


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def _relevant_lessons(text: str) -> list[str]:
    """Return only the lessons whose words overlap the request — so a 1000-row
    lessons table costs a handful of relevant lines, not thousands of tokens.
    (Scan-and-score is fine for thousands of rows; move to SQLite FTS if it ever
    grows past ~10k.)"""
    request_words = _keywords(text)
    if not request_words:
        return []
    scored: list[tuple[int, str]] = []
    for item in store().lessons(limit=1000):
        overlap = len(_keywords(item["text"]) & request_words)
        if overlap:
            scored.append((overlap, item["text"]))
    scored.sort(key=lambda p: p[0], reverse=True)
    return [text for _, text in scored[:_MAX_INJECTED_LESSONS]]


def _lessons_system(text: str) -> str | None:
    """Self-improvement loop: inject only the lessons RELEVANT to this request
    so the agent avoids past mistakes without paying for the whole history."""
    relevant = _relevant_lessons(text)
    if not relevant:
        return None
    lines = "\n".join(f"- {t}" for t in relevant)
    return (
        "Tips from past sessions (how things work on his phone/PC; they say what route works, "
        "they are not reasons to stop trying). Apply "
        "these first; do NOT repeat an approach noted here as failing:\n" + lines
    )


def _prompt_payload(text: str) -> dict:
    payload: dict = {
        "agent": settings.brain_agent,
        "parts": [{"type": "text", "text": text}],
    }
    lessons = _lessons_system(text)
    if lessons:
        payload["system"] = lessons
    return payload


def _extract_text(message: dict) -> str:
    texts = [
        part.get("text", "")
        for part in message.get("parts", [])
        if isinstance(part, dict) and part.get("type") == "text" and part.get("text")
    ]
    return "\n".join(t for t in texts if t).strip()


def _claude_system() -> str:
    """Appended to Claude Code's own prompt (which keeps its harness knowledge):
    persona, SELF.md, his rules, his memory. Nothing per-message in here, so the
    prompt cache holds; lessons ride the user message instead."""
    d = Path(settings.brain_dir)
    agent = (d / ".opencode" / "agent" / "mimir.md").read_text(encoding="utf-8")
    if agent.startswith("---"):
        agent = agent.split("---", 2)[2]
    parts = [agent] + [(d / f).read_text(encoding="utf-8") for f in ("SELF.md", "AGENTS.md", "MEMORY.md")
                       if (d / f).is_file()]
    return "\n\n".join(p.strip() for p in parts if p.strip())


def _meter(res: dict) -> None:
    u = res.get("usage") or {}
    day = datetime.now().date().isoformat()
    all_days: dict = store().get(_USAGE_KEY, {})
    t = all_days.setdefault(day, {"turns": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0})
    t["turns"] += 1
    t["input"] += int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
    t["cached"] += int(u.get("cache_read_input_tokens") or 0)
    t["output"] += int(u.get("output_tokens") or 0)
    t["cost_usd"] = round(t["cost_usd"] + float(res.get("total_cost_usd") or 0), 4)
    store().put(_USAGE_KEY, {k: all_days[k] for k in sorted(all_days)[-14:]})


async def _claude(text: str, phone_session: str) -> str | None:
    """One turn on Claude Code (his subscription). None = failed; caller falls back."""
    now = datetime.now()
    if phone_session == "discord" and memory_jobs.should_roll(now, store().get(_CLAUDE_ROLL_KEY)):
        store().put(_CLAUDE_ROLL_KEY, now.date().isoformat())
        forget_session(phone_session)  # a fresh day: yesterday's log + memory carry over, not 173k of chat
    sid = store().get(_CLAUDE_KEY, {}).get(phone_session)
    lessons = _lessons_system(text)
    prompt = f"{lessons}\n\n{text}" if lessons else text
    if not sid and phone_session == "discord":
        seed = memory_jobs.seed_message(now)
        if seed:
            prompt = f"{seed}\n\n{prompt}"
    args = [settings.claude_bin, "-p", "--output-format", "json", "--model", settings.claude_model,
            "--append-system-prompt", _claude_system(), "--system-prompt-snapshot", "off",
            "--strict-mcp-config", "--mcp-config", str(Path(settings.brain_dir) / "mcp.json"),
            "--settings", str(Path(settings.brain_dir) / "claude-settings.json"),
            "--permission-mode", "dontAsk", "--allowedTools", _ALLOWED,
            # His DMs get real thinking: on default effort it re-ran a status check and
            # stopped instead of reading its logs and code (2026-11-09).
            "--effort", "high"]
    if sid:
        args += ["--resume", sid]
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env.update(MIMIR_BRAIN_TOKEN=settings.brain_token or settings.shared_token,
               CLAUDE_CODE_AUTO_COMPACT_WINDOW=_COMPACT_AT)
    proc = None
    async with _claude_lock:
        try:
            proc = await asyncio.create_subprocess_exec(
                # files/ as cwd: Claude's file tools see only his files, not brain/.env.
                *args, cwd=Path(settings.brain_dir) / "files", env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            _running.update(proc=proc, stopped=False)
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), settings.brain_timeout)
            if _running.get("stopped"):
                return STOPPED
        except Exception as exc:  # noqa: BLE001 — missing binary: fall back
            log.exception("claude brain failed")
            if proc and proc.returncode is None:
                proc.kill()
            if isinstance(exc, TimeoutError):
                # No fallback after a timeout: the turn may have half-done the job, and
                # DeepSeek re-ran it from scratch on his phone for 10 more min (2026-11-10).
                return ("That ran past 5 minutes, so I stopped it partway. "
                        "Tell me what's left and I'll pick it up from there.")
            return None
    try:
        res = json.loads(out)
    except ValueError:
        log.error("claude brain: %s %s", out[-300:], err[-300:])
        return None
    if res.get("is_error"):
        log.error("claude brain error: %s", str(res)[:500])
        limited = res.get("api_error_status") == 429 or "limit" in str(res.get("result") or "").lower()
        if sid and not limited:  # a dead session id must not wedge every future turn,
            forget_session(phone_session)  # but a usage limit isn't a dead session: keep his context
        return None
    _meter(res)
    sessions = store().get(_CLAUDE_KEY, {})
    sessions[phone_session] = res["session_id"]
    store().put(_CLAUDE_KEY, sessions)
    # A turn that ended on a tool call has no text; that's not a dead session.
    return (res.get("result") or "").strip() or "Done."


#: The brain turn running now, so his Stop button can end it (2026-12-21).
_running: dict = {}
STOPPED = "Stopped. Tell me if you want me to pick it up again."


def stop() -> bool:
    """End the running brain turn now. True if one was running."""
    p = _running.get("proc")
    if p is None or p.returncode is not None:
        return False
    _running["stopped"] = True
    p.kill()
    return True


async def oneshot(prompt: str) -> str | None:
    """One tool-less Claude turn on his subscription, no session kept (nightly
    memory pass). None = failed."""
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    args = [settings.claude_bin, "-p", "--output-format", "json", "--model", settings.claude_model,
            "--no-session-persistence", "--tools", ""]
    async with _claude_lock:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, cwd=Path(settings.brain_dir) / "files", env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), settings.brain_timeout)
            res = json.loads(out)
        except Exception:  # noqa: BLE001
            log.exception("claude oneshot failed")
            return None
    if res.get("is_error"):
        return None
    _meter(res)
    return (res.get("result") or "").strip() or None


async def chat(text: str, phone_session: str = "default") -> str:
    """Send a chat message to the brain and return its final text reply."""
    started = time.time()
    reply = await _chat(text, phone_session)
    try:
        from . import workboard
        await workboard.settle(started, reply)
    except Exception:  # noqa: BLE001 — bookkeeping must never cost him the reply
        log.exception("settling tasks failed")
    return reply


async def _chat(text: str, phone_session: str) -> str:
    # Day logs are bookkeeping: they stay on DeepSeek so his subscription goes to him.
    if settings.brain_engine == "claude" and not phone_session.startswith("daylog-"):
        hub.driver = "Sonnet"
        try:
            reply = await _claude(text, phone_session)
        finally:
            hub.driver = ""
        if reply:
            return reply
    hub.driver = "DeepSeek"
    try:
        reply = await _opencode_chat(text, phone_session)
    finally:
        hub.driver = ""
    # brain_engine=opencode (his call, 2026-12-21): DeepSeek on OpenRouter first, his Claude
    # sub only as the backup when DeepSeek is down or errors.
    if settings.brain_engine == "opencode" and not phone_session.startswith("daylog-") \
            and reply.startswith(_OPENCODE_FAILED):
        hub.driver = "Sonnet"
        try:
            backup = await _claude(text, phone_session)
        finally:
            hub.driver = ""
        if backup:
            return backup
    return reply


_OPENCODE_FAILED = ("Brain error:", "Mimir's brain is offline")


async def _opencode_chat(text: str, phone_session: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=settings.brain_timeout) as client:
            if phone_session == "discord":
                try:
                    await _roll_session(client)
                except Exception:  # noqa: BLE001 — a failed seed must not block the reply
                    log.exception("session roll failed")
            session_id = await _ensure_session(client, phone_session)
            payload = _prompt_payload(text)
            r = await client.post(
                f"{settings.brain_url}/session/{session_id}/message",
                json=payload,
                headers=_headers(),
            )
            if r.status_code == 404:
                # Stale mapping (brain storage reset) — create a fresh session once.
                sessions: dict = store().get(_SESSIONS_KEY, {})
                sessions.pop(phone_session, None)
                store().put(_SESSIONS_KEY, sessions)
                session_id = await _ensure_session(client, phone_session)
                r = await client.post(
                    f"{settings.brain_url}/session/{session_id}/message",
                    json=payload,
                    headers=_headers(),
                )
            r.raise_for_status()
            reply = _extract_text(r.json())
            return reply or "(Mimir finished but returned no text.)"
    except httpx.ConnectError:
        return "Mimir's brain is offline right now. Watcher and direct tools still work."
    except httpx.TimeoutException:
        # The gateway gave up, but opencode keeps going on its own, so stop it
        # (it drove his phone for 10 min after nobody was listening, 2026-11-10).
        session_id = store().get(_SESSIONS_KEY, {}).get(phone_session)
        if session_id:
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    await client.post(f"{settings.brain_url}/session/{session_id}/abort", headers=_headers())
            except httpx.HTTPError:
                log.exception("opencode abort failed")
        return "That ran past 5 minutes, so I stopped it partway. Tell me what's left and I'll pick it up."
    except Exception as exc:  # noqa: BLE001 — chat must never crash the socket loop
        log.exception("brain chat failed")
        return f"Brain error: {exc}"
