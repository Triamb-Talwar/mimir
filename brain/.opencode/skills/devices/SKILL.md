---
name: devices
description: The living-room TV (Samsung), the soundbar, the PS5 and Spotify. Use for TV power, apps, inputs, music, "play X", volume, or anything about the PS5 or soundbar.
---

**TV** (Samsung, Tizen) `tv {action}`: `status` (on/standby/off), `power_on` (wakes it over the network), `power_off`, `app {name}` (youtube, netflix, prime, spotify, appletv, browser), `youtube {url}` (plays that exact video on the TV), `source` / `hdmi` (inputs), `home`, `back`, `up/down/left/right/enter`, `play_pause`, `pause`, `key {key}` (any Samsung KEY_*, e.g. KEY_HDMI1). Report from ok:true only.

**Volume, honestly:** sound goes out to the soundbar over OPTICAL, which carries no control. `tv volume`/`mute` change the TV's own speakers only, which are silent: they do NOT change what he hears. Say so if he asks for louder/quieter on the TV or PS5: the soundbar's own remote does it (an IR blaster is planned once the first client pays).

**Soundbar** (Bluetooth soundbar, optical from the TV): no network control, but it is paired with his phone over Bluetooth as exactly "Triamb" (TRIAMB and Triamb's WH-1000XM4 are other devices). "Play X on the soundbar / not on my phone" = route the PHONE to the bar, then play. Use `macro.run` if a soundbar routine exists. Otherwise the terminal route (about 10 s, tested 2026-11-10), one step after another:
1. Check: `shizuku.shell {command: "dumpsys bluetooth_manager", grep: "mActiveDevice|A2dpStateMachine state"}`. `state=Connected` with mActiveDevice ending F0:ED = already on the bar: skip to 4.
2. `shizuku.shell {command: "cmd bluetooth_manager enable"}`, then `shizuku.shell {command: "am start -a android.settings.BLUETOOTH_SETTINGS"}`, `phone.wait {ms: 1500}`, `phone.tap_match {text: "Triamb", in_row: true}` (it taps with a real touch; the row is the connect button, Android has no connect command).
3. Confirm: `phone.wait {ms: 4000}`, then step 1 again with `expect: "state=Connected"`. Not connected = the bar is off or on another input: ask him to switch it on / press BLUETOOTH on the sub. Don't switch to the TV route silently (the TV wakes the PS5 too).
4. `spotify play` and read its `verified` block (it plays on the phone, which now plays through the bar).
   Quiet or a set volume? Set `phone.volume {stream: media, level}` AFTER step 3 and BEFORE play:
   Android keeps a separate volume per output, so a level set before the bar connects doesn't carry over (2026-11-10).
When it works, offer to save steps 2-4 as the "soundbar" routine (macro.save, his tap); always do step 1 yourself first and run the routine only when the bar is NOT connected (tapping a connected row can disconnect it). No terminal (Shizuku down)? The old way: Settings, Connections, Bluetooth by screen-driving, same tap_match.

**PS5**: on the TV's HDMI 2.1 input. Switch to it with `tv source` or `tv key KEY_HDMI…`. No network control of the PS5 itself (skipped on purpose): with the TV kept off, it can't be played.

**Spotify** `spotify {action}`: `playlists` (his own + Liked Songs count), `play {query, kind: track|album|artist|playlist}` (kind playlist tries HIS playlists first, e.g. "gym"), pause, resume, next, previous, `volume {percent}`, now_playing. He has Premium. "Not authorised" or "no active device": report it; `phone.media` controls whatever is already playing on the phone.

**Night lock** (his strict sleep rule; the gateway runs it, not you): at `night_start_hour` the TV goes off and is turned off again if switched back on, PC games are closed and blocked, and his night playlist opens on the phone (it plays to the soundbar over Bluetooth). Ends at `night_end_hour`. `night.status` shows it. Turning it on or changing the hours is `config.set {key: "night_start_hour"|"night_end_hour", value}` and asks his tap; tell him a tap is coming. Set the phone's lockdown to the same hours (`policy.set_lockdown`, also a tap) so the phone is locked too. `night.playlist {url}` sets the playlist (a YouTube or Spotify link of devotional songs). Skipping one night: `night.skip {reason}` only for a real reason (a match going long is not one unless he made it a rule), and say it's logged.
