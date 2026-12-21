"""Mimir's tools, for both brains (Claude Code and the opencode backup): a thin
pass-through to the gateway as a stdio MCP server, with the brain's own token
so the gateway's taps apply. Stdlib only."""
import json
import os
import sys
import urllib.request

GATEWAY = os.environ.get("MIMIR_GATEWAY_URL", "http://127.0.0.1:8645")
TOKEN = os.environ.get("MIMIR_BRAIN_TOKEN") or os.environ.get("MIMIR_SHARED_TOKEN", "")


def call(name: str, args: dict) -> str:
    req = urllib.request.Request(
        f"{GATEWAY}/tools/{name.replace('.', '/')}", json.dumps(args or {}).encode(),
        {"Content-Type": "application/json", "X-Mimir-Token": TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=210) as r:
            return r.read().decode()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": f"gateway unreachable: {exc}"})


def generic(prefix: str | None):
    def route(a):
        name = a.get("tool", "")
        if prefix and ("." not in name or (prefix == "pc" and name.startswith("screen."))):
            name = f"{prefix}.{name}"  # pc screen.look -> pc.screen.look (it was "unknown", 2026-12-21)
        return call(name, a.get("args") or {})
    return route


def obj(props: dict, required: list[str] = ()) -> dict:
    return {"type": "object", "properties": props, "required": list(required)}


S = {"type": "string"}
GENERIC = obj({"tool": S, "args": {"type": "object"}}, ["tool"])
ACTION = obj({"action": S, "args": {"type": "object"}}, ["action"])

# name: (description, input schema, route)
TOOLS = {
    "mimir": (
        "Pi tools (always work, no device needed); result JSON, ok:true = done. "
        "policy.get|block|unblock {package?,site?}|set_quota {minutes}|set_lockdown {start_hour,end_hour}|"
        "extend_today {minutes,reason}|grant_exception {minutes,reason}|set_debug_lock {on} · "
        "limits.today {total_minutes,reason} · usage.today · config.get {key?}|config.set {key,value} · "
        "task.create {title,steps:[names],brief?,channel?}|step {id,index|name,result,status?}|ask {id,question}|file {id,name,path|url}|done {id,summary,status?:ready|done|stopped}|list "
        "(any job with 3+ steps: create it first, one-line results per step, then ALWAYS task.done {summary: what you did}; he watches it in the app) · "
        "canvas.show {title,html|markdown,task?} (draw a page on his Canvas tab: charts, diagrams, plans, mockups; HTML/SVG, self-contained, no external scripts) · "
        "web.search {query} · remind {at:'YYYY-MM-DDTHH:MM',text,action?:{tool,args}} (action = run that tool at the time)|reminder.list|reminder.cancel {id} · "
        "todo.add {text,due?}|todo.list|todo.done {id} · calendar.today|upcoming {hours}|next|busy_now|add {summary,start,end}|delete {id} · "
        "tools.define_shortcut {name,url_template,description}|list_shortcuts|delete_shortcut|propose {purpose,trigger?,sketch?} · "
        "shortcut.<name> {params}.",
        GENERIC, generic(None)),
    "phone": (
        "Phone tools {tool,args}; ok:true = done. Quick: phone.look {question?} · media {action:play|pause|toggle|next|previous|status} · "
        "notifications {action:list|reply|dismiss,key?,text?} · calendar {action:list|add} · volume {stream,level|delta} · dnd {on} · "
        "battery · screen_time {package?} (Android's own on-screen minutes today) · torch {on} · alarm {hour,minute,label?} · timer {seconds,label?} · open {package?|url?} · brightness {level} · "
        "navigate {destination,mode?} · play_media {query,package?} · sms_draft|call_draft {phone,message?} · contact_lookup {name} · "
        "foreground_app · status · update_app · shizuku.shell {command,grep?,expect?} (phone terminal, fast and exact: skill devices). Screen (skill screen-driving): describe_screen, tap_id, tap_element, tap_text, "
        "type_text, press_key, swipe, scroll, back, home, wait {ms}.",
        GENERIC, generic("phone")),
    "pc": (
        "PC tools {tool,args}; need the PC awake. status · history · request_extension {minutes,reason} · cheat_day {hours,reason} · "
        "close · open_app · running_apps · claude {project|session,task} · claude_sessions · wake · "
        "screen.look {question} · screen.click {target | x,y, button?, double?} · screen.type {text} · "
        "screen.key {key:'ctrl+l'} · screen.scroll {amount} · screen.release (drive his PC screen like a person: "
        "look first, click by naming the target, look again to check; if he moves the mouse it refuses: stop and ask). "
        "Skills game-time, claude-handoff.",
        GENERIC, generic("pc")),
    "tv": (
        "Living-room TV. action: status|power_on|power_off|volume_up|volume_down|mute|play_pause|home|back|volume {steps}|app {name}|ps5 (is the PS5 on, in rest or off).",
        ACTION, lambda a: call(f"tv.{a['action']}", a.get("args") or {})),
    "spotify": (
        "Spotify playback. action: play {query,kind?:track|album|artist|playlist,device?}|pause|resume {device?}|next|previous|volume {percent}|now_playing|playlists|devices. device = name or type (TV, Computer); only devices in `devices` can play.",
        ACTION, lambda a: call(f"spotify.{a['action']}", a.get("args") or {})),
    "memory": (
        "Long-term memory. action: remember {fact} (durable fact or preference about him) | forget {text} (drop lines containing it) | day {date:YYYY-MM-DD} (that day's log).",
        obj({"action": {"enum": ["remember", "forget", "day"]}, "fact": S, "text": S, "date": S}, ["action"]),
        lambda a: call(f"memory.{a.pop('action')}", a)),
    "whatsapp_send": (
        "Send a WhatsApp message by contact name or phone number, one reliable step (skill whatsapp). ok:true = sent.",
        obj({"contact": S, "phone": S, "text": S}, ["text"]),
        lambda a: call("phone.whatsapp_send", a)),
    "operator_run_steps": (
        "Batch up to 15 phone steps [{tool,args}]; stops at first failure; observe_after:true adds a screen read.",
        obj({"steps": {"type": "array", "items": GENERIC}, "observe_after": {"type": "boolean"}}, ["steps"]),
        lambda a: call("operator.run_steps", {"steps": a["steps"], "observe_after": a.get("observe_after", False)})),
    "operator_ask_user": (
        "Popup on his phone, waits ~3 min for his typed answer. For missing info or approving a sensitive action.",
        obj({"prompt": S, "kind": {"enum": ["question", "confirmation"]}}, ["prompt"]),
        lambda a: call("operator.ask_user", {"prompt": a["prompt"], "kind": a.get("kind", "question")})),
    "lessons_add": (
        "Save a lesson the moment an approach fails or he corrects you: 'When <situation>: <what failed>, do <what worked> instead.'",
        obj({"text": S}, ["text"]), lambda a: call("lessons.add", {"text": a["text"]})),
    "lessons_list": (
        "List all saved lessons (relevant ones are already injected each turn).",
        obj({}), lambda a: call("lessons.list", {})),
}


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def handle(msg: dict) -> None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return  # notification
    if method == "initialize":
        result = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "mimir", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (d, s, _) in TOOLS.items()]}
    elif method == "tools/call":
        name, args = msg["params"]["name"], dict(msg["params"].get("arguments") or {})
        text = TOOLS[name][2](args) if name in TOOLS else json.dumps({"ok": False, "error": f"no tool {name}"})
        result = {"content": [{"type": "text", "text": text}]}
    elif method == "ping":
        result = {}
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no {method}"}})
        return
    send({"jsonrpc": "2.0", "id": mid, "result": result})


if __name__ == "__main__":
    for line in sys.stdin:
        if line.strip():
            handle(json.loads(line))
