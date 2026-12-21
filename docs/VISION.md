# Mimir vision: from remote control to Jarvis (2026-11-12)

Status: DRAFT plan, agreed in conversation with Triamb on 2026-11-12. Nothing here is built
yet unless marked done. Research behind it: `docs/research/2026-11-09/` and
`docs/research/2026-11-12/`. Score at the start: ~8/10 (see `mimir_state` memory).

## Where we are

The core harness works: Mimir drives the phone (accessibility + Shizuku terminal), TV, PS5
status, soundbar and Spotify, Gmail drafts, calendar, todos, reminders, scroll and game
limits; it verifies its own actions (Stop hook), saves routines, writes lessons, and
upgrades itself through Claude Code on the PC behind his taps. Tested 2026-11-10: email
triage, calendar add/delete, TV, soundbar in 70 s, a Gallery meme edit (3 min, then 90 s
the second time), the first self-upgrade (weather brief).

What stops it being Jarvis: it only acts when asked, it is slow (every message is a full
Sonnet turn), it sees only what it asks for, it forgets what isn't in one memory file,
too many approval taps, no voice, and nothing tells him when it is down (2026-11-12: home
Wi-Fi died and Mimir went silent with no warning).

## The areas a Jarvis covers

| Area | What it does | Today |
|---|---|---|
| Awareness | Knows where he is, what he's doing on phone/PC/TV, what's coming, how his day is going | Only when it asks |
| Speaking first | "Leave in 10", "you owe X a reply", "3 h of gaming", odd spending | Morning brief, game warnings |
| Messages | One inbox (WhatsApp, Gmail, SMS, Discord, LinkedIn): triage, drafts in his voice, who he owes, follow-ups, birthdays | Gmail + notification read |
| Calls and voice | Takes calls, talks while he drives, wake word, Android Auto | None |
| Life admin | Bills, renewals, subscriptions, deadlines, document vault, orders, travel plans (he pays) | Reminders, todos |
| Money | Spending from bank/UPI SMS, budget, subscriptions, Accountify payouts | None |
| Health and habits | Sleep, gym, diet, screen-time coaching, mood, tapering plans | Hard limits only |
| Growth | Interview prep, job pipeline, reading list, video summaries, revision | Video fetch |
| His businesses | Accountify (installs, reviews, crashes), agency (pipeline, delivery, invoices), content brands, job hunt | Agency started 2026-11-10 |
| Home and devices | TV, soundbar, PS5, PC, later lights/AC; context routines ("arrive home") | Good, on command |
| Fun | What to watch/play, meetups, gifts | None |
| Second brain | Capture anything by voice; recall anything | MEMORY.md |
| Safety | Scams, account security, backups, device health, "no movement after a fall" | None |
| Acting for him | Books, reschedules, replies, inside limits he sets | Drafts only |
| Improving itself | Weekly review of its failures, proposes upgrades | Lessons, routines, upgrades on request |

## Seven building blocks (build these, not 50 features)

1. **Context feed**: phone, PC, calendar, location, notifications, music into one live "now" record in SQLite.
2. **Proactive engine**: triggers plus judgement (worth saying? good moment?). Silent by default.
3. **Unified inbox**: every message source in one table, through official routes.
4. **Memory and second brain**: searchable store (FTS + vectors) plus an Obsidian view he can read and edit.
5. **Reach**: accounts through official APIs, each with a trust level.
6. **Voice**.
7. **Trust tiers**: auto / one tap per plan / always a tap.

## Three speeds

| Speed | Handles | Who | Time |
|---|---|---|---|
| Reflex | Enforcing agreed rules (block, swap reels for a playlist, mute) | Rules on the phone | ms, no LLM |
| Routine | Known jobs (soundbar, TV off, meme edit, brief) | Saved routines picked by a cheap fast model | 2-10 s |
| Thinking | New problems, research, sales, building | Sonnet on the Pi, Claude Code on the PC | minutes |

## Decide, compile, run, review (his rule: rules must think first)

