"""Tasks and canvases for the Mimir app (Duet-style, 2026-12-20).

The brain records each multi-step job here: a plan of steps, a one-line result per
step, the one question it is blocked on, and the files it made. The app shows it
live (Tasks tab) and replies go to that task's own brain thread. Canvas = a page
the brain draws (HTML/SVG/Markdown) that the app renders.
"""
import time
import uuid
from typing import Any

from .phone_hub import hub
from .state import store

STATUSES = ("working", "needs_input", "ready", "stopped", "done")
STEP_STATES = ("todo", "working", "done", "failed")
_TASKS, _CANVASES = "app_tasks", "app_canvases"
MAX_CANVASES = 30  # ponytail: newest 30 kept in the kv store; a table if he wants history


def tasks() -> list[dict]:
    return sorted(store().get(_TASKS, {}).values(), key=lambda t: -t["updated"])


def canvases() -> list[dict]:
    return store().get(_CANVASES, [])


async def _save(t: dict) -> dict:
    t["updated"] = time.time()
    all_ = store().get(_TASKS, {})
    all_[t["id"]] = t
    store().put(_TASKS, all_)
    await hub.push({"type": "task", "task": t})
    return {"ok": True, "task": t}


def _find(args: dict) -> dict | None:
    return store().get(_TASKS, {}).get(str(args.get("id") or ""))


def _step(t: dict, args: dict) -> dict | None:
    """By index (0-based) or by name; an unknown name appends a new step."""
    steps = t["steps"]
    if isinstance(args.get("index"), int) and 0 <= args["index"] < len(steps):
        return steps[args["index"]]
    name = str(args.get("name") or "").strip()
    if not name:
        return None
    for s in steps:
        if s["name"].lower() == name.lower():
            return s
    steps.append({"name": name, "status": "todo", "result": ""})
    return steps[-1]


async def run(name: str, args: dict[str, Any]) -> dict:
    if name == "task.create":
        title = str(args.get("title") or "").strip()
        steps = args.get("steps") or []
        if not title or not isinstance(steps, list):
            return {"ok": False, "error": "give title, and steps as a list of names (plus brief, channel)"}
        t = {"id": uuid.uuid4().hex[:8], "title": title, "brief": str(args.get("brief") or ""),
             "channel": str(args.get("channel") or "Everything"), "status": "working", "question": "",
             "steps": [{"name": str(s), "status": "todo", "result": ""} for s in steps],
             "files": [], "created": time.time()}
        return await _save(t)
    if name == "task.list":
        return {"ok": True, "tasks": [{k: t[k] for k in ("id", "title", "status", "question", "channel")}
                                      for t in tasks()]}
    if name == "canvas.show":
        body = str(args.get("html") or args.get("markdown") or "")
        if not body:
            return {"ok": False, "error": "give html (a full page or a fragment; SVG ok) or markdown"}
        c = {"id": uuid.uuid4().hex[:8], "title": str(args.get("title") or "Canvas"),
             "kind": "markdown" if args.get("markdown") and not args.get("html") else "html",
             "body": body, "task": str(args.get("task") or ""), "at": time.time()}
        store().put(_CANVASES, [c, *canvases()][:MAX_CANVASES])
        await hub.push({"type": "canvas", "canvas": {k: c[k] for k in ("id", "title", "kind", "at")}})
        return {"ok": True, "canvas": c["id"], "note": "shown on his Canvas tab"}
    t = _find(args)
    if not t:
        return {"ok": False, "error": "unknown task id (task.list shows them)"}
    if name == "task.step":
        s = _step(t, args)
        if not s:
            return {"ok": False, "error": "give index or name"}
        st = str(args.get("status") or "done")
        s["status"] = st if st in STEP_STATES else "done"
        s["result"] = str(args.get("result") or s["result"])
        if t["status"] in ("needs_input", "ready"):  # he answered or it resumed: the old question is stale
            t.update(status="working", question="")
        return await _save(t)
    if name == "task.ask":
        t.update(status="needs_input", question=str(args.get("question") or ""))
        return await _save(t)
    if name == "task.file":
        t["files"].append({"name": str(args.get("name") or ""), "path": str(args.get("path") or ""),
                           "url": str(args.get("url") or "")})
        return await _save(t)
    if name == "task.done":
        st = str(args.get("status") or "ready")
        t.update(status=st if st in STATUSES else "ready", question=str(args.get("question") or ""),
                 summary=str(args.get("summary") or t.get("summary") or ""))
        return await _save(t)
    return {"ok": False, "error": f"unknown {name}; task.create|step|ask|file|done|list, canvas.show"}


async def settle(since: float, reply: str) -> None:
    """End of a brain turn: a task it left 'working' is ready for his review, with the
    reply's first line as its summary. Code, because models forget task.done (2026-12-21)."""
    line = next((l.strip("*# ").strip() for l in reply.splitlines() if l.strip()), "")[:200]
    for t in tasks():
        if t["status"] == "working" and t.get("created", 0) >= since:
            t.update(status="ready", summary=t.get("summary") or line)
            for st in t["steps"]:
                if st["status"] == "working":
                    st["status"] = "done"
            await _save(t)
