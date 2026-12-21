import asyncio
import hmac
import io
import json
import logging
import os
import re
import sqlite3
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("mimir.gateway.app")
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, Request, Response, WebSocket
from fastapi.responses import FileResponse

from . import approvals, brain, discord_bot, heartbeat, memory_jobs, pc_link
from .config import settings
from . import google, night, notifications, policy, proactive, scheduler
# Aliased: this module defines a `health()` route function below, which
# would otherwise shadow the imported module and break startup.
from . import health as health_monitor
from .phone_hub import hub
from .state import store
from .tools import NEEDS_TAP, run_tool


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [
        asyncio.create_task(hub.ping_loop()),
        # Mimir speaking first. Guarded by quiet hours, a minimum gap, and
        # having something worth saying -- see gateway/proactive.py.
        asyncio.create_task(proactive.loop()),
        # Notices when a dependency breaks and says so once, rather than
        # letting Mimir fail silently -- see gateway/health.py.
        asyncio.create_task(health_monitor.loop()),
        # Pets systemd while the DB works, so a hung gateway gets restarted.
        asyncio.create_task(health_monitor.watchdog()),
        # Fires reminders, and catches up on any missed while it was down.
        asyncio.create_task(scheduler.loop()),
        # Speaks up only when something is actually due -- see gateway/heartbeat.py.
        asyncio.create_task(heartbeat.loop()),
        # Nightly day log -- see gateway/memory_jobs.py.
        asyncio.create_task(memory_jobs.loop()),
        # A lead replied to an email Mimir sent -- see gateway/google.py.
        asyncio.create_task(google.watch_loop()),
        # Bedtime: TV off and kept off, games closed -- see gateway/night.py.
        asyncio.create_task(night.loop()),
    ]
    if settings.discord_token:
        # The conversation channel -- see gateway/discord_bot.py.
        tasks.append(asyncio.create_task(discord_bot.run(settings.discord_token)))
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Mimir Gateway", lifespan=lifespan)


def require_token(x_mimir_token: str | None) -> None:
    if x_mimir_token is None or not hmac.compare_digest(x_mimir_token, settings.shared_token):
        raise HTTPException(status_code=401, detail="bad token")


def tool_caller(x_mimir_token: str | None) -> str:
    """"brain" (tiered) or "gateway" (the shared token: phone, PC, tests)."""
    if x_mimir_token and settings.brain_token and hmac.compare_digest(x_mimir_token, settings.brain_token):
        return "brain"
    require_token(x_mimir_token)
    return "gateway"


TAP_SECONDS = 180  # NEEDS_TAP lives in tools.py, so saved macros can be checked too


async def _brain_may(name: str, args: dict) -> str | None:
    """None = go ahead; else why not. Only for calls with the brain's token."""
    if store().get("frozen"):
        return "Mimir is frozen: he unfreezes with /unfreeze on Discord"
    blob = json.dumps(args, default=str)
    hit = next((t for t in NEEDS_TAP if name == t or t in blob), None)
    if name == "gmail.send" and not args.get("thread_id"):
        hit = "the first email to someone new"  # follow-ups in his own threads go straight out
    if hit is None:
        return None
    decision = await approvals.ask(uuid.uuid4().hex, f"Mimir wants to run {name}" + ("" if hit == name else f" ({hit})"),
                                   json.dumps(args, ensure_ascii=False, default=str), TAP_SECONDS)
    return None if decision == "allow" else f"he didn't approve it ({decision})"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _body_json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


async def _handle_chat(websocket: WebSocket, msg: dict) -> None:
    text = str(msg.get("text") or "").strip()
    hub.takeover_until = 0.0  # his new message hands the phone back to Mimir
    session = str(msg.get("session_id") or "default")
    reply = await brain.chat(text, session) if text else "Say something first :)"
    try:
        await websocket.send_text(json.dumps({"type": "chat", "text": reply}))
        await websocket.send_text(json.dumps({"type": "chat_done"}))
    except Exception:  # noqa: BLE001 — phone may have disconnected mid-run
        pass


