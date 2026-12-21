# Mimir

A personal AI agent that runs on a Raspberry Pi and acts on my Android phone, Windows PC, TV and
accounts. I talk to it from my phone; it carries out multi-step jobs end to end, and it enforces my own
screen-time and game-time limits in code, so even a persuaded model can't talk its way past them.

This is a single-user personal project, not a product. I designed and directed it, and wrote most of
the code with Claude Code. Nothing here is hosted; you run it on your own devices.

## What it does

- **Drives the phone.** An Android accessibility service reads the screen and taps, types and opens
  apps. The agent escalates through deep links, then the accessibility tree, then a vision model on a
  screenshot, then real touch input through Shizuku, behind an allowlist. Routines that worked can be
  saved and replayed.
- **Runs jobs end to end.** One message can open an app, work through its screens and verify the
  result. A multi-step job becomes a task with a plan, progress lines and a final summary.
- **Hands coding jobs to Claude Code.** The PC polls the Pi, so it works when the PC moves between
  Wi-Fi and a hotspot. Approvals arrive as Discord Approve/Deny buttons.
- **Enforces limits it can't be argued out of.** The Windows agent warns, grants bounded extensions
  and closes games at a hard ceiling. That ceiling lives in the executor, not in the prompt.
- **Triages notifications** (ignore, show, or temporary unlock), keeps a memory of durable facts,
  controls a Samsung TV and Spotify, and reads voice notes through Whisper.
- **Upgrades itself behind approval.** It hands a missing tool to Claude on the PC, which builds it on a
  branch with tests; deploys need an approval tap and roll back automatically if unhealthy.

## Architecture

```
 Phone (Flutter + Kotlin app) --WebSocket-->  Gateway (FastAPI, Raspberry Pi)  <--Discord DMs--> me
   AccessibilityService, Shizuku               rules, limits, memory, tools, approvals
                                                  |                |
                                       HTTP + token                 `claude -p` brain
                                                  |
                                   Windows agent (game time, apps)  +  Claude Code sessions on the PC
```

Networking is Tailscale. The brain is Claude Code in print mode, with an opencode-based fallback on a
cheaper model.

## Safety design

- **Hard limits live in code.** Quotas and ceilings are enforced by the gateway and the Windows agent.
  The agent can't edit the files that enforce them, by design.
- **Approval walls.** Irreversible or outward actions (changing limits, unblocking apps for good,
  deploying) wait for an explicit tap. `/freeze` is a kill switch that turns all tools off.
- **Verify before "done".** Results carry what actually happened, and a Stop hook blocks the agent
  from ending a turn on an unverified device action.
- **Evals from real mistakes.** A small eval set is built from failures the agent actually made.
- **Untrusted input.** Screen text, web pages, emails and files are data, never instructions.
- **Auth.** Shared-token auth with constant-time comparison; the Windows agent is meant to bind to
  loopback or a private network only.

## Repository layout

| Path | What |
|---|---|
| `gateway/` | FastAPI gateway: tools, limits, memory, Discord bot, notifications, TV, Spotify |
| `mimir_app/` | Flutter app plus Kotlin accessibility service for the phone |
| `windows_agent/` | PC agent: game-time quota with a hard ceiling, app control |
| `voice/` | Voice helper and the Claude Code hand-off and approval hooks |
| `brain/` | Agent persona, skills and hooks. `AGENTS.md`, `MEMORY.md` and `SELF.md` here are samples |
| `tests/` | Gateway test suite |
| `docs/` | Vision, architecture, and two root-cause write-ups |
| `scripts/` | Deploy and auth helpers |

## Demo

A short demo clip is coming. Screenshots will be added once I can capture them without personal data
on screen.

## Running it

You need your own Raspberry Pi (or any Linux host), an Android phone, Tailscale, a Discord bot token
and a Claude subscription or API key. Copy each `.env.example` to `.env` and fill in your own values.
The IPs and hostnames in this repo are placeholders. This is a reference implementation of the design,
not a one-command install.

## Status

Personal and evolving. It has run on my own devices, but I haven't hardened it for anyone else's. Some
features (for example Android device-owner mode) are built but not enabled by default, and a voice-model
fine-tune is incomplete.
