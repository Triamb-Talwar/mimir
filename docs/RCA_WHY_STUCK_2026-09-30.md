# Why Mimir is stuck: root cause analysis, 2026-09-30

Analysis only. No code, config, device or service was changed.

## TL;DR

The model is not the problem, and neither is cost. The last commit was on
September 4, the first real-use test the same afternoon failed ("nothing reached
my phone… basically nothing works", "I'm not getting to talk to mimir"), and
nothing has happened since. That test failed because of architecture, not bugs.

**The brain is a chat endpoint that only wakes when you type into one screen of
a custom app.** Nothing else ever calls it. Blocking, game limits, nudges and
digests all run without it. When it does wake, it has no memory of you. It
can't see your phone usage and it has no tool to grant you "15 more minutes".
Its replies only land if that one chat screen is open at that moment.

Every assistant the labs shipped this month is built the other way round: an
always-on loop that owns one persistent conversation per person, over a
messaging channel the person already has (WhatsApp, iMessage, SMS, calls,
Slack). Mimir spent four months rebuilding the transport between the phone and
the brain three times (WSL/Hermes, then native Windows, then the Pi). Each
rebuild changed where things run. None of them changed the fact that the brain
is outside the loop.

## 1. What the frontier shipped (Sept 2026)

| Product | How you reach it | Memory | Proactive | Acts on your devices |
|---|---|---|---|---|
| **OpenAI dots** (DevDay, Sept 29) | ChatGPT, Slack, Teams, voice calls; texting "later" | Keeps context between conversations and learns from feedback | "Proactive research" in the background, read-only | Own cloud computer. Custom Rules to allow, require approval for, or block an action |
| **Instinct** (invite-only, viral) | You text it on iMessage/WhatsApp or call it. **No app.** | Email, messages, screen, audio, location | **Texts or calls you first** when something needs doing | Operates a phone and computer the way a human does |
| **Google Remy** (internal) / **Gemini Intelligence** | Gemini | "Learns preferences over time" | "Proactively monitors relevant activity" | Screen automation on the S26/Pixel 10 beta. AppFunctions first, UI automation as the fallback |
| **Meta Muse / Hatch** | Meta apps | Meta ecosystem | Yes | Shopping and web agents |
| **OpenClaw** (open source, 200k+ stars) | A dedicated WhatsApp number (also Telegram, Slack…) | Markdown files: `USER.md`, `SOUL.md`, daily logs, curated `MEMORY.md`. **Sessions persist; replies continue the same session** | **Heartbeat**: a cron wakes the agent every 30 min. It reads `HEARTBEAT.md`, runs **cheap checks first**, calls the LLM only on a real change, and messages you if needed | Your own machine |

The pattern they share, and the one Mimir lacks:

1. **An existing channel.** Nobody makes you open their app to talk to the
   assistant. The OS delivers the message with a buzz and a reply box, for free.
2. **One persistent conversation per person.** Whatever it said at 3pm is still
   in context when you reply at 5pm.
3. **The agent is woken by events and by a heartbeat, not only by you.** Cheap
   deterministic checks gate the expensive LLM call.
4. **A standing file about the user** (goals, rules, preferences) that loads
   into every turn.
5. **Addressed actions before screen-driving.** Google now says it outright
   (AppFunctions before UI automation). This is Mimir's own tool-ladder
   thesis, and **it is the one part Mimir already got right** (whatsapp_send
   takes one call on a cheap model).

## 2. What Mimir actually is today (evidence)

| Path | What the code does | File |
|---|---|---|
| Who calls the brain | **Only** `_handle_chat`, which runs when a `chat` frame arrives from the app | `gateway/app.py`, `gateway/brain.py:chat` |
| Phone quota hit | The Kotlin tick adds 5s, and at `used >= quota` it runs `GLOBAL_ACTION_HOME` and opens MainActivity with `mimir_block_reason`. **Nothing reads that extra.** No event reaches the server or the brain | `MimirAccessibilityService.kt:145-231` |
| Game quota hit | The Windows watcher goes warn → grace → close on timers. The gateway **logs it and rewrites the foreground-notification text**. The brain is never told | `windows_agent/agent.py:439+`, `gateway/app.py:_event_route`, `socket_task.dart` `pc_game` |
| Proactivity | A rule-based "X got in touch" digest every ≥45 min. No LLM. `nudge` overwrites the ongoing notification: no buzz, no reply action | `gateway/proactive.py`, `socket_task.dart` `nudge` |
| Conversation continuity | `ChatScreen` makes a **new session id every time it opens**, so every open is a fresh opencode session with no memory. Messages are kept in widget state only | `chat_screen.dart:38` |
| Reply delivery | The gateway sends one `chat` frame. The task isolate forwards it to the main isolate, which hands it to ChatScreen listeners. If the app was swiped away, or the chat screen is closed, **the reply is dropped silently**. There's no outbox, ack or retry, and `sendJson` swallows errors | `socket_task.dart`, `mimir_client.dart` |
| Phone tools | Run in the **main** isolate (MethodChannels live there). App swiped → every phone tool times out after 30s. The prompt tells the model "Phone tools always work" | `socket_task.dart` header comment, `agent/mimir.md` |
| What the brain knows about you | A persona, tool docs and game-negotiation rules. **Not** your goals, the 4h/1h rules, today's plan, or what counts as productive (Lichess puzzles vs reels). The only memory is `lessons` (operator tips) | `agent/mimir.md`, `gateway/brain.py` |
| What the brain can see | **No tool reads phone usage.** `quota_all_blocklisted` isn't exposed through any phone tool, and doomscroll events are logged but have no read tool. Game usage needs the PC awake | grep: no match in `phone_operator_service.dart` / `MainActivity.kt` |
| What the brain can grant | Only **permanent** policy edits (`policy.unblock`, `set_quota`), and those reach the phone only when the **home screen** is opened. `temporary_unlock_until` exists but only the notification-triage code sets it. There's no "15 minutes, because X" | `policy.py`, `policy_sync.dart`, `home_screen.dart:113` |
| Reminders | Saved, but **no scheduler ever fires them** | `app.py`, `tools.py` |

**Live state today:** PC Tailscale is `NoState` again, and the PC is on
10.97.x (not the home LAN). The Pi doesn't answer on its tailnet or LAN
address. I couldn't verify whether the Pi services are running. Nobody noticed
for 26 days, which says as much as the outage: nothing in your day depends on
Mimir yet.

## 3. Root causes, ranked

### RC1: The brain is outside the loop (architectural, primary)

Mimir is built **request/response**: you ask, it answers. The job you actually
want ("1 hour of reels → a conversation → a reasoned, bounded decision") is
**event-driven**: the world changes, Mimir notices, thinks, and speaks first.
The event producers (Kotlin tick, Windows watcher, notification listener) and
the reasoner (opencode) never connect. Each producer acts on its own with a
hardcoded timer, so the result is exactly your September 4 complaint: "fixed
actions", "I'm not getting to talk to Mimir".

Proof: `grep brain.chat` has one caller. OpenClaw's heartbeat and dots'
proactive research exist to close this gap. Mimir's `proactive.py`
deliberately excludes the LLM ("a model earns its place when there is judgement
to apply"). Judgement is the whole product.

### RC2: No persistent relationship (no conversation, no memory, no user model)

"Reason with Mimir" requires Mimir to remember what you said an hour ago, what
you agreed, and what your goals are. Today:
- Opening chat creates a new session, so there is no continuity.
- An intervention, if the brain ever made one, would have no thread for your
  reply to join.
- There's no `USER.md` equivalent: the 4h gaming ceiling, the 1h phone review,
  "Lichess puzzles are fine", Sundays and friends all live in docs written for
  Claude Code, not in anything the brain loads.

An assistant without memory can't negotiate. It can only obey or refuse, and
that turns it back into the timer you're trying to escape.

### RC3: The conversation channel is the most fragile part, and it's home-built

Every lab lets the OS and a messaging app deliver the message. Mimir delivers
over its own WebSocket, into a Flutter app with two isolates. To reach you, a
reply currently needs **all of the following** to hold:

Pi up → brain up → gateway up → phone Tailscale on (or home LAN) → foreground
service alive → task isolate connected → main isolate alive (not swiped) →
ChatScreen open → correct session.

That's nine links, several of which break in ordinary use: Samsung kills the
main isolate, Tailscale gets toggled off (one of your known bypasses), and
accessibility crashes after every reinstall. Even at 95% per link, the
end-to-end rate is about 63%. The flakiness you feel is the multiplication, not
any one bug. A nudge also can't buzz or take a reply, because it overwrites the
persistent service notification.

Months of fixes (sequential-await bug, stale sockets, dead-host close hang,
isolate hand-offs, compiled host lists) went into this link. It's the one
component every competitor gets for free.

### RC4: The brain is blind and has no hands for its main job

Even if RC1–3 were fixed tonight, a woken brain couldn't do the core task:
- It can't read how long you've been on ExampleSocial or Chrome today.
- It can't grant a **temporary, scoped** exception. It can only rewrite the
  baseline policy permanently, and even that doesn't reach the phone until
  you open the home screen.
- The block screen drops the reason (`mimir_block_reason` is never read), so
  there's no entry point to "talk about this block".

Mimir built addressed tools for **errands** (WhatsApp, maps, media, timers)
and left the **focus** job, which the prompt calls job #1, without a single
addressed read or write.

### RC5: Enforcement and reasoning are two systems with a timer between them

The hard limits (Kotlin `used >= quota`, the Windows grace countdown) were
built first so they'd work offline, and that part is correct. But the LLM was
bolted on beside them, not in front of them. The Sept 8 review lists the
symptoms: warnings auto-acked by the phone, a close that happens anyway,
"seen" meaning "socket received". There's no state machine of the form
*threshold → ask → user replies → decision → executor applies → follow-up*,
so the reasoning has nowhere to plug in.

### RC6: Process. Features were built wide and verified at the unit level, never as the human loop

- Sept 4: **21 commits** covering calendar, shortcuts/self-extension, todos,
  digests, health alerts, policy sync, site blocking and game negotiation.
  146 tests passed. The real-use test that afternoon failed end to end.
- "Done" meant `ok:true` from a tool or a green pytest run. The acceptance test
  that matters ("a limit triggers, I get a message, I reply, it decides, the
  decision is applied") has never been written or run. The Sept 8 review said
  this in its last paragraph, and the work stopped there.
- 4,141 lines of plans and reviews against 9,644 lines of code. Three
  infrastructure migrations. Hardware, IR, TTS voice cloning and an INR 5k
  budget were scoped before the core loop worked once.
- Memory notes marked things ✓ (e.g. "chat 24/7 ✓") that were verified once,
  not in daily use.

Each fix was locally right. Nothing forced the one path you care about to work
before the next feature started.

### RC7: The always-on spine isn't always on

PC Tailscale never autostarts (root cause known; you declined the fix on
Sept 3 because it buffers games). The Pi's DHCP address can move and the
tailnet is the only stable route. Accessibility crashes after reinstall. The
health monitor lives inside the gateway, so it can't report the gateway's own
death, and it reports through the same channel that's broken. Today the Pi is
unreachable and nothing told you.

### Not a root cause: the model

Your memory notes already record this, and the code agrees: deepseek-v4-flash
did a one-call WhatsApp send correctly for about $0.0003. A frontier model
wouldn't fix RC1–RC7. It would reason well inside a loop that never calls it.
Don't upgrade the model to fix this.

## 4. Why "easy and cheap" still fails

The tasks are easy for the **model**. What's hard is everything around the
model, and that's where all the effort went:

| What the task needs | Cost for the model | Mimir today |
|---|---|---|
| Know you've done 60 min of reels | 0 tokens (a counter) | Counted in Kotlin, invisible to the brain |
| Decide whether to interrupt | ~1 cheap call with context | Never called |
| Ask you, with context | ~1 call | No channel that buzzes, no thread |
| Understand "I'm talking to Dipesh" | ~1 call plus memory | No memory, new session |
| Grant 15 min, then follow up | 1 tool call plus a scheduled wake | No tool, no scheduler |

Each row is cheap. Every row is missing a pipe, not intelligence.

## 5. What this implies (direction for discussion, not implemented)

Order matters more than any single choice. Suggested sequence, each step gated
on the previous one working **on your real phone, in daily use**:

1. **Pick a channel you already have.** The laziest robust option is a
   **Telegram bot** on the Pi. It's free. The Pi polls Telegram over the
   internet, so it needs **no Tailscale on the phone**. You get real push with a
   buzz, a reply box, history and voice notes. The Mimir app keeps its real
   job: enforcement and phone tools. It stops being the chat client. (WhatsApp
   like OpenClaw is possible, but unofficial libraries risk the account. Keep
   it as a later option.)
2. **One persistent session per person**, keyed by the Telegram chat and not
   by a screen open. Add a `USER.md`-style profile (goals, the 4h/1h rules,
   what counts as productive, quiet hours) loaded into every turn.
3. **Put the brain in the loop.** The phone posts `threshold_crossed` (app or
   site, minutes, recent apps). The gateway wakes the brain with that context.
   The brain messages you in the same thread and waits for your reply. Keep the
   hard offline limits exactly where they are, as the backstop.
4. **Give it the two missing tools:** `usage.today` (read) and
   `policy.grant_exception {target, minutes, reason}` (a temporary exception,
   pushed and synced immediately, logged, expiring on its own). Add a scheduled
   wake so it can follow up when the exception ends. That same scheduler fires
   reminders.
5. **Heartbeat** every 30 min: cheap checks first, LLM only on change
   (OpenClaw's pattern).
6. **One acceptance test before anything else:** a simulated 1h threshold
   produces a Telegram message, you reply, the decision is applied on the
   phone, and there's a follow-up at expiry. Run it for a week of real use.
   No new features until it holds.

Everything already built (addressed phone tools, native offline enforcement,
Pi hosting, policy on the server) stays. It's the right substrate, and it was
just never wired to the thing that matters.

## Open questions for Triamb

- Is Telegram acceptable as Mimir's conversation channel, or does it have to be
  WhatsApp or the Mimir app?
- When the brain is unreachable, should the offline behaviour stay as the
  current hard timer, or be more lenient?
- Is the Pi currently powered and on the home network? It was unreachable from
  this PC today.

## Follow-up, 2026-10-02: channel and offline decisions

Triamb's answers: he doesn't use Telegram and does use WhatsApp, and any
channel is fine if it's free. He left the offline behaviour to me. The Pi can
be powered on whenever needed.

**WhatsApp is ruled out.** Checked against the official route only, since his
standing rule is official APIs only for accounts:

- The unofficial route is out. That's what OpenClaw uses (Baileys / WhatsApp
  Web), and it runs on his personal number against WhatsApp's terms, so the
  account could be banned.
- The official route is the WhatsApp Cloud API, and it fails on three counts:
  - **Policy.** Since 2026-01-15 Meta prohibits general-purpose AI assistants
    on the Business Platform. Structured support and notification bots are
    allowed; open-ended assistants (ChatGPT, Perplexity) were removed. Mimir
    is exactly the banned category.
  - **Not free.** From 2026-10-01 replies inside the 24h window cost money after
    1,000 free per month. Every message Mimir starts outside that window has
    to be a pre-approved template at about ₹0.115 each, which needs a payment
    method and Meta's approval.
  - **Friction.** It needs a second phone number (or a test number), a public
    HTTPS webhook, and template approvals.

**Offline decision:** keep today's hard limits exactly as they are, as the
backstop. When the brain is reachable it gets the conversation *before* the
backstop fires. When it isn't, the existing on-device timer applies. That's no
new code, and it never fails open.

**Remaining free, official options for the conversation:**

1. **Discord bot DM.** Free with no message limits, AI bots are allowed, the
   phone buzzes and you can reply. The Pi connects out to Discord, so the
   phone needs no Tailscale. Needs the Discord app.
2. **Mimir app done properly.** A real notification with an inline reply box,
   delivered by FCM so it arrives even when the app is killed, with replies
   posted to the Pi over Tailscale Funnel. Nothing new to install on the
   phone, but it adds Firebase and more code.

## Sources

- [OpenAI DevDay 2026 recap](https://openai.com/index/devday-2026-recap/) ·
  [BGR: everything announced at DevDay 2026](https://www.bgr.com/2272332/openai-devday-2026-announcements/) ·
  [Kingy: dots guide](https://kingy.ai/blog/openai-dots-guide/)
- [Axios: the AI assistant race (Sept 20)](https://www.axios.com/2026/09/20/ai-assistant-openai-meta-muse-instinct-grok-apple)
- [The Decoder: Google and Meta race to build personal agents](https://the-decoder.com/google-and-meta-race-to-build-personal-ai-agents-as-anthropic-and-openai-pull-further-ahead/)
- [Instinct](https://instinct.com/) · [Vellum: Instinct breakdown](https://www.vellum.ai/blog/official-instinct-breakdown)
- [Android Developers: The Intelligent OS (AppFunctions, UI automation)](https://android-developers.googleblog.com/2026/02/the-intelligent-os-making-ai-agents.html) ·
  [9to5Google: Gemini app automation on S26](https://9to5google.com/2026/03/12/gemini-android-app-automation-galaxy-s26-rollout/)
- [OpenClaw personal assistant setup](https://docs.openclaw.ai/start/openclaw) ·
  [Inside OpenClaw: heartbeat, memory, sessions](https://entelligence.ai/blogs/openclaw)