async def _on_phone_message(websocket: WebSocket, msg: dict) -> None:
    mtype = msg.get("type")
    if mtype not in ("chat", "doomscroll_event"):
        log.info("from the app: %s %s", mtype, str(msg.get("id") or "")[:12])
    if mtype == "chat":
        # Dispatch without awaiting: the receive loop must stay live so
        # phone_tool_result frames are processed while the brain works (v1's
        # sequential-await bug caused every phone tool to time out).
        asyncio.create_task(_handle_chat(websocket, msg))
    elif mtype == "doomscroll_event":
        store().log_event("doomscroll", msg)
    elif mtype == "stop":  # his Stop button: end the turn, and hands off the phone for a bit
        hub.takeover_until = time.time() + 90
        await hub.push({"type": "stopped", "had_turn": brain.stop()})
    elif mtype == "approval_response":  # his tap on an approval card in the app
        await approvals.resolve(str(msg.get("id") or ""), msg.get("allow") is True)


@app.websocket("/ws")
@app.websocket("/phone/ws")  # the same socket via Funnel, so phone tools work on mobile data
async def ws_endpoint(websocket: WebSocket) -> None:
    await hub.attach(websocket, _on_phone_message)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "connections": hub.connection_count}


@app.get("/policy")
async def get_policy(x_mimir_token: str | None = Header(default=None)) -> dict:
    """What the phone syncs down and then enforces on its own.

    Deliberately a plain GET the phone polls, rather than something it asks for
    at enforcement time: the native tick runs every five seconds and must never
    depend on a network call. Blocking that fails open when the wifi drops is
    not blocking.
    """
    require_token(x_mimir_token)
    return {"ok": True, "policy": policy.today()}


#: A blocked app re-opened every few seconds must not become a message every
#: few seconds. One wake per kind per window.
WAKE_GAP_SECONDS = 15 * 60


def _due(kind: str) -> bool:
    """One wake per kind per WAKE_GAP_SECONDS, so a repeated event can't spam.
    Day-scoped kinds ("...:YYYY-MM-DD") hold for the whole day."""
    now = datetime.now(timezone.utc).timestamp()
    # Drop day-old entries so per-day keys don't pile up forever.
    last = {k: v for k, v in store().get("phone_wake_last", {}).items() if now - float(v) < 86400}
    gap = 86400 if re.search(r"\d{4}-\d{2}-\d{2}$", kind) else WAKE_GAP_SECONDS
    if now - float(last.get(kind, 0)) < gap:
        return False
    store().put("phone_wake_last", {**last, kind: now})
    return True


def _game_event_text(body: dict) -> str | None:
    """Game-time moments from the PC's watcher, as the DM itself. He's mid-game
    when these land: one or two lines he can read between rounds."""
    games = ", ".join(body.get("games") or []) or "your game"
    used = int(body.get("used_seconds") or 0) // 60
    allowance = int(body.get("quota_seconds") or 0) // 60
    return {
        "game_warning": f"{int(body.get('remaining_seconds') or 0) // 60} min of game time left, brother "
                        f"({used} of {allowance} used). Mid-match? Say how long you need.",
        "finish_match_grace": f"Game time's up: {games} closes in "
                              f"{int(body.get('grace_seconds') or 0) // 60} min. In a match? Give me the score.",
        "game_blocked": f"Closed {games}: today's game time is used up. "
                        "Home chill day? Ask me for a cheat day.",
    }.get(str(body.get("event")))


def _block_reason(used_seconds: int, p: dict, said: str = "") -> str:
    """Say WHY it blocked, so Mimir doesn't guess (it guessed "lockdown" for a
    daily-limit block on 2026-10-24, and a "study session" that didn't exist on
    2026-10-27). The phone's own reason wins; else lockdown or quota; else say
    we don't know."""
    start, end = int(p["lockdown_start_hour"]), int(p["lockdown_end_hour"])
    said = said.strip().lower()
    if said == "lockdown" or (not said and policy.in_lockdown(p, datetime.now().hour)):
        return f"it's lockdown ({start}:00-{end}:00)"
    if said == "quota" or (not said and used_seconds >= int(p["daily_quota_seconds"])):
        return "daily limit reached"
    if said == "study":
        return "a study focus session is running"
    return "the phone didn't say why"


def _phone_event_text(body: dict) -> str:
    """The DM itself, in Mimir's voice. His rule (2026-11-07): the 150 is his
    scroll time to spend as he likes, so say what happened, no lecture."""
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    apps = usage.get("apps") if isinstance(usage.get("apps"), dict) else {}
    top = ", ".join(
        f"{k.removeprefix('web:')} {int(v) // 60}"
        for k, v in sorted(apps.items(), key=lambda kv: -int(kv[1]))[:3]
    )
    total = int(usage.get("total_seconds") or 0) // 60
    p = policy.today()
    target = str(body.get("target") or "that").removeprefix("web:")
    return {
        "checkin": f"An hour of scroll today, brother ({top or f'{total} min'}). All good? "
                   "Shout if you need anything.",
        "blocked": f"{target} is closed: {_block_reason(total * 60, p, str(body.get('reason') or ''))} "
                   f"({total} of {int(p['daily_quota_seconds']) // 60} min). Real reason for more? Tell me.",
        "tamper": "You opened one of my off switches (force stop, accessibility or uninstall), "
                  "so I sent you home. Doing maintenance? Tell me.",
        "watcher_off": "The phone watcher just switched off, so nothing is counted or blocked "
                       "until it's back (normal for a moment after a reinstall).",
    }.get(str(body.get("kind")), f"Phone event: {body.get('kind')}")


