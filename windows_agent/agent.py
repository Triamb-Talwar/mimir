"""
Mimir Windows Tool Agent.

Runs on the Windows host to inspect and control Windows processes. Hermes /
companion can stay in WSL and call this agent over local HTTP.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psutil
import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "windows_agent.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("mimir-windows-agent")

TOKEN = os.environ.get("MIMIR_SHARED_TOKEN", "dev-mimir-token-change-me")
COMPANION_URL = os.environ.get("MIMIR_COMPANION_URL", "http://127.0.0.1:8645")
COMPANION_LAN_URL = os.environ.get("MIMIR_COMPANION_LAN_URL", "http://192.168.1.13:8645/pc")
HOST = os.environ.get("MIMIR_WINDOWS_AGENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("MIMIR_WINDOWS_AGENT_PORT", "8765"))
STATE_PATH = Path(os.environ.get("MIMIR_PC_STATE_PATH", DATA_DIR / "pc_game_state.json"))
TICK_SECONDS = int(os.environ.get("MIMIR_PC_TICK_SECONDS", "10"))
DAILY_QUOTA_SECONDS = int(os.environ.get("MIMIR_PC_DAILY_QUOTA_SECONDS", "7200"))
GRACE_SECONDS = int(os.environ.get("MIMIR_PC_GRACE_SECONDS", "1800"))

# --- The negotiable band, and the wall at the end of it ------------------
#
# The old behaviour closed games the moment used_seconds passed the quota, with
# no idea whether it was a Tuesday or a long weekend with the day's work already
# done. That was the actual complaint. So the quota is now the point where Mimir
# starts a CONVERSATION rather than the point where it pulls the plug: it can
# grant bounded extensions when the reasoning holds up.
#
# HARD_CEILING_SECONDS is the part that is not a conversation. It lives here, in
# the executor, and deliberately NOT in the agent's prompt -- a prompt can be
# argued with by a determined person at 1am, and this is a system built to
# overrule exactly that person. Every extension is clamped against it, so the
# worst case of a fully persuaded agent is still the ceiling.
HARD_CEILING_SECONDS = int(os.environ.get("MIMIR_PC_HARD_CEILING_SECONDS", "14400"))  # 4h
# 2026-10-24, Triamb: the 4h ceiling is the NORMAL day, not a wall. A cheat
# day (POST /games/cheat_day, granted by Mimir after weighing his history on
# the Pi) raises it for today only. The executor still enforces whatever
# today's ceiling is, so games still close at the line.
#: Longest single extension. Bounded on purpose: it keeps this a repeated
#: conversation instead of a one-shot switch that hands over the whole evening.
MAX_EXTENSION_SECONDS = int(os.environ.get("MIMIR_PC_MAX_EXTENSION_SECONDS", "2700"))  # 45m
#: After this many grants in one day, asking again is itself the signal.
MAX_EXTENSIONS_PER_DAY = int(os.environ.get("MIMIR_PC_MAX_EXTENSIONS_PER_DAY", "3"))
WARN_AT_SECONDS = int(os.environ.get("MIMIR_PC_WARN_AT_SECONDS", "600"))
FINAL_WARN_SECONDS = int(os.environ.get("MIMIR_PC_FINAL_WARN_SECONDS", "300"))
ACK_WINDOW_SECONDS = int(os.environ.get("MIMIR_PC_ACK_WINDOW_SECONDS", "180"))
CLOSE_DELAY_SECONDS = int(os.environ.get("MIMIR_PC_CLOSE_DELAY_SECONDS", "120"))

GAME_PROCESSES = {
    name.strip().lower()
    for name in os.environ.get(
        "MIMIR_GAME_PROCESSES",
        "steam.exe,steamwebhelper.exe,RiotClientServices.exe,VALORANT-Win64-Shipping.exe,EpicGamesLauncher.exe,FortniteClient-Win64-Shipping.exe,cs2.exe",
    ).split(",")
    if name.strip()
}
CLIENT_PROCESSES = {
    name.strip().lower()
    for name in os.environ.get(
        "MIMIR_CLIENT_PROCESSES",
        "steam.exe,steamwebhelper.exe,RiotClientServices.exe,EpicGamesLauncher.exe",
    ).split(",")
    if name.strip()
}

APP_ALIASES = {
    "steam": os.environ.get("MIMIR_STEAM_PATH", r"C:\Program Files (x86)\Steam\Steam.exe"),
    "notepad": "notepad.exe",
}

app = FastAPI(title="Mimir Windows Tool Agent")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def today_key() -> str:
    now = datetime.now()
    return f"{now.year}-{now.month}-{now.day}"


def require_token(x_mimir_token: str | None) -> None:
    if TOKEN and x_mimir_token != TOKEN:
        raise HTTPException(status_code=401, detail="bad token")


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {
            "date": today_key(),
            "used_seconds": 0,
            "grace_used": False,
            "grace_started_at": None,
            "warned": False,
            "blocked_until": None,
            "last_user_visible_warning_at": None,
            "final_warned_at": None,
            "close_delay_until": None,
            "granted_seconds": 0,
            "extensions": [],
            "events": [],
        }
    try:
        with STATE_PATH.open("r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    if state.get("date") != today_key():
        return {
            "date": today_key(),
            "used_seconds": 0,
            "grace_used": False,
            "grace_started_at": None,
            "warned": False,
            "blocked_until": None,
            "last_user_visible_warning_at": None,
            "final_warned_at": None,
            "close_delay_until": None,
            "granted_seconds": 0,
            "extensions": [],
            "events": [],
        }
    state.setdefault("used_seconds", 0)
    state.setdefault("grace_used", False)
    state.setdefault("grace_started_at", None)
    state.setdefault("warned", False)
    state.setdefault("blocked_until", None)
    state.setdefault("last_user_visible_warning_at", None)
    state.setdefault("final_warned_at", None)
    state.setdefault("close_delay_until", None)
    state.setdefault("granted_seconds", 0)
    state.setdefault("extensions", [])
    state.setdefault("events", [])
    return state


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(exist_ok=True)
    with STATE_PATH.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def log_event(state: dict[str, Any], event: str, payload: dict[str, Any]) -> None:
    state.setdefault("events", []).insert(0, {"at": utc_now(), "event": event, **payload})
    state["events"] = state["events"][:100]
    save_state(state)


def running_games() -> list[dict[str, Any]]:
    games: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "exe", "create_time"]):
        try:
            name = (proc.info.get("name") or "").lower()
            exe = str(proc.info.get("exe") or "")
            exe_lower = exe.lower()
            # Wallpaper Engine lives in steamapps\common but is a tool, not a game.
            is_steam_game = ("\\steamapps\\common\\" in exe_lower
                             and "\\wallpaper_engine\\" not in exe_lower)
            is_explicit_game = name in GAME_PROCESSES and name not in CLIENT_PROCESSES
            if is_steam_game or is_explicit_game:
                games.append({
                    "pid": proc.info["pid"],
                    "name": proc.info.get("name"),
                    "display_name": game_display_name(proc.info.get("name"), exe),
                    "exe": exe or None,
                    "create_time": proc.info.get("create_time"),
                })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return games


def game_display_name(process_name: str | None, exe: str) -> str:
    marker = "\\steamapps\\common\\"
    exe_lower = exe.lower()
    if marker in exe_lower:
        tail = exe[exe_lower.index(marker) + len(marker):]
        folder = tail.split("\\", 1)[0].strip()
        if folder:
            return folder
    return process_name or "Unknown game"


def running_apps(limit: int = 120, include_details: bool = False) -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "exe", "create_time", "username"]):
        try:
            item = {
                "pid": proc.info.get("pid"),
                "name": proc.info.get("name"),
                "create_time": proc.info.get("create_time"),
            }
            if include_details:
                item["exe"] = proc.info.get("exe")
                item["username"] = proc.info.get("username")
            apps.append(item)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if len(apps) >= limit:
            break
    return apps


def send_companion_event(event: str, payload: dict[str, Any]) -> None:
    # At home his router can't resolve the Funnel name: fall back to the LAN.
    for url in (COMPANION_URL, COMPANION_LAN_URL):
        try:
            httpx.post(
                f"{url}/events/pc_game",
                headers={"X-Mimir-Token": TOKEN},
                json={"event": event, **payload},
                timeout=5,
            ).raise_for_status()
            return
        except Exception as exc:
            log.warning("companion event via %s failed: %s", url, exc)


def show_windows_warning(message: str) -> None:
    # Use a Windows toast (corner notification) — NOT a modal popup. A modal
    # dialog steals focus and can yank you out of a fullscreen game mid-fight;
    # a toast never grabs focus or minimizes the game.
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null; "
        "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$x=$t.GetElementsByTagName('text'); "
        "$x.Item(0).AppendChild($t.CreateTextNode('Mimir')) | Out-Null; "
        f"$x.Item(1).AppendChild($t.CreateTextNode({json.dumps(message)})) | Out-Null; "
        "$toast=[Windows.UI.Notifications.ToastNotification]::new($t); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Mimir').Show($toast);"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
            close_fds=True,
        )
    except Exception as exc:
        log.warning("windows warning failed: %s", exc)


def has_recent_ack(state: dict[str, Any], now_ts: float) -> bool:
    raw = state.get("last_user_visible_warning_at")
    if not raw:
        return False
    try:
        return now_ts - float(raw) <= ACK_WINDOW_SECONDS
    except (TypeError, ValueError):
        return False


def foreground_pid() -> int | None:
    """PID of the window that currently has focus, or None if it cannot be read.

    Needed because "the process exists" and "he is playing" are different
    things. CS2 left open in the background burned quota at the same rate as an
    actual match, so a game sitting in a menu while its owner worked in another
    window counted as play. That is both wrong and the fastest way to make the
    quota feel arbitrary and worth ignoring.

    Uses the Win32 API directly through ctypes; psutil has no concept of window
    focus.
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:
        # Never let this break counting: unknown focus is handled by the caller.
        return None


