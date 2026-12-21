# Mimir v3 — architecture review

**Date:** 2026-09-03 · **Against:** `mimir-v2-phase1` · **Status:** no code changed

---

## The diagnosis

**You built a screen-driving agent. You needed an intent-executing program.**

Every cost problem, every reliability problem, and four of the subsystems in this
repo are downstream of that single choice.

### The smoking gun

`phone.whatsapp_send` is called a "deterministic macro." It is deterministic in
the sense that it flails the same way every time.

**What ships today — 9 steps, 1 OCR pass:**

```
open com.whatsapp
tapText("Search")
clear_text_field
type_text(contact_name)     <- ambiguous
ocr_find(contact)           <- ambiguous
tap_coordinates(x, y)       <- pixel guess
describe_screen
tapText("Message")
type_text + tapText("Send")
```

**What Android offers — 2 steps, 0 OCR:**

```
VIEW wa.me/<number>?text=<urlencoded>
tapNodeById("com.whatsapp:id/send")
```

The contact never has to be recognised on a screen, because you addressed a
**number**. The send button never has to be found, because it has an **ID**.
No LLM in the loop at all.

This isn't a WhatsApp trick. It's the shape of nearly everything Mimir should
do, and the repo does the opposite of it everywhere.

### The part already right

`MimirAccessibilityService` exposes `rootInActiveWindow`, `getClickableElements`,
`tapText` and `performAction(ACTION_CLICK)` — the semantic node tree, which is
the correct primitive. The hard part is built, then routed around via OCR and
raw coordinates.

---

## Why it was expensive

Cost in a screen-driving loop is `steps × (history + observation)`, and every
screen dump is re-sent on every subsequent step. Quadratic in step count.

Then the second multiplier: a text-only model doing spatial UI grounding from
OCR output is being asked to do the one thing it is worst at, so it takes 25
steps instead of 9. **Cost scales superlinearly with how cheap the model is.**

| What you felt | What was actually happening |
|---|---|
| expensive on cheap LLMs | ~40k input tokens for one 10-step errand, because history compounds |
| it flails | OCR text of an Android screen is genuinely ambiguous — chat names, previews and chrome all look alike as strings |
| it breaks randomly | the happy path depends on English labels and pixel positions |
| it keeps needing patches | `screen_compact`, `lessons`, `run_steps`, `whatsapp_send` — four dressings on one wound |

> Token figures are order-of-magnitude, inferred from the loop's shape, not measured.

---

## Why it feels convoluted

Not volume — 6,021 lines is small. It's seven runtimes, three of which
shouldn't exist.

**The ghost twin.** `companion/server.py` is 1,923 lines — the largest
first-party file — and `gateway/screen_compact.py` opens with *"ported from
companion/server.py."* Two generations of the same service running side by
side, half-migrated.

**The self-call.** `windows_agent_url` defaults to `127.0.0.1:8765`. A separate
process, separate venv and separate FastAPI app, on the same machine as the
gateway, reached over HTTP with a bearer token — to talk to itself.

**~~Probable cause of the broken quota~~ — INVESTIGATED, HYPOTHESIS WRONG.**
I claimed the Kotlin service and a Flutter-side `QuotaTracker` were two writers
racing over one piece of state. Having now read the Dart side, that does not
hold:

- `QuotaTracker.add`, `.addBlocklisted` and `.reset` have **zero callers** —
  only the two getters are used, from `home_screen.dart`. Flutter genuinely does
  not count. The July note claiming "Flutter watcher now READ-ONLY" was accurate.
- The daily-reset date strings **match exactly**. Kotlin builds
  `"$YEAR-${MONTH+1}-$DAY_OF_MONTH"` and Dart builds
  `'${year}-${month}-${day}'` — both non-padded `2026-9-3`. No mutual-wipe loop.
- No `android:process` anywhere in the manifest, so every service shares the
  activity's process and SharedPreferences stays coherent. No cross-process race.

One real-but-minor defect survives: `_maybeReset` performs a **destructive write
from inside read-only getters**, so opening the home screen can clear counters.
It's a latent hazard rather than a live bug, because the state it lands on
matches what Kotlin's own reset produces. Worth fixing on its own merits;
it is not the thing that was broken.

