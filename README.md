# Mimir

**A personal AI agent that runs on a Raspberry Pi and operates my Android phone, Windows PC and TV from
one chat message, while enforcing my own screen-time and game-time limits in code, so even a
persuaded model can't talk its way past them.**

Most "AI agents" are a prompt with tools attached. Mimir is built around the harder question: how do you
give an agent real control of your devices and still keep it safe? The limits and approvals live in the
executor, not in the prompt.

I designed and directed it and wrote most of the code with Claude Code. It is a single-user project,
not a product.

## What it has done

Examples from my own use, each from a single message:

- Connected the phone to a Bluetooth soundbar and started Spotify, reading the screen step by step.
- Opened the Gallery, picked an image, edited it with the built-in tools and saved a copy. It then
  offered to save the steps as a routine, and the repeat run took about 90 seconds instead of about 3
  minutes.

Behind that: about 6,000 lines of gateway code, about 9,000 lines across the Flutter and Kotlin app, and
a test suite of 260 tests that passes on this repository.

## How it works

```
 Phone (Flutter + Kotlin app) --WebSocket-->  Gateway (FastAPI, Raspberry Pi)  <--Discord DMs--> me
   AccessibilityService, Shizuku               rules, limits, memory, tools, approvals
                                                  |                |
                                       HTTP + token                 `claude -p` brain
                                                  |
                                   Windows agent (game time, apps)  +  Claude Code sessions on the PC
```

- **Escalating phone control.** Deep links first, then the accessibility tree, then a vision model on a
  screenshot, then real touch input through Shizuku behind an allowlist. Routines that worked can be
  saved and replayed.
- **Hard limits in code.** Quotas and ceilings are enforced by the gateway and the Windows agent. The
  agent can't edit the files that enforce them.
- **Approval walls.** Irreversible or outward actions (changing limits, unblocking apps for good,
  deploying) wait for a tap on Discord. `/freeze` is a kill switch.
- **Verify before "done".** Tool results carry what actually happened, and a Stop hook stops the agent
  from ending a turn on an unverified device action.
- **Evals from real mistakes** and **untrusted-input rules**: screen text, web pages and emails are data,
  never instructions.
- **Coding hand-off.** The PC polls the Pi, so it works when the PC moves between Wi-Fi and a hotspot,
  and Claude Code sessions can build and test new tools on a branch. Deploys need approval and roll back
  automatically if unhealthy.

## Tech stack

Python, FastAPI, SQLite, Flutter and Dart, Kotlin (accessibility service), Tailscale, the Discord API,
Claude Code in print mode (with an opencode-based fallback), Whisper for voice notes, systemd on a
Raspberry Pi.

## Repository layout

| Path | What |
|---|---|
| `gateway/` | The gateway: tools, limits, memory, Discord bot, notifications, TV, Spotify |
| `mimir_app/` | Flutter app plus Kotlin accessibility service for the phone |
| `windows_agent/` | PC agent: game-time quota with a hard ceiling, app control |
| `voice/` | Voice helper and the Claude Code hand-off and approval hooks |
| `brain/` | Agent persona, skills and hooks. `AGENTS.md`, `MEMORY.md` and `SELF.md` are samples |
| `tests/` | The gateway test suite |
| `docs/` | Vision, architecture, and two root-cause write-ups |

## Demo

A short demo clip is coming. I'll add screenshots once I can capture them without personal data on
screen.

## How to run

You need a Raspberry Pi (or any Linux host), an Android phone, Tailscale, a Discord bot token and a
Claude subscription or API key.

1. Copy each `.env.example` (`gateway/`, `brain/`, `windows_agent/`) to `.env` and fill in your values.
2. Run the gateway on the host, the Windows agent on your PC, and install the Android app.
3. Run the tests: `pip install -r gateway/requirements.txt && pytest tests`.

The IPs and hostnames in this repository are placeholders. This is a reference implementation of the
design, not a one-command install.

## Honest limits

- It is built for one person and one set of devices. I have not hardened it for anyone else.
- Some banking apps flag the accessibility service that makes phone control possible as malware, and I
  haven't solved that.
- Android device-owner mode (anti-bypass) is optional and not enabled by default, and a voice-model
  fine-tune is incomplete.
- It has gone through three architecture rebuilds (WSL, native Windows, then the Pi), and it stalled for
  weeks once because the model sat outside the always-on loop. Both are written up in `docs/`.
- No uptime or multi-user numbers exist, and I make no claims about either.
