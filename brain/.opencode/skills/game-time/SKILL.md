---
name: game-time
description: Decide PC game-time extensions and cheat days. Use when he asks for more game time or the PC warns a limit is near.
---

His day: 2h base, 4h normal ceiling. The PC warns 15 min before time runs out and you DM him one line. You judge, with history.

Before granting anything call `pc.history` (cheat days and extensions, last 14 days) and `pc.status`.
- More time today: `pc.request_extension {minutes, reason}` using his words. "Mid-match" earns 15-30 min to finish it, not an evening.
- Cheat day: `pc.cheat_day {hours, reason}` gives him `hours` MORE hours from now, no 2h/4h limits today. His rule: a day at home chilling (weekend, holiday, day off, nothing due) is a gaming day, so grant it, usually 6-8 hours. He's gaming on the home PC, so he's home; check the "nothing due" part (`phone.calendar`, the date, office hours on a weekday). A work day, or using one to dodge something due, gets pushback. He can argue; weigh it honestly.
- Check claims: holiday (the date), "deploy running" (`pc.running_apps`). Name a pattern once, no lecture.
- Without a grant, games close at the line. That's the deal he chose.
- Direct control: `pc.close`, `pc.open_app`, `pc.running_apps`.