**What "watcher quota broken" most likely meant:** the *PC-side*
`windows_agent` watcher loop, which closes games on a hardcoded
`used_seconds >= quota` timer with no awareness of context — the complaint
recorded on 2026-07-05. Phone-side native enforcement was verified working on
device in July.

---

## The reframe

> **Intelligence is cheap. _Perception_ is expensive.**

The problem was never that Mimir was too smart. It's that it has no hands, so it
uses its brain to do the work of hands — look at a screen, guess where to press,
look again.

Proof it isn't an intelligence problem: **the opencode agents already in
production reason brilliantly and cost pennies.** Why? Their tools are `read`,
`grep`, `edit`, `bash` — all *addressable*. An opencode agent never screenshots a
terminal and guesses where to click. Give an agent good tools and it gets smart
*and* cheap at the same time. Give it bad tools and it burns tokens flailing, no
matter how good the model is.

Mimir's agent has bad tools. That's the whole bug.

So the agent **stays in charge and stays smart.** What changes is what it's
holding.

| Layer | What | Who decides |
|---|---|---|
| **Hands** | Addressable actions — `whatsapp.send`, `ac.set`, `pc.open`. Deterministic *as primitives*, exactly the way `edit` is deterministic. | nobody, they just execute |
| **Brain** | opencode. Plans, judges, chains, holds context, handles the thing you didn't anticipate. Cheap now, because it never has to *look*. | the agent, freely |
| **Fast path** | Optional short-circuit for the ~10 things you say every day, so "AC on" doesn't pay for a full agent turn. An optimisation, not the architecture. | a cheap router |

Determinism belongs in the actuators, never in the decisions. `edit` is
deterministic; deciding *what* to edit is not — and nobody calls an opencode
agent "ultra-deterministic" because of it.

Where `lessons` should go: when the agent solves something novel with a clumsy
sequence, it proposes a **new hand** — a real function you approve. Compile
episodes into code, not into prose re-injected into a prompt forever.

---

## The escalation ladder

For anything touching the phone, take the highest rung that works. Never skip
down for convenience — that skip is what cost the last three months.

1. **Deep link or intent** — addressed, zero UI reasoning, survives app updates.
   `wa.me/…` · `spotify:track:…` · `tel:` · `geo:` · `am start -a …`
2. **Node by resource ID or content-description** — semantic and stable,
   survives translation and theming. `com.whatsapp:id/send`
3. **`tapText` on the accessibility tree** — semi-semantic. Fine for one-offs,
   brittle as a default.
4. **OCR and raw coordinates** — last resort only, never on a happy path. If a
   routine task lands here, write rung 1 for it; don't tune the prompt.

---

## What happens to each piece

Seven runtimes → three. Nothing valuable is thrown away — the opencode fork and
the Kotlin services are the two genuinely good assets here.

| Component | Size | Fate | Becomes |
|---|---|---|---|
| `opencode/` | fork | **KEEP** | The brain. Primary decision layer + the thing that writes new hands |
| `gateway/` | 660 | **KEEP** | The spine. Router, intent registry, phone WebSocket |
| `…/kotlin/*.kt` | 1,736 | **KEEP** | Phone service — accessibility, wake word, notifications, blocking |
| `windows_agent/` | 524 | **KEEP** | Stays a service on the PC — the spine now calls it across a real machine boundary |
| `brain/` | config | **MERGE** | Folds into the spine's Tier C config |
| `companion/` | 2,009 | **CUT** | superseded by gateway, delete outright |
| `mimir_app/lib` (Dart) | 4,244 | **KEEP** | load-bearing UI — blocklist, quota, permissions, accessibility setup |
| Home Assistant | new | **ADD** | The house plane. ~2,000 device protocols behind one API |

---

## The house, with hardware already owned

Alexa + remote-controlled appliances is a better starting position than it
feels — it needs one box and one piece of software.

**Buy first (highest leverage):** **Broadlink RM4 Mini** (~₹2,500). IR blaster
that *learns codes from existing remotes*. AC, TV and set-top become scriptable
without replacing any of them.

**Correction — Home Assistant is NOT a prerequisite for this.** An earlier draft
gated appliances behind HA, which was gated behind the SSD. Wrong for this case:
the `python-broadlink` library talks to an RM4 directly over the LAN — discover,
learn codes, replay them — so it drops straight into the gateway as ordinary
Tier 1 tools, the same shape as `whatsapp_send`:

    home.ac_set(24)        one addressed call, no screen, no LLM in the loop
    home.tv_power()
    home.settop_channel(305)