def _phone_event_key(body: dict) -> str:
    """Block DMs once a day per app (the phone re-reports a block every ~20 min
    while he's capped: 50+ events on 2026-10-31); check-ins once a day."""
    kind = str(body.get("kind") or "")
    day = datetime.now().date().isoformat()
    if kind == "blocked":
        return f"blocked:{body.get('target')}:{body.get('reason') or ''}:{day}"
    return f"checkin:{day}" if kind == "checkin" else kind


@app.post("/phone/event")
async def phone_event(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    """The phone calls this only when something happens -- a check-in
    threshold crossed, or a block enforced -- never on a timer. The reply
    carries anything Mimir decided since, so the phone needs no other channel."""
    require_token(x_mimir_token)
    body = await _body_json(request)
    kind = str(body.get("kind") or "")
    if kind == "takeover":  # he touched the phone while Mimir was driving it
        hub.takeover_until = time.time() + 90
        await hub.push({"type": "takeover"})
        return {"ok": True}
    if kind != "poll":  # the phone polls every 30s while blocking: don't log those
        store().log_event("phone", body)
    if isinstance(body.get("usage"), dict):
        store().put("phone_usage", {**body["usage"], "reported_at": _now()})
    if kind in ("checkin", "blocked", "tamper", "watcher_off") and _due(_phone_event_key(body)):
        asyncio.create_task(discord_bot.send_auto(_phone_event_text(body)))
    p = policy.today()
    return {
        "ok": True,
        "exception_until": policy.deliver_exception(),
        "daily_quota_seconds": p["daily_quota_seconds"],
        "checkin_seconds": p["checkin_seconds"],
        "lock_debugging": bool(p.get("lock_debugging")),
        # Everything the phone enforces rides this reply: off home wifi it
        # can't reach GET /policy, so a blocklist change never landed.
        "blocked_apps": p["blocked_apps"],
        "blocked_sites": p["blocked_sites"],
        "lockdown_start_hour": p["lockdown_start_hour"],
        "lockdown_end_hour": p["lockdown_end_hour"],
        "policy_version": p["version"],
    }


def _backup() -> bytes:
    """tar.gz of what can't be rebuilt: secrets, the DB (a consistent copy via
    sqlite's backup API, safe while the gateway writes) and the brain's memory."""
    root = Path(__file__).resolve().parent.parent
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=buf, mode="w:gz") as tar:
        copy = Path(tmp) / "mimir.db"
        src, dst = sqlite3.connect(settings.db_path), sqlite3.connect(copy)
        with dst:
            src.backup(dst)
        src.close(), dst.close()
        tar.add(copy, "mimir.db")
        for rel in ("gateway/.env", "brain/AGENTS.md", "brain/MEMORY.md"):
            if (root / rel).is_file():
                tar.add(root / rel, rel)
    return buf.getvalue()


@app.get("/pc/backup")
async def pc_backup(x_mimir_token: str | None = Header(default=None)) -> Response:
    """Pulled daily by the PC helper (voice/voice_server.py), so the Pi's SD
    card dying doesn't take the only copy of everything with it."""
    require_token(x_mimir_token)
    return Response(await asyncio.to_thread(_backup), media_type="application/gzip")


_DATA = Path(__file__).resolve().parent / "data"


@app.get("/phone/app/version")
async def app_version(x_mimir_token: str | None = Header(default=None)) -> dict:
    """The phone compares this with its own build before fetching the apk."""
    require_token(x_mimir_token)
    f = _DATA / "app-version.txt"
    if not f.is_file() or not (_DATA / "app-release.apk").is_file():
        raise HTTPException(status_code=404, detail="no app build published")
    return {"version_code": int(f.read_text().strip())}