1. **Decide** (LLM with him): look at his data, judge whether it's good and feasible (no
   withdrawal crash), propose the better path (taper 10 min/week, a replacement, an
   exception day), negotiate. He decides; Mimir never refuses, it advises hard.
2. **Compile**: the agreed plan becomes a weekly-changing schedule of rules on the phone.
3. **Run**: the phone enforces it instantly, offline too.
4. **Exceptions go back to the brain**: hitting a limit opens a short chat ("why now?"),
   real reasons get time, boredom gets the playlist.
5. **Review**: every Sunday, adherence + overrides + mood -> next week's step.

Same loop for sleep, gym, game time, spending, study, job hunt.

## Dashboard and KPIs

One private page served by the gateway (FastAPI + SQLite already there), on PC and phone
over Tailscale. **The same numbers come from one tool call, `status.now`, so Mimir never
spends a model turn gathering them** (a SQL read, no LLM):

| Group | KPIs |
|---|---|
| Health of Mimir | Pi up/temp/disk/RAM, internet, phone link (last ping), Shizuku, PC helper, brain backend, last error |
| Today | scroll min vs plan, game min vs plan, sleep window, todos open/done, next 3 events, weather |
| Habits (week) | plan step this week, adherence %, overrides and reasons, streaks |
| Jobs | running/finished Mimir turns and PC Claude sessions: status, last action, minutes, tokens/cost, message box |
| Waiting on him | approvals, drafts to send, questions Mimir asked |
| Speed and cost | median reply time (reflex/routine/thinking), Sonnet tokens today vs Pro budget, OpenRouter spend, % handled without Sonnet |
| Learning | routines (uses, median time, trend), lessons this week, failed verifications |
| Business | agency: leads by status, sent, replies, calls, won; Accountify: installs, rating, crashes; content: posts, views |
| Money (later) | spend today/month by category, upcoming bills |

`status.now {group?}` returns compact JSON; the dashboard renders the same JSON.

## Trust tiers (fewer approvals)

- **Auto**: reading anything, its own sandbox, branches, tests, drafts, tightening limits.
- **One tap per plan**: Mimir shows the plan (N steps) and one Approve covers it.
- **Always a tap**: sending to anyone new, deploying, money, loosening limits, installs
  outside the sandbox, the walls.

## What the 2026-11-12 research decided (details in docs/research/2026-11-12/)

- **Where things live: no cloud box.** Oracle Always Free shrank to 2 OCPU / 12 GB
  (2026-06-15). It reclaims instances whose 7-day CPU, network and memory all stay under
  20%, which a tiny DB box would trip, and it needs a card. Instead, **the Pi is the
  source of truth** (SQLite, vault, dashboard) over Tailscale, and the PC runs heavy jobs.
  The cloud holds only *encrypted* off-site backups (Cloudflare R2 free tier). Health,
  money and other people's contacts stay off third-party clouds (DPDP).
- **Obsidian without paying:** the vault is plain markdown on the Pi, synced by Syncthing
  (Android: the maintained researchxxl fork, since the official app was retired), plus a
  nightly git commit. No Obsidian MCP: the agent uses file tools, limited by a path
  allowlist.
- **Memory:** markdown vault + SQLite FTS5, with a vector column added only when a real
  search misses (embeddings ~$0.01 per 1M tokens via OpenRouter, or model2vec locally).
  Graph/LLM memory (mem0, Graphiti, Letta) is overkill for one user, confirmed twice.
- **Speed and routing:**
  - Embedding-match a message to saved routines and run the routine with no LLM.
  - Small jobs go to a cheap model: glm-5.3-flash or gpt-oss-20b to classify,
    deepseek-v4-flash for small tasks.
  - Sonnet only for new problems. Which model may drive the phone is decided by evals
    (haiku-5.5, gpt-6-luna, deepseek-v4.1-flash).
  - `CLAUDE_CODE_EFFORT_LEVEL` is set by job type.
  - Log cost and cache hits for every run (the `claude -p` JSON already has them).
  - Steal DeepSeek Harness's "PTC" idea: one plan that calls many tools (we have
    `operator.run_steps`; make it the default).