HA earns its 1.4GB when there are *many* device types and you want dashboards,
automations and presence. For "control the AC and the TV", a 50-line library
already solves it. So appliances need **no SSD and no Home Assistant** — only
the ₹2,500 box and an evening. Order it whenever; it blocks nothing and nothing
blocks it.

*Caveat:* some newer RM4 firmware has tightened local control, and Broadlink's
own app is needed once for wifi setup. Most units still work locally afterwards,
but that is not a guarantee to make sight-unseen.

**Alexa gets two jobs, neither is "brain":**

- *Mouth* — `alexa_media_player` lets Home Assistant push spoken announcements
  to the Echos. Exactly the delivery channel the ambient-awareness goal needs.
  **Caveat:** rides Amazon's unofficial API and does break when Amazon changes
  things.
- *Crude trigger* — `emulated_hue` makes scripts look like Hue bulbs to Alexa.
  Discovered locally, no account linking, no cloud. "Alexa, turn on focus mode"
  fires a Mimir routine. Not Jarvis, but free and reliable while the real ear
  gets built.

**Switches — Zigbee, not Wi-Fi.** Sonoff Zigbee 3.0 USB dongle (~₹1,800) plus
Sonoff ZBMINI modules (~₹700 each) run entirely on the LAN — no vendor cloud,
no account, no outage when internet drops. Tuya/Wi-Fi works via LocalTuya but
depends on cloud pairing and goes flaky. Zigbee is the answer to "I want to be
sure it'll work."

*Prices approximate, India, September 2026.*

---

## The ear — Raspberry Pi 4B (already owned)

An Echo can't be used as a generic microphone, so the Pi is the ear. The only
missing piece is a mic: a plain USB omnidirectional conference mic (~₹1,500) is
enough to start; a ReSpeaker 2-Mic HAT (~₹3,000) buys better far-field pickup and
echo cancellation if the cheap one disappoints.

**Don't run Whisper on the 4B.** A Pi 4B transcribes `base.en` slower than real
time — a 3-second command takes 4–6 seconds to become text, which kills the feel
entirely. Split it instead:

- **Wake word — local.** openWakeWord runs comfortably on a Pi 4B at low CPU,
  always listening, and nothing leaves the house until you say "Mimir."
  Apache-2.0, no commercial approval — unlike Picovoice/Porcupine, which is why
  the phone pivoted to Vosk. **Bonus: openWakeWord trains on a custom word**, so
  it can actually recognise "Mimir" — the small Vosk model can't (out-of-vocab),
  which is why you've been saying "Jarvis" to a thing called Mimir.
- **STT — cloud.** Groq Whisper turbo or Deepgram transcribe a 3-second command
  in well under a second for roughly **$0.00003**. Effectively free, and far more
  accurate than anything a 4B can run.

That keeps the always-listening part local — the part that actually matters for
privacy — and pays a rounding error for the part the Pi is bad at.

Pipeline: `wake word (local) → STT (cloud) → POST /say → brain → TTS back`, or
spoken through the Echo for anything ambient.

### Where the spine lives — decided

**The Pi.** The PC is not on 24/7, and an assistant that dies when the desktop
sleeps is not an assistant — the house stops responding and phone blocking stops
enforcing at exactly the hours you most want it.

So the Pi is always-on and hosts the spine, Home Assistant, and the wake word.
The PC demotes to *just another executor* that Mimir calls when it happens to be
awake, and `windows_agent` stays a service — that HTTP hop now crosses a real
machine boundary, so it becomes correct instead of silly.

**Measured 2026-09-03.** Raspberry Pi 4 Model B **Rev 1.2**, **2GB RAM**
(1.8Gi usable, ~1.6Gi available at idle), booted from the 8GB pendrive.
`throttled=0x0`, so the official supply is solid. Rev 1.2 also postdates the
USB-C power-negotiation bug, so the A-to-C cable caveat does not apply here.

**Disk binds before RAM does, and my earlier estimate was wrong.** I predicted
~5GB free on an 8GB drive; the reality is **2.9GB** — Lite used 3.7GB, not the
~2.5GB I assumed. The Home Assistant Docker image is ~1.4GB on its own, before
Docker itself and opencode's runtime and `node_modules`. Phase 3 does not fit in
2.9GB.

