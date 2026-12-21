"""Mimir extending itself, without being allowed to write code.

The compiler loop from the plan: when Mimir has to hand-drive the phone for
something it will be asked again, it should end up with a proper tool for it,
so the second time costs one addressed call instead of a screen-driving session.

The obvious way to do that is to let the agent write and register Python. That
is not what happens here. `write`, `edit` and `bash` are disabled on this agent
deliberately -- it operates a phone, and arbitrary code execution on the machine
holding the phone's session is a much bigger door than the feature is worth.

The observation that makes it safe: **most missing abilities are not code, they
are addresses.** "Open my Spotify liked songs", "start a Zoom link", "open the
Swiggy order page" are all a URI with a hole in it. So a shortcut here is
declarative -- a name and a URL template -- and executing one is just
`phone.open_url`, which the agent could already call directly. Persisting it
grants no new capability; it only means the discovery survives.

Anything that genuinely needs code becomes a *proposal*: recorded, surfaced for
review, and implemented by a person. Mimir identifies and specifies the gap,
which is the part that needs it to have been there; a human writes the code,
which is the part that needs judgement about what runs on the box.
"""

import re
from typing import Any
from urllib.parse import quote

from .state import store

_SHORTCUTS_KEY = "shortcuts"
_PROPOSALS_KEY = "tool_proposals"

#: Names are used as `shortcut.<name>`, so keep them boring and addressable.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

#: `{placeholder}` holes in a URL template.
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")

#: Schemes a shortcut may use. Restricted not because the agent could not
#: already call open_url with anything -- it could -- but because a *saved*
#: shortcut is used later, unread, possibly by a different model, and a stored
#: `file:` or `javascript:` URL is a much worse thing to have lying around than
#: a one-off call someone watched happen.
ALLOWED_SCHEMES = frozenset({
    "http", "https", "whatsapp", "spotify", "tel", "sms", "smsto", "mailto",
    "geo", "google.navigation", "intent", "content", "market", "tg", "slack",
    "zoomus", "msteams",
})


def _scheme_of(url: str) -> str:
    return url.split(":", 1)[0].strip().lower() if ":" in url else ""


def define(args: dict[str, Any]) -> dict[str, Any]:
    """Register a new addressable shortcut. Immediately callable afterwards."""
    name = str(args.get("name") or "").strip().lower()
    template = str(args.get("url_template") or args.get("url") or "").strip()
    description = str(args.get("description") or "").strip()

    if not NAME_PATTERN.match(name):
        return {"ok": False, "error": "name must be lowercase letters, digits and underscores"}
    if not template:
        return {"ok": False, "error": "missing url_template"}

    scheme = _scheme_of(template)
    if not scheme:
        return {"ok": False, "error": "url_template needs a scheme, e.g. spotify: or https://"}
    if scheme not in ALLOWED_SCHEMES:
        return {
            "ok": False,
            "error": f"scheme {scheme!r} is not allowed for a saved shortcut",
            "allowed": sorted(ALLOWED_SCHEMES),
        }

    params = sorted(set(PLACEHOLDER.findall(template)))
    shortcuts: dict[str, Any] = store().get(_SHORTCUTS_KEY, {}) or {}
    shortcuts[name] = {
        "url_template": template,
        "params": params,
        "description": description or f"opens {scheme}",
    }
    store().put(_SHORTCUTS_KEY, shortcuts)
    return {
        "ok": True,
        "name": name,
        "call_as": f"shortcut.{name}",
        "params": params,
        "description": shortcuts[name]["description"],
    }


def listing() -> dict[str, Any]:
    shortcuts: dict[str, Any] = store().get(_SHORTCUTS_KEY, {}) or {}
    return {
        "ok": True,
        "shortcuts": [
            {"name": name, "call_as": f"shortcut.{name}", **spec}
            for name, spec in sorted(shortcuts.items())
        ],
    }


def delete(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip().lower()
    shortcuts: dict[str, Any] = store().get(_SHORTCUTS_KEY, {}) or {}
    if name not in shortcuts:
        return {"ok": False, "error": f"no shortcut named {name!r}"}
    shortcuts.pop(name)
    store().put(_SHORTCUTS_KEY, shortcuts)
    return {"ok": True, "deleted": name}


def resolve(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Fill a shortcut's template, returning the URL to open."""
    shortcuts: dict[str, Any] = store().get(_SHORTCUTS_KEY, {}) or {}
    spec = shortcuts.get(name)
    if not spec:
        return {"ok": False, "error": f"no shortcut named {name!r}"}

    template = str(spec.get("url_template") or "")
    needed = PLACEHOLDER.findall(template)
    missing = [p for p in needed if not str(args.get(p) or "").strip()]
    if missing:
        return {"ok": False, "error": f"missing {', '.join(missing)}", "params": needed}

    url = template
    for param in needed:
        # Encoded on substitution: a value with a space or an ampersand would
        # otherwise silently truncate the URL at the hole.
        url = url.replace("{" + param + "}", quote(str(args[param]), safe=""))
    return {"ok": True, "url": url, "name": name}


def propose(args: dict[str, Any]) -> dict[str, Any]:
    """Record something that needs real code, for a person to implement.

    Mimir identifies and specifies the gap -- the part that needs it to have
    been there when the gap appeared. A human writes the code, which is the part
    that needs judgement about what runs on the machine holding the session.
    """
    purpose = str(args.get("purpose") or "").strip()
    if not purpose:
        return {"ok": False, "error": "missing purpose"}
    proposals: list[dict[str, Any]] = store().get(_PROPOSALS_KEY, []) or []
    entry = {
        "purpose": purpose,
        "trigger": str(args.get("trigger") or "").strip(),
        "sketch": str(args.get("sketch") or "").strip(),
        "hit_count": 1,
    }
    # If Mimir keeps hitting the same wall, that is the strongest possible
    # argument for building it -- so count rather than duplicate.
    for existing in proposals:
        if existing.get("purpose", "").lower() == purpose.lower():
            existing["hit_count"] = int(existing.get("hit_count", 1)) + 1
            store().put(_PROPOSALS_KEY, proposals)
            return {"ok": True, "recorded": "again", "hit_count": existing["hit_count"]}
    proposals.insert(0, entry)
    store().put(_PROPOSALS_KEY, proposals[:50])
    return {"ok": True, "recorded": "new", "hit_count": 1}


def proposals() -> dict[str, Any]:
    items: list[dict[str, Any]] = store().get(_PROPOSALS_KEY, []) or []
    return {
        "ok": True,
        # Most-repeated first: what Mimir keeps failing at is what to build.
        "proposals": sorted(items, key=lambda p: -int(p.get("hit_count", 1))),
    }