- **Queueing messages into a running job is officially supported:** Claude Code headless
  with stdin kept open. `priority: next` is read mid-turn, `later` waits for the next
  turn, `now` redirects. Known bug #102220: hook-injected context doesn't reach headless
  sessions.
- **Proactive engine:** timing is plain code, not the LLM. LLMs pick the wrong moment
  (PITCH benchmark: 57.8% -> 19.0% when deciding live). Code decides via interruption
  cost by state, urgency tier, daily cap, expiry, and a delivered/dismissed log. The LLM
  only writes the words. Silent by default.
- **Habits:** one sec's field study found a pause screen with an intention prompt cut
  app opens by 57%. No trial compares tapering with cold turkey for scrolling, so the
  coach decides with him, and the phone adds a pause screen plus open counts on top of
  hard limits.
- **Inbox:**
  - The existing notification listener plus RemoteInput direct replies.
  - WhatsApp is read-only, plus single replies he taps.
  - No unofficial WhatsApp clients (ban risk).
- **Money:**
  - A ~60-line SMS/UPI parser, de-duplicated by UPI reference, with tests built from his
    real SMS.
  - Detect subscriptions from recurring amounts and e-mandate SMS.
  - Account Aggregator is not open to individuals.
- **Life admin:** a vault folder + FTS, with Claude pulling out expiry and renewal dates.
  paperless-ngx only if that outgrows it.
- **Voice:** through the Mimir app first (Gemini Live or Pipecat). Real phone calls and
  Android Auto are parked: they need KYC'd numbers and a SIP trunk.
- **Sandbox on the Pi:**
  - A `mimir-sbx` Linux user that can't read the gateway secrets.
  - `systemd-run` limits (memory, CPU, tasks, read-only system, hidden paths).
  - An nftables rule allowing only DNS and HTTPS, with no LAN, tailnet or localhost.
  - Installs follow a written proposal (stars, licence, last commit, what runs, hosts
    contacted), are pinned to a commit and scanned, then he taps.
- **Skills to use:**
  - **Adopt:** anthropics/skills pdf, xlsx, docx, skill-creator, mcp-builder.
  - **After an audit:** obsidianmd/obsidian-skills, markitdown, faster-whisper / Piper
    (voice).
  - **Write our own:** memory, money, habits, outreach.
  - **Skip:** skill marketplaces like ClawHub (13% critical issues, malicious skills),
    unofficial WhatsApp MCPs, and mem0/graphiti.
- **Harnesses:** DeepSeek Harness (`dsh`, "everything is a plugin") is a developer
  preview with no security audit, so take ideas, not the harness. Also from other
  harnesses:
  - Leon: deterministic skills first.
  - Dodaios: a risk level on every tool call, so low-risk calls run without a tap.
  - Letta/Graphiti: editable core memory and facts with dates.
  - OpenJarvis: a cost and speed scorecard per task, used for routing.
  - Avoid `Ebony-Vinyl/dsh-our-free-model`: it looks like a prompt-harvesting relay.

## Final build order (pending his OK)

Each phase ships on its own, behind tests, with the walls untouched.

| # | Phase | What ships | Rough size |
|---|---|---|---|
| 0 | **Stay up** | Phone-app "Mimir offline since HH:MM" alert; Pi falls back to a second Wi-Fi (spare phone hotspot); PC helper starts without a login; routine replay bug (`macro.save` normalises tool names); deploy the weather upgrade; Pi SSD | 1-2 days |
| 1 | **See everything** | SQLite tables: `now` (context feed), `jobs`, `runs` (cost/cache per turn), `kpi_daily`; `status.now` tool; one dashboard page (KPI table above); offline banner | 2-3 days |
| 2 | **Fast** | Routine matcher (embeddings) -> direct run; cheap-model tier via OpenRouter; effort by job type; run_steps as default; first evals that decide which model may do what | 2-3 days |
| 3 | **Coach** | Phone rules engine (schedules that change weekly) + pause screen + open counts; the decide-compile-run-review loop and Sunday review; first use: reels taper | 3-4 days |
| 4 | **Speaks first** | Proactive gate (code) on top of the context feed; LLM writes the words; daily cap; dismissed log | 2 days |
| 5 | **Remembers** | Vault on the Pi + Syncthing + nightly git; FTS5 search tool; nightly reflect job (facts with dates, editable core memory) | 2-3 days |
| 6 | **Works with you** | Job board with live view and a message box (streaming stdin queueing); one tap per plan; risk levels per tool call | 3 days |
| 7 | **Runs your life** | Unified inbox + direct replies; money parser; life-admin vault; app voice | 1-2 weeks, in pieces |
| 8 | **Builds itself** | Pi sandbox (`mimir-sbx`), install proposals, delegated jobs (sales, research) with budgets and checkpoints | 3-4 days |