So the **USB SSD moves from "eventually" onto the critical path** (~₹2,000). It
resolves the binding constraint outright and is the durable disk HA's write
pattern needs regardless.

| Resource | Reality | Verdict |
|---|---|---|
| Disk (8GB stick) | 2.9GB free | **Blocks Phase 3.** SSD required. |
| RAM (2GB) | ~1.6Gi available | Fine for spine + openWakeWord + Home Assistant. opencode co-resident is the open question — measure once the SSD lands rather than guessing. |
| Power | `throttled=0x0` | Good. |

Turn off swap while running from the pendrive — 1.8Gi of it lands on cheap flash,
which is slow and burns write cycles:
`sudo dphys-swapfile swapoff && sudo systemctl disable dphys-swapfile`

### The Pi must join the tailnet

Non-negotiable, and easy to miss. You're often on **mobile data or foreign
wifi**, not the home LAN — today the phone's primary route is the PC's Tailscale
address (`100.64.0.10:8645`) with the LAN as fallback. When the spine moves,
the Pi has to inherit that: install Tailscale on it, and the phone's primary
address becomes the Pi's tailnet IP.

This is also an argument *for* the move. A Tailscale node that's always up beats
one that sleeps with the desktop — no more "PC Tailscale wedged in starting,
user must open the app."

### Waking the Pi (~20 min, needed before Phases 2–3)

Nothing here connects the Pi *to* the PC. The PC only writes an SD card; the Pi
then lives on the network and is reached over SSH. **It does not need to be near
the desk** — put it wherever a socket is free (near the router is ideal, and for
the ear role later, somewhere central in the room is better than at the desk).

**Power:** a spare Samsung phone charger does it — 5V/3A is exactly Pi 4B spec.
Use a **USB-A → USB-C cable, not C-to-C**: early Pi 4B boards (rev 1.1) have a
CC-resistor flaw where e-marked C-to-C cables are refused, and A-to-C sidesteps
it without needing to know the board revision. **Never power it from a PC USB
port** — 500–900mA against a ~600mA idle that peaks past 1A means brown-outs and
SD corruption. A USB power bank is fine for the first boot. After boot,
`vcgencmd get_throttled` returning `0x0` confirms the supply is adequate.