@app.get("/phone/app/apk")
async def app_apk(x_mimir_token: str | None = Header(default=None)) -> FileResponse:
    require_token(x_mimir_token)
    f = _DATA / "app-release.apk"
    if not f.is_file():
        raise HTTPException(status_code=404, detail="no app build published")
    return FileResponse(f, media_type="application/vnd.android.package-archive")


_OUT = Path(settings.brain_dir) / "files" / "out"  # what Mimir made (the app's Make tab)


async def _probe(name: str, args: dict | None = None) -> dict:
    try:
        return await asyncio.wait_for(run_tool(name, args or {}), 4)
    except Exception as exc:  # noqa: BLE001 — a dead device is a status, not an error
        return {"ok": False, "error": str(exc) or "timed out"}


@app.get("/phone/app/board")
async def app_board(x_mimir_token: str | None = Header(default=None)) -> dict:
    """Everything the Duet-style app shows: tasks, canvases, Mimir's files, devices."""
    require_token(x_mimir_token)
    from . import calendar_api, workboard
    tv_, ps5, pc = await asyncio.gather(_probe("tv.status"), _probe("tv.ps5"), _probe("pc.status"))
    files = sorted((p for p in _OUT.rglob("*") if p.is_file()), key=lambda p: -p.stat().st_mtime)[:60] \
        if _OUT.is_dir() else []
    return {"ok": True, "tasks": workboard.tasks(), "approvals": approvals.pending(),
            "canvases": [{k: c[k] for k in ("id", "title", "kind", "at")} for c in workboard.canvases()],
            "files": [{"path": str(p.relative_to(_OUT)), "size": p.stat().st_size, "at": p.stat().st_mtime}
                      for p in files],
            "devices": {"phone": hub.connection_count > 0, "pc": bool(pc.get("ok")),
                        "tv": tv_.get("power") if tv_.get("ok") else "unreachable",
                        "ps5": ps5.get("ps5") if ps5.get("ok") else "unreachable",
                        "google": calendar_api.is_connected()}}


@app.get("/phone/app/canvas/{canvas_id}")
async def app_canvas(canvas_id: str, x_mimir_token: str | None = Header(default=None)) -> dict:
    require_token(x_mimir_token)
    from . import workboard
    c = next((c for c in workboard.canvases() if c["id"] == canvas_id), None)
    if not c:
        raise HTTPException(status_code=404, detail="no such canvas")
    return c


@app.get("/phone/app/file")
async def app_file(path: str, x_mimir_token: str | None = Header(default=None)) -> FileResponse:
    require_token(x_mimir_token)
    f = (_OUT / path).resolve()
    if _OUT.resolve() not in f.parents or not f.is_file():  # no ../ out of files/out
        raise HTTPException(status_code=404, detail="no such file")
    return FileResponse(f)


@app.get("/pc/poll")
async def pc_poll(x_mimir_token: str | None = Header(default=None)) -> dict:
    """The PC helper's long-poll (via Funnel, so it works on any network)."""
    require_token(x_mimir_token)
    return {"commands": await pc_link.poll()}