def focused_games(games: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The subset of running games that actually has focus.

    Returning ALL games when focus is unreadable is deliberate: failing closed
    (counting) is the safe direction for a quota. Failing open would hand out
    unlimited game time to anyone whose focus check happened to error.
    """
    if not games:
        return []
    focus = foreground_pid()
    if focus is None:
        return games
    return [g for g in games if int(g.get("pid", -1)) == focus]


def close_game_processes(names: list[str] | None = None) -> list[dict[str, Any]]:
    targets = {name.lower() for name in names} if names else GAME_PROCESSES
    steam_game_pids = {int(game["pid"]) for game in running_games()} if names is None else set()
    closed: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            pid = int(proc.info["pid"])
            if name not in targets and pid not in steam_game_pids:
                continue
            closed.append({"pid": proc.info["pid"], "name": proc.info.get("name")})
            try:
                proc.send_signal(signal.SIGTERM)
            except Exception:
                proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return closed


def ceiling(state: dict[str, Any]) -> int:
    """Today's ceiling: 4h normally, higher only on a cheat day."""
    return max(HARD_CEILING_SECONDS, int(state.get("ceiling_seconds") or 0))


def effective_quota(state: dict[str, Any]) -> int:
    """Today's allowance: the base quota plus whatever has been granted, never
    above the hard ceiling.

    Extensions RAISE THE ALLOWANCE rather than rewinding `used_seconds`. That
    distinction is the whole point: `used_seconds` stays a truthful record of
    time actually played, so the ceiling can be enforced against reality. The
    old /games/grace rewound the clock, which quietly made any ceiling
    unenforceable -- you could rewind forever and nothing would ever notice.
    """
    if state.get("ceiling_seconds"):   # cheat day: the whole raised ceiling is his
        return ceiling(state)
    granted = max(0, int(state.get("granted_seconds", 0)))
    return min(DAILY_QUOTA_SECONDS + granted, ceiling(state))


def grant_extension(state: dict[str, Any], minutes: int, reason: str) -> dict[str, Any]:
    """Grant a bounded extension, clamped to the ceiling. Refusals are data, not
    exceptions -- the caller (Mimir) needs to be able to explain *why* it said no.
    """
    requested = max(0, int(minutes)) * 60
    if requested <= 0:
        return {"ok": False, "granted_minutes": 0, "reason_refused": "asked for zero time"}

    used = int(state.get("used_seconds", 0))
    prior = list(state.get("extensions", []))
    if len(prior) >= MAX_EXTENSIONS_PER_DAY:
        return {
            "ok": False,
            "granted_minutes": 0,
            "reason_refused": (
                f"already extended {len(prior)}x today (limit {MAX_EXTENSIONS_PER_DAY}); "
                "asking a fourth time is itself the answer"
            ),
            "extensions_today": prior,
        }

    capped = min(requested, MAX_EXTENSION_SECONDS)
    current = effective_quota(state)
    headroom = ceiling(state) - max(current, used)
    if headroom <= 0:
        return {
            "ok": False,
            "granted_minutes": 0,
            "reason_refused": (
                f"today's ceiling of {ceiling(state) // 3600}h reached; only a cheat "
                "day (pc.cheat_day) raises it"
            ),
            "hard_ceiling_seconds": ceiling(state),
            "used_seconds": used,
        }

    granted = min(capped, headroom)
    state["granted_seconds"] = max(0, int(state.get("granted_seconds", 0))) + granted
    entry = {
        "at": utc_now(),
        "minutes": granted // 60,
        "requested_minutes": requested // 60,
        "reason": reason or "(none given)",
    }
    state.setdefault("extensions", []).append(entry)
    # Re-arm the warn/grace cycle so the next boundary is announced properly
    # instead of the watcher going straight to closing.
    state["grace_used"] = False
    state["grace_started_at"] = None
    state["close_delay_until"] = None
    state["final_warned_at"] = None
    state["warned"] = False
    return {
        "ok": True,
        "granted_minutes": granted // 60,
        "requested_minutes": requested // 60,
        "clamped": granted < requested,
        "extension": entry,
        "extensions_today": state["extensions"],
    }


def status_payload() -> dict[str, Any]:
    state = load_state()
    games = running_games()
    allowance = effective_quota(state)
    remaining = max(0, allowance - int(state.get("used_seconds", 0)))
    return {
        "ok": True,
        "date": state["date"],
        "running_games": games,
        "used_seconds": state["used_seconds"],
        "quota_seconds": allowance,
        "base_quota_seconds": DAILY_QUOTA_SECONDS,
        "granted_seconds": int(state.get("granted_seconds", 0)),
        "extensions_today": state.get("extensions", []),
        "extensions_left": max(0, MAX_EXTENSIONS_PER_DAY - len(state.get("extensions", []))),
        "hard_ceiling_seconds": ceiling(state),
        "cheat_day": bool(state.get("ceiling_seconds")),
        "at_hard_ceiling": int(state.get("used_seconds", 0)) >= ceiling(state),
        "remaining_seconds": remaining,
        "grace_used": state["grace_used"],
        "grace_started_at": state["grace_started_at"],
        "grace_seconds": GRACE_SECONDS,
        "blocked_until": state["blocked_until"],
        "tracked_processes": sorted(GAME_PROCESSES),
        "client_processes": sorted(CLIENT_PROCESSES),
        "events": state.get("events", [])[:20],
    }


def watcher_loop() -> None:
    log.info("watcher active for: %s", ", ".join(sorted(GAME_PROCESSES)))
    while True:
        state = load_state()
        games = running_games()

        # Only time spent WITH THE GAME IN FOCUS counts. A game left open in
        # the background is not play, and charging for it makes the quota feel
        # arbitrary -- which is how a rule stops being respected.
        playing = focused_games(games)

        if playing:
            state["used_seconds"] = int(state.get("used_seconds", 0)) + TICK_SECONDS
            allowance = effective_quota(state)
            remaining = allowance - state["used_seconds"]
            names = sorted({str(game["name"]) for game in playing})

            if state.get("blocked_until"):
                closed = close_game_processes()
                payload = {
                    "games": names,
                    "closed": closed,
                    "blocked_until": state.get("blocked_until"),
                }
                log_event(state, "game_blocked", payload)
                send_companion_event("game_blocked", payload)
                save_state(state)
                time.sleep(TICK_SECONDS)
                continue

            if remaining <= WARN_AT_SECONDS and not state.get("warned"):
                state["warned"] = True
                payload = {
                    "games": names,
                    "used_seconds": state["used_seconds"],
                    "quota_seconds": allowance,
                    "remaining_seconds": max(0, remaining),
                }
                log_event(state, "game_warning", payload)
                send_companion_event("game_warning", payload)

            if state["used_seconds"] >= allowance:
                if not state.get("grace_used"):
                    state["grace_used"] = True
                    state["grace_started_at"] = int(time.time())
                    payload = {
                        "games": names,
                        "grace_seconds": GRACE_SECONDS,
                        "message": "Quota hit. Finish this match, then exit.",
                    }
                    log_event(state, "finish_match_grace", payload)
                    send_companion_event("finish_match_grace", payload)
                elif state.get("grace_started_at"):
                    now_ts = time.time()
                    grace_elapsed = now_ts - int(state["grace_started_at"])
                    grace_remaining = GRACE_SECONDS - grace_elapsed
                    if grace_remaining <= FINAL_WARN_SECONDS and not state.get("final_warned_at"):
                        state["final_warned_at"] = int(now_ts)
                        payload = {
                            "games": names,
                            "remaining_seconds": max(0, int(grace_remaining)),
                            "message": "Game grace is almost done. Mimir will close it soon.",
                        }
                        log_event(state, "game_final_warning", payload)
                        send_companion_event("game_final_warning", payload)
                        show_windows_warning(payload["message"])
                    if grace_elapsed >= GRACE_SECONDS:
                        if not has_recent_ack(state, now_ts):
                            delay_until = state.get("close_delay_until")
                            if not delay_until:
                                state["close_delay_until"] = int(now_ts + CLOSE_DELAY_SECONDS)
                                payload = {
                                    "games": names,
                                    "delay_seconds": CLOSE_DELAY_SECONDS,
                                    "message": "Mimir did not verify a recent warning was seen, so game close is delayed briefly.",
                                }
                                log_event(state, "close_delayed_no_ack", payload)
                                send_companion_event("game_close_pending", payload)
                                show_windows_warning(payload["message"])
                                save_state(state)
                                time.sleep(TICK_SECONDS)
                                continue
                            if now_ts < float(delay_until):
                                time.sleep(TICK_SECONDS)
                                continue
                            log_event(
                                state,
                                "close_after_unacked_delay",
                                {"games": names, "delay_seconds": CLOSE_DELAY_SECONDS},
                            )
                        closed = close_game_processes()
                        payload = {
                            "games": names,
                            "closed": closed,
                            "used_seconds": state["used_seconds"],
                            "quota_seconds": DAILY_QUOTA_SECONDS,
                        }
                        log_event(state, "game_blocked", payload)
                        send_companion_event("game_blocked", payload)
                        state["close_delay_until"] = None

            save_state(state)

        time.sleep(TICK_SECONDS)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "mimir-windows-agent", "time": utc_now()}