**Boot media — use USB, not SD.** This Pi is second-hand and was reported to have
a broken SD slot, but it ran a Grafana dashboard for the office IT guy, so it
booted from *something*: either the slot works, or USB boot is already enabled.
Either way, USB is the right target anyway — Home Assistant's recorder writes to
SQLite on every state change, and that workload is what kills SD cards in months
(it's the same reason Grafana boxes get moved off SD). Keep a small USB SSD
(~₹2,000) for real use. Raspberry Pi Imager writes to USB exactly as it does
to SD.

**8GB is enough to test with** — Raspberry Pi OS Lite (64-bit) writes ~2.5GB and
leaves ~5GB free. Choose **Lite**, under "Raspberry Pi OS (other)": the Full
image is ~11GB and will not fit on an 8GB drive at all, and Desktop (~6GB) would
leave nothing behind. Lite is correct anyway for a headless box.

*Zero-cost first check:* power it on and watch the LEDs. Red solid = power fine;
green blinking = it found boot media and is starting. If green blinks, check the
router's device list — the old image may still be on it, which answers the RAM
question without imaging anything.

**Status 2026-09-03:** red on, official supply, nothing plugged in — so no boot
media, which is expected rather than a fault. Board silkscreen reads only
"Raspberry Pi 4 Model B", no RAM printed, so RAM needs a boot to determine.

*If USB boot fails:* attach a monitor to **HDMI0** (the micro-HDMI nearest the
USB-C port) with no boot media present. The Pi 4B bootloader draws a diagnostic
screen listing its bootloader version and **boot order** — which is exactly the
unknown that decides whether USB boot is available. Needs a micro-HDMI cable.
Separately, borrowing any SD card for five minutes tests whether the slot is
genuinely dead, which is still just a second-hand seller's claim.

*Caveat:* USB boot needs a modern bootloader EEPROM, and updating that normally
needs an SD card. If the EEPROM is old **and** the slot is truly dead, that's a
dead end — but the Grafana session makes it unlikely.

1. Raspberry Pi Imager on the PC → **Raspberry Pi OS Lite (64-bit)**
2. Gear icon **before** writing: hostname `mimir`, enable SSH, set a real
   username and password, enter wifi credentials
3. Write to microSD, insert, power on, wait ~2 minutes
4. `ssh mimir@mimir.local` → `free -h` answers the RAM question
5. `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up` puts it
   on the tailnet, which is what makes it reachable from mobile data

Security reality check: the only genuine risk is leaving the default
`pi`/`raspberry` login *and* port-forwarding SSH to the internet. Set the password
at flash time, never port-forward, done. A freshly imaged card also erases
anything that might have been on it previously.

---

## Roadmap

Ordered by dependency, not appeal.

### Phase 0 — Demolition (~half a day)

- Delete `companion/` outright, plus the corrupted `mimir_state.json` (stray
  U+F00D on the filename) sitting untracked in git status
- Keep `windows_agent` as a service, but harden it now that it's crossing the
  LAN: bind to the LAN interface instead of localhost, and rotate the shared
  token off its `dev-mimir-token-change-me` default
- ~~Delete the Flutter UI layer~~ — **dropped.** The premise was a quota
  dual-writer bug that investigation disproved (see above), and `mimir_app/lib`
  holds the only surface for configuring the blocklist, quota, permissions and
  accessibility binding. Deleting it would remove the config UI to fix a bug
  that isn't there. Narrower cleanup instead: delete the three dead
  `QuotaTracker` writers, and move `_maybeReset` out of the getters.

**Outcome:** 7 runtimes → 5, not 3. `companion/` is gone and `brain/` folds into
the spine, but `windows_agent` and the Flutter UI both earn their place.

### Phase 1 — Give the agent hands (2–3 days)

- Action registry: a decorator, a schema, ~15 addressable actions to start
- Rewrite `whatsapp_send` at rung 1 — deep link plus one node-ID tap
- Delete the perception loop from the happy path; opencode keeps the wheel
- Fast-path router is optional, and only worth adding once you know your top ten

**Outcome:** "Send X to Y" works every time, and the agent stays as smart as it
is in your production repos — it just stops paying to squint at screens.

### Phase 2 — The ear (1–2 days, once a mic arrives)

- Pi 4B: openWakeWord local → cloud STT → `POST /say`
- Reply path: Piper TTS on the Pi, Echo announcement for anything ambient

**Outcome:** You say "Mimir" out loud and something happens. The phase that
makes it feel real.

### Phase 3 — The house (an evening + shipping)

- `python-broadlink` in the spine; RM4 learns the AC, TV and set-top remotes
- Expose them as a `home.*` Tier 1 action group — no Home Assistant, no SSD
- Home Assistant only later, if the device count grows past what direct
  integrations comfortably cover (Zigbee, presence, dashboards)
- Alexa afterwards: `emulated_hue` so it can fire Mimir routines,
  `alexa_media_player` so Mimir can speak through the Echos — both of which
  *do* want HA, which is a fair reason to add it eventually

**Outcome:** "Mimir, AC to 24" — and the lights, once the Zigbee dongle lands.

### Phase 4 — Discipline and awareness (2–3 days)

- Kotlin stays the sole quota *writer* (already true); Flutter stays read-only
  display. Fix `_maybeReset`'s write-on-read. Spine sets policy
- **Close the browser bypass.** Blocking `com.examplesocial` does nothing
  when examplesocial.example.com opens in Chrome, which is the hole Triamb actually falls
  through. `nativeTick()` already reads the foreground package every 5s; extend
  it so that when the foreground app is a browser it reads the URL bar node
  (`com.android.chrome:id/url_bar`, Samsung Internet's
  `com.sec.android.app.sbrowser:id/location_bar_edit_text`) and matches against
  a domain blocklist. That is rung 2 — a resource id, not OCR — so it costs
  nothing per tick and survives redesigns. Same enforcement as apps: kick to
  home, count against the same quota. Incognito still exposes the URL bar to
  accessibility even though it blocks screenshots
- Replace `windows_agent`'s hardcoded `used_seconds >= quota` game-close with a
  reasoned one — this is the actual "watcher quota broken" complaint
- `MimirNotificationListener` → batched digest (one cheap call per window, never
  per notification) → spoken through the Echo

**Outcome:** The phone stays face-down because it's blocked, and because Mimir
already said nothing happened.

### Ongoing — The compiler loop

Every time the agent solves something novel the clumsy way, it proposes a new
hand; you approve it; the catalog grows.

**Outcome:** Mimir gets cheaper and more reliable the more it's used — the exact
inverse of today.

---

## Open question

**How much RAM does the Pi 4B have?** Answered by `free -h` after the 20-minute
bring-up above. It changes how carefully Phase 3 is packed, nothing else.

It does not block Phase 0 — demolition is the same regardless, and it's the next
thing to do.

---

## What's left to be Jarvis (live checklist, 2026-09-04)

More of the voice loop already exists than the roadmap above implies: `flutter_tts`
speaks replies, `speech_to_text` captures them, Vosk wakes on a keyword, and
`hub.push()` can reach the phone unprompted. The pieces are there — they are not
assembled, and they are not always-on.

Ranked by how much each closes the gap between *a tool you open* and *a presence
that is there*.

- [ ] **1. It answers to the wrong name.** Vosk's small model cannot match
      "Mimir" (out-of-vocabulary), so the wake word is "Jarvis" — on a thing
      called Mimir. Fix with a phonetic grammar (`m ih m ih r`) or openWakeWord,
      which trains on a custom word. *An evening, ₹0.*
- [ ] **2. It isn't in the room.** Voice needs the phone in hand. Jarvis is
      ambient — you speak to the air. *Needs a ₹300–600 USB mic on the Pi.*
      Biggest experience gain per rupee available.
- [ ] **3. It never speaks first.** `hub.push()` exists and nothing uses it.
      Jarvis interrupts: "your 3pm moved", "Dipesh replied", "you have been on
      reels forty minutes". Right now Mimir only ever answers. **This is what
      separates an assistant from a chatbot.** *~2 days, ₹0.*
- [ ] **4. It does not know your context.** No calendar, no location, no memory
      of you across sessions. Jarvis knows your schedule. Calendar is one Tier 1
      tool; the rest is design work.
- [ ] **5. Appliances.** RM4 Mini + `python-broadlink` as a `home.*` group.
      *₹2,500 + an evening, blocked by nothing.*
- [ ] **6. The PC is dead weight.** `windows_agent` is down, nothing autostarts,
      Tailscale needs its GUI opened after every reboot, so every `pc.*` tool
      fails. *~1 hour, ₹0.*
- [ ] **7. Blocking is unfinished.** Web enforcement trigger unverified;
      `_maybeReset`'s write-on-read still present; no per-site quota UI; and the
      "reason with me before closing my game" behaviour — the one actually asked
      for — was never built.
- [ ] **8. It does not grow.** The compiler loop is unbuilt, and the agent has
      `write` disabled so it cannot author its own hands. This is the item that
      makes everything else compound.
- [ ] **9. Mímir's actual voice** (best learning project of the set; GPU is no
      longer a blocker — Modal free tier + Lightning credits are available).
      Research updated 2026-09-04: **F5-TTS** is the pick over XTTS-v2 — it leads
      English quality (MOS 4.1 vs 4.0), uses **flow-matching rather than
      autoregressive decoding** so time-to-first-audio stays flat regardless of
      sentence length (exactly what streaming needs), needs 2–3GB VRAM, and
      avoids XTTS-v2's CPML licence restriction on commercial use.

      **Three-tier voice architecture**, which is the interesting engineering:
      - *Cached* — common phrases ("aye", acknowledgements, the wake response)
        pre-rendered once and stored on the Pi. Instant, free, covers most turns.
      - *Live* — F5-TTS on Modal as a scale-to-zero endpoint. Mimir speaks rarely,
        so serverless fits: ~50 utterances/day at a few seconds each lands around
        **$1–2/month**, well inside the $30 free tier.
      - *Fallback* — Piper on the Pi, always available when Modal or the network
        is not. Lower quality, never absent.

      Data: GoW 2018's PC build ships Wwise banks — `wwiser` + `vgmstream` give
      isolated dialogue with no score or SFX over it, far better than YouTube
      compilations. Whisper auto-transcribes to (audio, text) pairs. Mímir is one
      of the most talkative characters in the game, so hours are available and
      only ~10–30 min of clean audio is needed to fine-tune.

      *Note:* an earlier draft here objected on terms-of-service grounds. That
      applies to hosted providers like ElevenLabs, **not** to a model trained and
      run on your own hardware — the objection was misapplied. What does hold: it
      is a real performer's voice on a copyrighted character, so don't distribute
      the model or samples, and if this becomes a portfolio piece, show the
      *pipeline*, not the cloned voice.

      **Architectural tension worth respecting:** the good voice models need a
      GPU, and the Pi has none. If Mimir's voice depends on the PC being awake,
      the dependency deleted on 2026-09-04 is back. Modal + Piper fallback is the
      resolution; PC-hosted inference is not.

