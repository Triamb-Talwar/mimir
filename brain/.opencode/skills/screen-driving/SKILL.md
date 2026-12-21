---
name: screen-driving
description: Operate phone apps by reading and tapping the screen, for jobs with no API or deep link. Load before multi-step phone UI work.
---

Ladder, highest rung that works: deep link `phone.open_url {url, package?}` (whatsapp://, spotify:, geo:, https) > `phone.contact_lookup {name}` > `phone.open_app {package}` > resource id `phone.tap_id {id}` > element id `phone.tap_element {id}` from the latest `describe_screen` > `phone.tap_text` > `tap_coordinates` (last resort; say so, it means a tool is missing). No OCR exists.

Loop:
1. `phone.open_app`, then `phone.wait {ms:1500}`, then `phone.describe_screen` (compact tree with ids e1, e2 and resource ids).
2. Tap by id, type with `phone.type_text`, `phone.press_key`, `swipe`, `scroll`, `back`, `home`.
3. Batch obvious steps with `operator_run_steps {steps:[{tool,args}], observe_after}` (max 15, stops at first failure).
4. Two failures on the same element: switch method, never a third identical retry. Replan from a fresh `describe_screen`.
5. Budget about 30 tool calls; then stop and report where you got.
6. ok:true on a send/call is confirmation; stop. Don't open recents to verify open_app.

Before driving, check `macro.list`: a saved routine for this job is the best known recipe: `macro.run {name}` when the situation matches (no screen-reading, far cheaper), or follow its steps yourself and skip what doesn't fit. If it stops, finish your own way and offer to update it.

Worth repeating later? If it was really a URL, save a shortcut: `tools.define_shortcut {name, url_template, description}` (placeholders like `{query}`, called as `shortcut.<name>`); check `tools.list_shortcuts` first. If it was a tap sequence that WORKED, save it: `macro.save {name, steps, note}` with the exact operator steps you used, plus a `screen.assert_text {text}` step after each screen change so a changed app stops the replay instead of tapping blind. Only save what worked. If it needs code, hand it to Claude (claude-handoff). When an approach failed or he corrected you, `lessons_add` ("When X: Y failed, do Z instead").

Packages: WhatsApp com.whatsapp, ExampleSocial com.examplesocial, YouTube com.google.android.youtube, Chrome com.android.chrome, Gmail com.google.android.gm, Settings com.android.settings, Camera com.sec.android.app.camera, Spotify com.spotify.music, Maps com.google.android.apps.maps.