@app.post("/pc/result")
async def pc_result(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    require_token(x_mimir_token)
    pc_link.result(await _body_json(request))
    return {"ok": True}


@app.get("/pc/live/poll")
async def pc_live_poll(x_mimir_token: str | None = Header(default=None)) -> dict:
    """The live Claude session's channel (voice/live_channel.py) waits here
    for his "live: ..." messages."""
    require_token(x_mimir_token)
    return {"messages": await discord_bot.live_poll(25)}


@app.post("/pc/live/reply")
async def pc_live_reply(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    require_token(x_mimir_token)
    text = str((await _body_json(request)).get("text") or "").strip()
    asyncio.create_task(discord_bot.send_owner(f"**Claude (live)**\n{text or '(empty reply)'}"))
    return {"ok": True}


@app.post("/pc/approve")
async def pc_approve(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    """Claude Code on the PC wants to run a command (voice/approve_hook.py).
    The first call DMs him Approve / Deny; each call waits at most 25s so it
    fits through Funnel, and the hook asks again until he decides."""
    require_token(x_mimir_token)
    body = await _body_json(request)
    request_id = str(body.get("id") or "")
    if not request_id:
        return {"decision": "deny"}
    return {"decision": await approvals.ask(request_id, f"Claude ({body.get('project') or '?'}) wants to run",
                                            str(body.get("detail") or ""), 25)}


@app.post("/pc/restart")
async def pc_restart(x_mimir_token: str | None = Header(default=None)) -> dict:
    """Deploys restart the gateway by exiting: systemd (Restart=always) is back in
    3 s, so a deploy needs no sudo password anywhere."""
    require_token(x_mimir_token)
    asyncio.get_running_loop().call_later(0.5, os._exit, 0)
    return {"ok": True, "restarting": True}


@app.post("/pc/claude/digest")
async def claude_digest(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    """The PC's list of his Claude sessions with each one's last reply, pushed
    when one changes, so Mimir can answer "what was X doing?" with the PC off."""
    require_token(x_mimir_token)
    sessions = (await _body_json(request)).get("sessions") or []
    store().put("pc_sessions_digest", {"at": _now(), "sessions": sessions[:20]})
    return {"ok": True}


@app.post("/pc/claude/done")
@app.post("/claude/done")
async def claude_done(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    """The PC finished a Claude Code task. Mimir tells him, in the same thread."""
    require_token(x_mimir_token)
    body = await _body_json(request)
    store().log_event("claude", body)
    status = "finished" if body.get("ok") else "failed"
    if body.get("direct"):  # he talked to Claude directly: relay it word for word
        asyncio.create_task(discord_bot.send_owner(
            f"**Claude ({body.get('project')})**\n{body.get('result') or '(no reply)'}"))
        return {"ok": True}
    asyncio.create_task(discord_bot.send_auto(
        f"**Claude ({body.get('project')}) {status}:**\n{str(body.get('result') or '(no report)')[:1800]}"))
    return {"ok": True}


@app.get("/state")
async def get_state(x_mimir_token: str | None = Header(default=None)) -> dict:
    require_token(x_mimir_token)
    return {
        "todos": store().get("todos", []),
        "reminders": store().get("reminders", []),
        "quota": store().recent_events("doomscroll", 10),
    }


@app.post("/tools/todo")
async def add_todo(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    tool_caller(x_mimir_token)
    body = await _body_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "missing text"}
    todo = {"id": uuid.uuid4().hex[:8], "text": text, "done": False, "created_at": _now()}
    todos = store().get("todos", [])
    todos.append(todo)
    store().put("todos", todos)
    return {"ok": True, "todo": todo}


@app.post("/tools/todo/{todo_id}/complete")
async def complete_todo(todo_id: str, x_mimir_token: str | None = Header(default=None)) -> dict:
    tool_caller(x_mimir_token)
    todos = store().get("todos", [])
    for todo in todos:
        if todo.get("id") == todo_id:
            todo["done"] = True
            store().put("todos", todos)
            return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/tools/reminder")
async def add_reminder(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
    tool_caller(x_mimir_token)
    body = await _body_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "missing text"}
    reminder = {
        "id": uuid.uuid4().hex[:8],
        "text": text,
        "when": body.get("when"),
        "created_at": _now(),
    }
    reminders = store().get("reminders", [])
    reminders.append(reminder)
    store().put("reminders", reminders)
    return {"ok": True, "reminder": reminder}


@app.post("/tools/{tool_path:path}")
async def call_tool(
    tool_path: str, request: Request, x_mimir_token: str | None = Header(default=None)
) -> dict:
    caller = tool_caller(x_mimir_token)
    args = await _body_json(request)
    name = tool_path.replace("/", ".")
    if caller == "brain":
        refused = await _brain_may(name, args)
        if refused:
            log.info("TOOL %s refused for the brain: %s", name, refused)
            return {"ok": False, "error": refused}
    return await run_tool(name, args)


def _event_route(kind: str):
    async def handler(request: Request, x_mimir_token: str | None = Header(default=None)) -> dict:
        require_token(x_mimir_token)
        body = await _body_json(request)
        if kind == "notification":
            # Log the verdict alongside the event: the digest later filters on
            # `classification`, so storing the raw notification without it would
            # leave the proactive loop unable to tell signal from noise.
            verdict = notifications.classify(body)
            store().log_event(kind, {**body, **verdict})
            return {"ok": True, **verdict}
        store().log_event(kind, body)
        if kind == "pc_game":
            delivered = await hub.push({"type": "pc_game", **body})
            text = _game_event_text(body)
            if text and _due("game:" + str(body.get("event"))):
                asyncio.create_task(discord_bot.send_auto(text))
            return {"ok": True, "delivered": delivered}
        return {"ok": True}

    return handler


for _kind in ("doomscroll", "notification", "pc_game", "pc_alert_seen"):
    app.post(f"/events/{_kind}")(_event_route(_kind))
# The PC reports via Funnel, which publishes only /phone and /pc.
app.post("/pc/events/pc_game")(_event_route("pc_game"))