- [ ] **10. Durability.** `MIMIR_SHARED_TOKEN` is still `dev-mimir-token-change-me`
      and hardcoded in `config.dart`; the Pi runs from an 8GB pendrive; nothing
      alerts anyone if the stack dies.

### Order corrected 2026-09-04 — focus first, appliances last

The ranking above optimised for "feels like Jarvis". Triamb corrected it, rightly:
the opening complaint of this whole effort was *"better ways for me to stop using
my phone"*, and Mimir handling the software life is what actually earns its keep.
Appliances demo well and change daily life least. They go last.

**The focus cluster, in dependency order:**

1. **#6 PC agent alive.** A prerequisite, not merely first — `windows_agent` is
   what watches game and PC time, and it is down with no autostart, so every
   `pc.*` tool fails. Mimir cannot help with focus on the machine where the work
   happens until this runs. *~1 hour, ₹0.*
2. **#7 blocking finished.** Verify the web enforcement trigger, fix
   `_maybeReset`'s write-on-read, and build the behaviour actually asked for in
   July: **reason before closing, don't guillotine on a timer.** That was
   unaffordable when it needed a strong model; at $0.0003 a call it is not.
3. **#3 proactive push.** The nudge that makes it a presence rather than a tool.
4. **#4 context.** Calendar, so it knows what you *should* be doing when it nudges.

