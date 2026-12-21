"""Decide what a phone notification is worth.

The phone forwards every notification and waits for a verdict. Until now the
gateway only logged them and returned nothing, so the Dart side read a missing
`classification`, defaulted to "ignore", and no alert was ever surfaced -- the
whole triage path was wired up and dead.

Three verdicts:

  ignore              the overwhelming majority. Say nothing, store nothing.
  show_inside_mimir   worth knowing about, NOT worth unlocking the phone for.
                      This is the ambient-awareness win: learning that Dipesh
                      replied without opening WhatsApp and losing twenty minutes.
  temporary_unlock    rare. Something that genuinely cannot wait.

Rules first, model second -- the same escalation ladder used for phone actions.
Nearly every notification is decidable from its package alone, and a model call
per notification would be both slow and absurd given how many arrive in a day.
The model is for the digest, where judgement actually adds something.

The bar for `temporary_unlock` is deliberately high. This system exists to
reduce phone use; a classifier that unlocks generously defeats the entire point,
and "it might be important" is the reasoning that loses the evening.
"""

import re
from typing import Any

#: Direct human contact. Worth knowing about, not worth opening the phone for.
PEOPLE_PACKAGES = frozenset({
    "com.whatsapp",
    "com.whatsapp.w4b",
    "org.telegram.messenger",
    "org.thoughtcrime.securesms",          # Signal
    "com.google.android.apps.messaging",   # SMS
    "com.samsung.android.messaging",
    "com.microsoft.teams",
    "com.slack",
    "com.google.android.gm",               # Gmail
})

#: Incoming calls. The one everyday category that can justify an unlock.
CALL_PACKAGES = frozenset({
    "com.samsung.android.dialer",
    "com.google.android.dialer",
    "com.android.server.telecom",
    "com.android.dialer",
})

#: Precisely what this system exists to keep out. Never surfaced, never
#: unlocked -- an ExampleSocial notification is the beginning of the doomscroll,
#: not information.
NOISE_PACKAGES = frozenset({
    "com.examplesocial",
    "com.google.android.youtube",
    "com.twitter.android",
    "com.zhiliaoapp.musically",
    "com.reddit.frontpage",
    "in.mohalla.sharechat",
    "com.snapchat.android",
    "com.facebook.katana",
    "com.amazon.mShop.android.shopping",
    "com.flipkart.android",
    "com.google.android.apps.nbu.paisa.user",
    "com.android.systemui",
    "com.samsung.android.app.aodservice",
})

#: Words that move a message from "worth knowing" to "worth interrupting".
#: Matched whole-word so "surgery" does not trip on "surgeryx" and, more to the
#: point, so "urgently need the report" is caught while "burgundy" is not.
URGENT_PATTERN = re.compile(
    r"\b(urgent|emergency|asap|hospital|accident|ambulance|police|"
    r"911|112|100|deadline\s+today|prod\s+down|production\s+down|outage|"
    r"sev\s*1|p0|pager|on\s*call)\b",
    re.IGNORECASE,
)

#: How long an unlock buys. Short on purpose -- long enough to answer, not long
#: enough to end up back on reels.
UNLOCK_SECONDS = 300

_IGNORE = {"classification": "ignore", "reason": "not worth surfacing"}


def _text_of(event: dict[str, Any]) -> str:
    return " ".join(
        str(event.get(key) or "")
        for key in ("title", "text", "subText")
    ).strip()


def classify(event: dict[str, Any]) -> dict[str, Any]:
    """Verdict for one notification. Pure, cheap, and deterministic."""
    package = str(event.get("package") or "").strip().lower()
    if not package:
        return dict(_IGNORE, reason="no package")

    # Mimir talking to itself would be a feedback loop.
    if package == "com.triamb.mimir_app":
        return dict(_IGNORE, reason="own notification")

    if package in NOISE_PACKAGES:
        # Checked before anything else: an ExampleSocial DM saying "urgent" is
        # still ExampleSocial, and this is exactly the bypass a keyword rule would
        # otherwise open.
        return dict(_IGNORE, reason="from an app being blocked, by definition not urgent")

    text = _text_of(event)

    if package in CALL_PACKAGES:
        return {
            "classification": "temporary_unlock",
            "reason": "incoming call",
            "unlock_seconds": UNLOCK_SECONDS,
        }

    if package in PEOPLE_PACKAGES:
        if URGENT_PATTERN.search(text):
            return {
                "classification": "temporary_unlock",
                "reason": "a person, using words that read as genuinely urgent",
                "unlock_seconds": UNLOCK_SECONDS,
            }
        return {
            "classification": "show_inside_mimir",
            "reason": "a person got in touch — readable here without opening the app",
        }

    # Everything else -- system, delivery, banking, games, whatever -- is not
    # worth a word. An unrecognised package is not a reason to interrupt.
    return dict(_IGNORE, reason="unrecognised app")