@app.get("/games/status")
def games_status(x_mimir_token: str | None = Header(default=None)) -> dict[str, Any]:
    require_token(x_mimir_token)
    return status_payload()


@app.post("/games/grace")
def games_grace(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    state = load_state()
    # Genuinely GRANT more game time — not a no-op. Give back `extra_minutes`
    # of quota and fully re-arm the grace/close cycle, so an already-running
    # grace (which the old code ignored, letting the watcher close the game)
    # actually gets extended.
    extra_minutes = int(payload.get("extra_minutes", 30) or 30)
    # Delegates to the same clamped path as /games/extend rather than rewinding
    # used_seconds, which is what this used to do. Rewinding the clock destroyed
    # the record of time actually played, so any ceiling became unenforceable --
    # call it enough times and the day resets forever. Extensions now raise the
    # allowance instead, leaving used_seconds truthful.
    outcome = grant_extension(state, extra_minutes, str(payload.get("reason") or "manual"))
    save_state(state)
    log_event(state, "manual_grace_extend", {
        "reason": payload.get("reason", "manual"),
        "requested_minutes": extra_minutes,
        "granted_minutes": outcome.get("granted_minutes", 0),
        "refused_because": outcome.get("reason_refused"),
    })
    result = status_payload()
    result.update(outcome)
    if outcome["ok"]:
        send_companion_event("game_time_extended", {
            "games": [game["name"] for game in running_games()],
            "extra_minutes": outcome["granted_minutes"],
            "remaining_seconds": result.get("remaining_seconds"),
            "message": f"Game time extended by {outcome['granted_minutes']} min.",
        })
    result["extended_by_minutes"] = outcome.get("granted_minutes", 0)
    return result


@app.post("/games/extend")
def games_extend(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Ask for more game time, with a reason.

    Mimir decides *whether* to call this, having weighed the reason. This
    endpoint decides *how much* it is allowed to grant, and that part is not
    negotiable -- it is clamped to MAX_EXTENSION_SECONDS per grant,
    MAX_EXTENSIONS_PER_DAY per day, and HARD_CEILING_SECONDS overall. Putting
    those limits here rather than in the prompt is deliberate: a prompt can be
    talked around by a determined person late at night, and this exists to
    overrule that person.

    A refusal comes back as ok:false with reason_refused, so Mimir can explain
    what it hit rather than just saying no.
    """
    require_token(x_mimir_token)
    state = load_state()
    minutes = int(payload.get("minutes", 30) or 30)
    reason = str(payload.get("reason") or "").strip()
    outcome = grant_extension(state, minutes, reason)
    save_state(state)
    log_event(state, "extension_granted" if outcome["ok"] else "extension_refused", {
        "requested_minutes": minutes,
        "reason": reason or "(none given)",
        "granted_minutes": outcome.get("granted_minutes", 0),
        "refused_because": outcome.get("reason_refused"),
    })
    result = status_payload()
    result.update(outcome)
    if outcome["ok"]:
        send_companion_event("game_time_extended", {
            "games": [game["name"] for game in running_games()],
            "extra_minutes": outcome["granted_minutes"],
            "reason": reason,
            "remaining_seconds": result.get("remaining_seconds"),
            "message": f"Extended by {outcome['granted_minutes']} min.",
        })
    return result


@app.post("/games/cheat_day")
def games_cheat_day(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Raise TODAY's ceiling. Whether he gets one is Mimir's call, made with
    his cheat-day history (kept on the Pi, since this state resets daily)."""
    require_token(x_mimir_token)
    state = load_state()
    # hours = MORE hours from now. As "today's total" it was a trap: Mimir sent 4
    # after he'd already played 4h, which changed nothing.
    hours = max(1, min(24, int(payload.get("hours", 8) or 8)))
    state["ceiling_seconds"] = int(state.get("used_seconds", 0)) + hours * 3600
    state["blocked_until"] = None
    state.update(grace_used=False, grace_started_at=None, close_delay_until=None,
                 final_warned_at=None, warned=False)
    log_event(state, "cheat_day", {"hours": hours, "reason": str(payload.get("reason") or "")})
    save_state(state)
    return {**status_payload(), "ok": True, "ceiling_hours": hours}


@app.post("/games/block")
def games_block(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    state = load_state()
    state["blocked_until"] = payload.get("until") or "today"
    closed = close_game_processes()
    log_event(
        state,
        "manual_block",
        {"reason": payload.get("reason", "manual"), "closed": closed},
    )
    return status_payload()


@app.post("/games/close")
def games_close(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    names = payload.get("processes")
    closed = close_game_processes(names if isinstance(names, list) else None)
    state = load_state()
    log_event(state, "manual_close", {"closed": closed})
    send_companion_event("game_blocked", {"games": [item["name"] for item in closed], "closed": closed})
    return {"ok": True, "closed": closed, "status": status_payload()}


@app.post("/alerts/ack")
def alert_ack(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    state = load_state()
    state["last_user_visible_warning_at"] = int(time.time())
    log_event(state, "pc_alert_seen", {"payload": payload})
    return {"ok": True, "last_user_visible_warning_at": state["last_user_visible_warning_at"]}


@app.get("/apps/running")
def apps_running(
    include_details: bool = False,
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    return {"ok": True, "apps": running_apps(include_details=include_details)}


@app.post("/apps/open")
def apps_open(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    alias = str(payload.get("alias") or payload.get("app") or "").lower().strip()
    command = APP_ALIASES.get(alias)
    if not command:
        return {"ok": False, "error": f"unknown app alias {alias or '<empty>'}"}
    try:
        subprocess.Popen([command], close_fds=True)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "opened": alias, "command": command}
    return {"ok": True, "opened": alias, "command": command}


@app.post("/focus/mode")
def focus_mode(
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    require_token(x_mimir_token)
    mode = str(payload.get("mode") or "study").lower()
    state = load_state()
    actions: dict[str, Any] = {}
    if mode in {"study", "work", "sleep"}:
        actions["closed_games"] = close_game_processes()
    log_event(state, "focus_mode", {"mode": mode, "actions": actions})
    return {"ok": True, "mode": mode, "actions": actions, "status": status_payload()}


@app.post("/screen/{action}")
def screen_action(
    action: str,
    payload: dict[str, Any] = Body(default={}),
    x_mimir_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Mimir's hands on this screen (screen.py). shot returns a PNG as base64; every
    other action is refused once he has moved the mouse himself (he took over)."""
    import base64

    import screen
    require_token(x_mimir_token)
    if action == "shot":
        s = screen.screenshot(full=bool(payload.get("full")))
        return {"ok": True, "png_b64": base64.b64encode(s["png"]).decode(), "width": s["width"],
                "height": s["height"], "scale": 1 if payload.get("full") else screen.SCALE,
                "took_over": screen.took_over()}
    if action == "elements":
        try:
            return {"ok": True, "elements": screen.elements()}
        except Exception as exc:  # noqa: BLE001 — UI Automation can fail on some windows
            return {"ok": False, "error": f"couldn't read the window's elements: {exc}"}
    if action == "release":  # he says carry on: forget where Mimir left the mouse
        screen._last_cursor = None
        return {"ok": True}
    if screen.took_over():
        return {"ok": False, "took_over": True,
                "error": "he moved the mouse, so he has taken over the PC: stop, tell him where you got to, ask"}
    try:
        if action == "click":
            screen.click(int(payload["x"]), int(payload["y"]), str(payload.get("button") or "left"),
                         bool(payload.get("double")))
        elif action == "type":
            screen.type_text(str(payload.get("text") or ""))
        elif action == "key":
            screen.key(str(payload.get("key") or ""))
        elif action == "scroll":
            screen.scroll(int(payload.get("amount") or -3))
        else:
            return {"ok": False, "error": "action: shot|elements|click|type|key|scroll|release"}
    except (KeyError, ValueError) as exc:
        return {"ok": False, "error": f"bad input: {exc}"}
    return {"ok": True}


def _port_is_taken(host: str, port: int) -> bool:
    import socket
    with socket.socket() as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(("127.0.0.1" if host == "0.0.0.0" else host, port)) == 0


if __name__ == "__main__":
    # Single-instance guard: whoever owns the port owns the counting. A second
    # copy (autostart racing a manual start) must not tick the same state file.
    if _port_is_taken(HOST, PORT):
        log.error(
            "another Mimir Windows agent already owns %s:%s — exiting rather than "
            "double-counting game time", HOST, PORT,
        )
        raise SystemExit(0)
    threading.Thread(target=watcher_loop, daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
