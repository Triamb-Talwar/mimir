# RCA: the first real phone test, 2026-10-24 ~19:00

Analysis only: no code changed. Evidence is the phone's logcat (pulled over
ADB at 19:09) and the Pi's gateway journal.

Triamb reported two problems:

- **A.** In the Mimir app the watcher shows "off" on mobile data, won't turn
  on, and is only "on" when the phone is on wifi.
- **B.** ExampleSocial got blocked at the limit (good), Mimir granted "2 more
  minutes", and he only got a few seconds.

## Timeline

| Time | Source | Event |
|---|---|---|
| 18:49:40 | phone | the app's foreground service acquires its wake lock and **holds it continuously until at least 19:06:58** |
| 18:57:25 | Pi | phone WebSocket disconnects (wifi off) |
| 19:02:48 | phone, native watcher | `used=300s quota=300s blocked=true`, so it blocks |
| 19:02:51 | Pi | `POST /phone/event` from Airtel IPv6 via Funnel ✅ |
| 19:03:09 | Pi | Mimir DMs him ✅ |
| 19:03:49 | Pi | `policy.grant_exception {minutes: 2}` ok, until 19:05:49 ✅ |
| **19:04:16** | **phone, OLD Flutter watcher** | **`[Watcher] ENFORCE block for com.examplesocial (quota)`** ❌ |
| 19:05:49 | | exception expires, never delivered |
| 19:06:43 | phone, native watcher | blocks again and reports |
| 19:06:44 | Pi | `POST /phone/event` via Funnel ✅ (exception already expired; no DM because of the 15-min gap) |

## B: root causes

1. **Two blockers race, and only one knows about exceptions.** The legacy
   Flutter watcher (`WatcherTaskHandler._tick` → `_enforceBlock` in
   `watcher_service.dart`) still enforces the same counter and limit as the
   native watcher, but it never reports to the Pi and never fetches
   exceptions. Both tick every 5s, unsynchronised. At 19:04:16, inside the
   exception window, the old one won the race and kicked him. The native
   watcher, the only one that could have fetched the exception, didn't get a
   tick in before he was gone. His "few seconds" was the old watcher's tick.
2. **The exception clock starts at grant time, and delivery is
   pull-on-block (at most one report a minute).** Even with a single blocker,
   a 2-minute grant can mostly elapse before the phone hears about it. That's
   a design flaw in what was built today.

## A: root cause, a display bug and not the service stopping

- The service never stopped: its wake lock was held for 17m18s straight
  (18:49:40 to 19:06:58), across the whole mobile-data period. The
  `RestartReceiver` broadcasts at 18:57:25 and 18:58:47 were `onTaskRemoved`
  (the app swiped from recents; Android logged MainActivity destroyed at
  18:57:20). The receiver finds the service still running and does nothing.
- `home_screen.dart` initialises `_watcherRunning = false` ("Stopped") and only
  calls `setState` after a chain of network awaits: `companionHealthy()` (3s
  timeout per host), `PolicySync.syncOnce()` (5s per host, 5 hosts), and the
  `pc.status` probe (8s). On home wifi those answer fast. On mobile data they
  time out one after another, so the screen says "Stopped" for roughly 30-40s
  while the service runs. The toggle then appears not to work.

## Secondary findings

- `io_stats` shows the Mimir process writing ~700 KB every 4 seconds,
  continuously. That's likely whole-file SharedPreferences rewrites on every
  tick from both watchers. Battery and flash wear; needs its own look.
- `am force-stop` unbinds the native watcher; after a reinstall the phone can
  bind it without delivering events (seen at 18:49, fixed by a second reset).

## Proposed fixes (not applied, awaiting OK)

1. **One blocker.** Remove enforcement from the Flutter watcher; the native
   watcher is the only enforcer. (The Flutter service keeps only what still
   needs it, the WebSocket for phone tools, until the pull channel replaces
   it.)
2. **The exception clock starts when the phone receives it**, with a cap on
   how long it waits for delivery. On a block, the phone reports if ≥10s have
   passed (not 60s), and applies an exception from the reply immediately.
   Mimir's reply tells him to reopen the app.
3. **The home screen shows the service state immediately**, with the slow
   network checks after it (and the dead PC probe and unreachable hosts
   dropped from that path).