## His decisions (2026-11-12)

- **Plan:** stays on Pro. A Max plan just for Mimir comes once the agency has clients, so
  the cheap-model tier (phase 2) matters now.
- **Mimir is also the agency demo:** parts of it get rebuilt for clients (on API keys,
  never his subscription).
- **Calls:** Mimir calling him first, on his spare number, is the real-Jarvis goal. It's
  parked until clients pay; a small fee (ElevenLabs, Whisper) is fine then.
- **Money tracking: dropped.** He keeps money out of Mimir, and his banking apps refuse
  to open with accessibility or Shizuku on anyway. Remove it from phase 7.
- **Order:** phases 0-8 as listed. Syncthing explained, awaiting his OK. Reels to review
  once the Pi is back.

## Skydive lessons (2026-12-20, docs/research/2026-12-20/)
Copy the feel, not the model. Order: (1) approval gate enforced in code for send/pay/delete/password (Skydive and the clones rely on prompts and fail there);
(2) "he touches, it stops": user input cancels queued actions, Stop ends the task but keeps the session; (3) in the new Mimir app: live text status strip + an
overlay showing where it will tap; (4) voice front-end that acts while he talks (Gemini Live, JPEG <=1 fps, about $0.005/min audio in) handing real work to the Pi brain;
(5) batched multi-action steps checked against live UI state (UFO2: -51.5% steps on OSWorld-W). Also: foreground app as default context, usage budget with "continue?".
Skip: the Dec-2026 "open Skydive" clones (immature), UI-TARS-desktop and Bytebot (archived). DeepSeek's official computer-use guide covers macOS/Windows only, but that limit is DeepSeek's tooling, not ours: Mimir's harness
(accessibility tree + Shizuku taps + verify) is model-agnostic and already let DeepSeek V4 Flash drive his phone (2026-11-10). Any model, any
device (phone, PC, TV): pick per task by evals, design features first.

## What Claude Duet does that Mimir should (from his Duet summary, 2026-12-20)
- Threads per piece of work (job outreach, bricklu, Accountify, Mimir pitches): each long task has its own thread with history; Mimir has one flat chat.
- Channels that track state (who he wrote to, who replied; a learning channel he can pause).
- Send cards: drafts arrive as a card with one Send tap; nothing goes out without it.
- Daily routines that research, draft and add follow-ups after N days, then wait for his taps.
- Morning brief + check-ins on what needs him today; reads Gmail for replies; remembers his rules.
Mimir already has: morning brief, Gmail read/draft, reminders, memory, approval taps. Missing: threads, channels with state, Send cards, scheduled research+draft routines -> all part of the new Mimir app (replacing Discord).
- His key point (2026-12-20): in Duet he approves ONCE and the whole job happens; a reminder makes the agent DO the job at that time and report back,
  not just ping him. Mimir today: `remind` can run only one tool call, and approvals come per action. Target: a reminder = a scheduled full agent
  turn with the task; one approval covers the whole plan (trust tiers above); he hears back only with the result or a real decision.

## Later: work together, not just hand over (his idea, 2026-12-21)
Today his touch (phone) or mouse move (PC) stops Mimir (takeover). He wants a co-working mode later: both act at once,
e.g. he scrolls while Mimir fills a form, Mimir pauses only when they'd collide (same field/window), then resumes on its own.
