"""Mimir's helper on the PC: ears, voice, and a Claude Code handoff.

    POST /stt     body = audio bytes (a Discord voice note) -> {"text": "..."}
    POST /tts     {"text": "..."}                           -> audio/ogg (opus)
    POST /claude  {"project": "accountify", "task": "..."}  -> {"started": true}
                  runs the real Claude Code (his subscription, unmodified) in
                  Desktop/<project> in the background, one resumable session
                  per project, then POSTs the result to the Pi's /claude/done.

The Pi's Discord bot calls this over the tailnet. When the PC is off the call
fails and Mimir answers in text: voice is a bonus, never a dependency.
Token-gated with the same shared token as the gateway.

    voice\\run_voice.ps1    (sets the espeak paths and runs this with uv)
"""

import base64
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import soundfile as sf
from faster_whisper import WhisperModel

from mimir_voice import SAMPLE_RATE, Voice

HERE = Path(__file__).parent
PORT = int(os.environ.get("MIMIR_VOICE_PORT", "8770"))
#: Longest stretch worth speaking (~25s, inside the model's context). A longer
#: reply is spoken up to the last full sentence that fits; the rest stays text.
MAX_TTS_CHARS = 400


def speakable(text: str) -> str:
    if len(text) <= MAX_TTS_CHARS:
        return text
    cut = text[:MAX_TTS_CHARS]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[:end + 1] if end > 0 else cut


