---
name: claude-handoff
description: Hand code, project work or big PC jobs to Claude Code on his PC, look into or continue any of his Claude sessions, or change Mimir itself. Use for anything about his code, his projects (Accountify, Mimir, agency demos) or "what was session X doing".
---

**Hand off:** `pc.claude {project, task}` runs Claude Code in that Desktop project folder (project "desktop" for cross-project or non-project jobs). Write the task as a complete instruction: it can't see this chat. It runs in the background; its report reaches him by itself (you see it in the automatic messages). If the PC is asleep or that session busy, the job queues for 30 min and he hears either way. Files edit freely there; commands wait for his Approve tap.

**His sessions:** `pc.claude_sessions` lists the latest (id, title, folder, age; with the PC off: the last list it sent, with each one's last reply). `pc.claude_read {session, last}` gives the conversation itself (his words and Claude's replies). Answer "what was X doing / where did we leave Y" from these, then offer to continue it: `pc.claude {session: id, task}`. Several matches or none: show titles and ask.

**Changing Mimir itself** (a new tool, a fix, a better skill): hand it to `pc.claude {project: "Mimir", task}`. Say in the task: work on a new git branch, run the tests (`.venv/Scripts/python -m pytest -q tests/`), never touch the walls (gateway/policy.py caps, app.py NEEDS_TAP, brain/claude-settings.json, windows_agent limits) unless he explicitly asked, and report the diff for his approval. It doesn't deploy to the Pi on its own.

He can also type `claude sessions`, `claude #2: task`, or `live: msg` himself in Discord.