Everything else — voice polish (1, 2, 9), appliances (5), the compiler loop (8),
durability (10) — comes after that cluster is real.

**Best project to learn from:** the voice (9). It is the only item here that is a
real systems-engineering exercise rather than plumbing, and GPU access is no
longer the constraint it was.

### Two ideas, evaluated

**Mímir's actual voice.** Worth doing, but the resume value is not where it
looks. Calling a TTS API is an afternoon and teaches little; a **streaming
pipeline with sub-500ms first-audio latency, phrase caching for common replies,
and a local Piper fallback for when the network is down** is real systems
engineering and is the difference between "Mimir talks" and "Mimir feels
instant". Use a Scottish male *preset* rather than cloning Alastair Duncan's
performance — it gets most of the character (Mímir is Scottish) without taking a
real person's professional asset. Note that `flutter_tts` currently uses the
phone's built-in voice, so a custom voice means audio has to reach the phone:
either the phone calls the API, or the Pi synthesises and streams. Piper runs on
a Pi 4B; XTTS-style neural cloning needs the PC's GPU.

**Claude Pro subscription as the brain.** opencode does support `auth login`, so
it is technically possible — but three problems. (a) *Terms*: Pro is for
interactive use through Claude's apps and Claude Code; driving an always-on
automated assistant from it sits outside that, and the downside is the account,
not a bill. (b) *Rate limits*: Pro limits are sized for interactive sessions, and
a proactive Mimir could exhaust them — metered keys degrade gracefully,
subscriptions lock out, and they lock out exactly when Mimir is being relied on.
(c) It spends frontier capability where capability is not the constraint: the
same cheap model that failed in July succeeded in one tool call once the tools
changed.

Cost, per million tokens: deepseek-v4-flash $0.079/$0.159; Claude Haiku 4.5
$1/$5; Sonnet 5 $2/$10; Opus 5 $5/$25. At this volume flash is about ₹40/month,
so cost argues neither way.

Where Claude genuinely earns it — both low-volume, both already Tier C in this
plan: **the compiler loop** (a frontier model writing new tools is real coding,
Claude's strength, and rare) and **proactive judgment** ("is this worth
interrupting him for" is taste, and better models have more of it). Use an API
key for those; keep flash on the routine path.

Worth keeping straight: the Mimir agent has `write`, `edit` and `bash`
deliberately disabled — it operates a phone, not a codebase. Claude Code's
superpowers are coding superpowers. **Claude Code is how Mimir gets built; it
does not need to be Mimir.**