def _token() -> str:
    env = HERE.parent / "gateway" / ".env"
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith("MIMIR_SHARED_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("MIMIR_SHARED_TOKEN missing from gateway/.env")


TOKEN = _token()
CLAUDE = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude.exe")
PROJECTS = Path.home() / "Desktop"
# The Pi's public address (Funnel). The PC hops between home wifi and his
# phone's hotspot, and PC Tailscale sticks after reboots, so neither the LAN nor
# the tailnet reaches the Pi reliably. Funnel publishes /pc for exactly this.
PUBLIC = os.environ.get("MIMIR_PUBLIC_URL", "https://your-host.your-tailnet.ts.net")
# At home his router can't resolve the Funnel name, so the Pi's LAN address is
# the fallback; the relay moves to whichever one last worked.
PI_URLS = [f"{PUBLIC}/pc", os.environ.get("MIMIR_PI_LAN_URL", "http://192.168.1.13:8645/pc")]
PI_URL = PI_URLS[0]
SESSIONS = HERE / "claude_sessions.json"  # project -> Claude session id (gitignored)
_busy: set[str] = set()


#: Not a folder: the whole Desktop, one long-lived session that sees every
#: project. For talking to Claude and cross-project work; a named project
#: still gets its own focused session.
SUPER = "desktop"


#: Commands (and web fetches) wait for his Approve / Deny on Discord instead of
#: being refused outright: approve_hook.py asks the Pi, the Pi DMs him buttons.
#: A file, so background sessions the Desktop session dispatches use it too.
APPROVALS = str(HERE / "approvals.json")


def _session_files() -> list[Path]:
    return sorted((Path.home() / ".claude" / "projects").glob("*/*.jsonl"),
                  key=lambda f: f.stat().st_mtime, reverse=True)


def messages(path: Path, last: int = 10) -> list[dict]:
    """The conversation as plain turns: his words and Claude's replies, no tool
    noise. Session files are Claude Code's internal format, so this reads only
    the stable bits (type, message.content) and skips anything else."""
    turns = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("user", "assistant") or d.get("isMeta"):
            continue
        c = d.get("message", {}).get("content")
        parts = [c] if isinstance(c, str) else [p.get("text", "") for p in c or []
                                                 if isinstance(p, dict) and p.get("type") == "text"]
        text = "\n".join(p for p in parts if p and not p.lstrip().startswith("<")).strip()
        if text:
            turns.append({"who": "Triamb" if d["type"] == "user" else "Claude", "at": d.get("timestamp", "")[:16],
                          "text": text[:1500]})
    return turns[-last:]


def recent_sessions(limit: int = 10, with_last: bool = False) -> list[dict]:
    """His latest Claude Code sessions, any project, newest first, so he can
    pick one from Discord ("claude sessions", then "claude #2: ...")."""
    out = []
    for f in _session_files()[:limit]:
        data = f.read_bytes()
        titles = re.findall(rb'"aiTitle":("(?:[^"\\]|\\.)*")', data)
        cwd = re.search(rb'"cwd":("(?:[^"\\]|\\.)*")', data)
        if cwd:
            s = {"id": f.stem, "cwd": json.loads(cwd.group(1)),
                 "title": json.loads(titles[-1]) if titles else "(untitled)",
                 "age_minutes": int((time.time() - f.stat().st_mtime) // 60)}
            if with_last:
                said = [m for m in messages(f, 6) if m["who"] == "Claude"]
                s["last_reply"] = said[-1]["text"][:400] if said else ""
            out.append(s)
    return out


def _claude(project: str, task: str, direct: bool = False, session: dict | None = None) -> None:
    """One Claude Code turn in Desktop/<project>, resumed per project so it
    remembers the work and skips re-reading his whole setup (~53k tokens), or
    in a session he picked. acceptEdits: it may edit files; anything else
    waits for his tap on Discord (APPROVALS)."""
    sessions = json.loads(SESSIONS.read_text()) if SESSIONS.exists() else {}
    if direct:
        task = ("[Triamb is messaging you from Discord through Mimir, reading on his phone: "
                "keep replies short and plain. Commands you run wait for his Approve tap.]\n" + task)
    cwd = Path(session["cwd"]) if session else PROJECTS if project == SUPER else PROJECTS / project
    base = [CLAUDE, "-p", task, "--output-format", "json", "--permission-mode", "acceptEdits",
            "--settings", APPROVALS]
    label = session["title"] if session else project
    env = {**os.environ, "MIMIR_APPROVE_URL": f"{PI_URL}/approve",
           "MIMIR_SHARED_TOKEN": TOKEN, "MIMIR_PROJECT": label}
    if session:
        attempts = ([*base, "--resume", session["id"]],)
    elif project in sessions:
        attempts = ([*base, "--resume", sessions[project]], base)  # a stale id fails; start fresh
    else:
        attempts = (base,)
    try:
        for cmd in attempts:
            out = subprocess.run(cmd, cwd=cwd, capture_output=True, env=env,
                                 text=True, encoding="utf-8", timeout=2700)  # 45 min: a render + his taps ran past 30 (2026-11-10)
            if out.returncode == 0:
                break  # a stale session id fails; the second pass starts fresh
        data = json.loads(out.stdout)
        if data.get("session_id") and not session:
            sessions[project] = data["session_id"]
            SESSIONS.write_text(json.dumps(sessions))
        report = {"project": label, "ok": not data.get("is_error"), "direct": direct,
                  "result": str(data.get("result") or "")[:3000]}
    except Exception as exc:  # noqa: BLE001 -- always report back, never vanish
        report = {"project": label, "ok": False, "direct": direct,
                  "result": f"Claude Code failed to run: {exc}"}
    finally:
        _busy.discard(project)
    _post_pi("/claude/done", report)


# The fine-tuned model once it exists (voice/finetune_modal.py); nano otherwise.
MODEL = os.environ.get("MIMIR_VOICE_MODEL") or (
    "mimir-air-q8.gguf" if (HERE / "mimir-air-q8.gguf").exists() else "nano-q4.gguf")
print(f"[voice] model: {MODEL}")
voice = Voice(str(HERE / MODEL), str(HERE / "decoder-int8.onnx"),
              str(HERE / "mimir_ref_codes.npy"), str(HERE / "mimir_ref.txt"))
ears = WhisperModel("small.en", device="cpu", compute_type="int8")
_lock = threading.Lock()  # one model call at a time; the PC is also for gaming


def to_ogg(wav) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, wav, SAMPLE_RATE, format="WAV")
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
         "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1"],
        input=buf.getvalue(), capture_output=True, check=True,
    ).stdout


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 (stdlib naming)
        if self.headers.get("X-Mimir-Token") != TOKEN:
            return self._reply(401, b'{"error":"bad token"}')
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/claude/sessions":
            return self._reply(200, json.dumps({"sessions": recent_sessions()}).encode())
        if self.path == "/deploy":
            body = json.loads(data or b"{}")
            branch = str(body.get("branch") or "")
            if not re.fullmatch(r"mimir-self/[\w.-]+", branch):
                return self._reply(400, b'{"error":"branch must be mimir-self/<name>"}')
            threading.Thread(target=_deploy, args=(branch, bool(body.get("allow_walls"))), daemon=True).start()
            return self._reply(200, json.dumps({"started": True, "branch": branch}).encode())
        if self.path == "/claude/read":
            body = json.loads(data or b"{}")
            f = next((p for p in _session_files() if p.stem == str(body.get("session") or "")), None)
            if f is None:
                return self._reply(404, b'{"error":"no session with that id on this PC"}')
            last = max(1, min(int(body.get("last") or 10), 40))
            return self._reply(200, json.dumps({"session": f.stem, "messages": messages(f, last)}).encode())
        if self.path == "/claude" and json.loads(data or b"{}").get("session"):
            body = json.loads(data)
            task = str(body.get("task") or "").strip()
            picked = next((s for s in recent_sessions(50) if s["id"] == body["session"]), None)
            if not task or picked is None:
                return self._reply(400, b'{"error":"need a task and a recent session id"}')
            if picked["id"] in _busy:
                return self._reply(409, b'{"error":"already working in that session"}')
            _busy.add(picked["id"])
            threading.Thread(target=_claude, args=(picked["id"], task, bool(body.get("direct")), picked),
                             daemon=True).start()
            return self._reply(200, json.dumps({"started": True, "title": picked["title"]}).encode())
        if self.path == "/claude":
            body = json.loads(data or b"{}")
            project = str(body.get("project") or "").strip()
            task = str(body.get("task") or "").strip()
            # A bare folder name on the Desktop, nothing else on the PC.
            known = project == SUPER or (project == Path(project).name and (PROJECTS / project).is_dir())
            if not task or not project or not known:
                names = [SUPER] + sorted(d.name for d in PROJECTS.iterdir() if (d / ".git").exists())
                return self._reply(400, json.dumps({"error": "need a task and one of these projects",
                                                    "projects": names}).encode())
            if project in _busy:
                return self._reply(409, json.dumps({"error": f"already working on {project}"}).encode())
            _busy.add(project)
            threading.Thread(target=_claude, args=(project, task, bool(body.get("direct"))),
                             daemon=True).start()
            return self._reply(200, json.dumps({"started": True, "project": project}).encode())
        try:
            with _lock:
                if self.path == "/stt":
                    segments, _ = ears.transcribe(io.BytesIO(data), beam_size=1,
                                                  condition_on_previous_text=False,
                                                  initial_prompt="Mimir, brother.")
                    text = " ".join(s.text.strip() for s in segments).strip()
                    return self._reply(200, json.dumps({"text": text}).encode())
                if self.path == "/tts":
                    text = speakable(str(json.loads(data).get("text") or "").replace("*", "").strip())
                    if not text:
                        return self._reply(400, b'{"error":"nothing to speak"}')
                    return self._reply(200, to_ogg(voice.say(text)), "audio/ogg")
        except Exception as exc:  # noqa: BLE001 -- report, never crash the server
            return self._reply(500, json.dumps({"error": str(exc)}).encode())
        self._reply(404, b'{"error":"unknown path"}')

    def log_message(self, fmt, *args) -> None:  # quieter than the default
        print(f"[voice] {self.path} {args[1] if len(args) > 1 else ''}")


LOCAL = {"agent": "http://127.0.0.1:8765", "helper": f"http://127.0.0.1:{PORT}"}


def _run_command(cmd: dict) -> None:
    """One call from the Pi, run against our own localhost services."""
    headers = {"X-Mimir-Token": TOKEN}
    body = None
    if "json" in cmd:
        body = json.dumps(cmd["json"]).encode()
        headers["Content-Type"] = "application/json"
    elif "b64" in cmd:
        body = base64.b64decode(cmd["b64"])
    req = urllib.request.Request(LOCAL[cmd["target"]] + cmd["path"], data=body,
                                 method=cmd["method"], headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            status, raw, ctype = r.status, r.read(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        status, raw, ctype = exc.code, exc.read(), exc.headers.get("Content-Type", "")
    except Exception as exc:  # noqa: BLE001 -- the Pi must always get an answer
        status, raw, ctype = 502, json.dumps({"error": str(exc)}).encode(), "application/json"
    out: dict = {"id": cmd["id"], "status": status}
    if "json" in ctype:
        out["json"] = json.loads(raw or b"{}")
    else:
        out["b64"] = base64.b64encode(raw).decode()
    _post_pi("/result", out)


def _post_pi(path: str, payload: dict) -> None:
    req = urllib.request.Request(f"{PI_URL}{path}", data=json.dumps(payload).encode(),
                                 headers={"X-Mimir-Token": TOKEN, "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=30).close()
    except OSError as exc:
        print(f"[relay] could not answer the Pi: {exc}")


def relay_forever() -> None:
    """Hold a long-poll open to the Pi; run whatever it hands back. This is
    how the Pi reaches the PC on any network without the PC opening a port."""
    global PI_URL
    while True:
        req = urllib.request.Request(f"{PI_URL}/poll", headers={"X-Mimir-Token": TOKEN})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                commands = json.load(r).get("commands", [])
        except Exception as exc:  # noqa: BLE001 -- offline, asleep, DNS: try the other address
            print(f"[relay] poll via {PI_URL} failed: {exc.__class__.__name__}")
            PI_URL = PI_URLS[(PI_URLS.index(PI_URL) + 1) % len(PI_URLS)]
            time.sleep(5)
            continue
        for cmd in commands:
            threading.Thread(target=_run_command, args=(cmd,), daemon=True).start()


BACKUP_DIR = Path.home() / "Desktop" / "Mimir" / "pi_backup"


def _backup_once() -> None:
    """Pull the Pi's backup (.env, DB, brain memory) to a dated folder, keep 7.
    The Pi's SD card is the only other copy of all of it."""
    for base in PI_URLS:
        req = urllib.request.Request(f"{base}/backup", headers={"X-Mimir-Token": TOKEN})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
        except Exception as exc:  # noqa: BLE001 -- try the other address
            print(f"[backup] {base} failed: {exc.__class__.__name__}")
            continue
        folder = BACKUP_DIR / time.strftime("%Y%m%d-%H%M")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pi_backup.tgz").write_bytes(data)
        for old in sorted(p for p in BACKUP_DIR.iterdir() if p.is_dir())[:-7]:
            shutil.rmtree(old, ignore_errors=True)
        print(f"[backup] saved {len(data)} bytes to {folder}")
        return


def backup_forever() -> None:
    while True:
        _backup_once()
        time.sleep(24 * 3600)


REPO = HERE.parent
#: Mimir's walls: a self-upgrade touching these deploys only if his tap said so.
WALLS = ("gateway/policy.py", "gateway/tools.py", "gateway/app.py", "brain/claude-settings.json",
         "brain/verify_hook.py",
         "windows_agent/", "mimir_app/android/", "scripts/deploy_pi.sh", "voice/voice_server.py")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=120)


def _deploy(branch: str, allow_walls: bool) -> None:
    """Merge a Claude-built mimir-self/* branch (fast-forward only) and run the
    health-checked deploy. He already tapped Approve on the Pi for this."""
    def done(ok: bool, text: str) -> None:
        _post_pi("/claude/done", {"project": "Mimir deploy", "ok": ok, "direct": True, "result": text[:3000]})
    try:
        changed = _git("diff", "--name-only", f"HEAD...{branch}").stdout.split()
        walls = [f for f in changed if f.startswith(WALLS)]
        if walls and not allow_walls:
            return done(False, f"Not deployed: {branch} touches Mimir's walls ({', '.join(walls)}). "
                               "It needs an approval that says allow_walls.")
        merged = _git("merge", "--ff-only", branch)
        if merged.returncode:
            return done(False, f"Couldn't merge {branch}: {merged.stderr.strip()[-500:]}")
        bash = shutil.which("bash") or "C:/Program Files/Git/bin/bash.exe"
        out = subprocess.run([bash, "scripts/deploy_pi.sh"], cwd=REPO, capture_output=True, text=True, timeout=900)
        log = (out.stdout + out.stderr).strip()[-1500:]
        if out.returncode:
            _git("reset", "--hard", "ORIG_HEAD")  # back to before the merge; the Pi rolled itself back
        done(out.returncode == 0, f"{'Deployed' if out.returncode == 0 else 'Deploy FAILED, rolled back'}: "
                                  f"{branch} ({len(changed)} files)\n{log}")
    except Exception as exc:  # noqa: BLE001 -- always report back
        done(False, f"Deploy of {branch} crashed: {exc}")


def digest_forever() -> None:
    """So Mimir knows what every Claude session was doing even when this PC is
    off: when a session file changed, send the Pi the list with each one's last
    reply. Ten-minute mtime checks are a few stat() calls; the files are only
    read when something changed (he games here, no real background work)."""
    sent_for = 0.0
    while True:
        try:
            newest = max((f.stat().st_mtime for f in _session_files()[:1]), default=0.0)
            if newest > sent_for:
                _post_pi("/claude/digest", {"sessions": recent_sessions(15, with_last=True)})
                sent_for = newest
        except Exception as exc:  # noqa: BLE001 -- never kill the helper over a digest
            print(f"[digest] failed: {exc}")
        time.sleep(600)


def start_agent_if_missing() -> None:
    """The game-time agent sometimes fails to start at logon (2026-10-28: the
    helper came up, the agent didn't, so game limits were off all day). Check
    ONCE, after logon has settled, and relaunch it hidden if it isn't there.
    No periodic checks: he games on this PC and doesn't want background work."""
    time.sleep(90)
    try:
        urllib.request.urlopen(f"{LOCAL['agent']}/health", timeout=5).close()
    except urllib.error.HTTPError:
        return  # it answered (even 401/404): alive
    except OSError:
        print("[agent] not running after logon; starting it")
        subprocess.Popen(["powershell.exe", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                          "-File", str(HERE.parent / "windows_agent" / "run_agent.ps1")],
                         creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    threading.Thread(target=relay_forever, daemon=True).start()
    threading.Thread(target=start_agent_if_missing, daemon=True).start()
    threading.Thread(target=backup_forever, daemon=True).start()
    threading.Thread(target=digest_forever, daemon=True).start()
    print(f"[voice] listening on :{PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
