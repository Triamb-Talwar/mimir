import asyncio

import pytest

from gateway import screen_compact, tools, windows_agent
from gateway.phone_hub import hub


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _clear_screen_cache():
    screen_compact.last_screen_elements.clear()
    yield
    screen_compact.last_screen_elements.clear()


# ---- pc.* dispatch -----------------------------------------------------

def test_pc_status_builds_get(monkeypatch):
    calls = []

    async def fake_call(method, path, payload=None):
        calls.append((method, path, payload))
        return {"ok": True}

    monkeypatch.setattr(windows_agent, "call", fake_call)
    result = run(tools.run_tool("pc.status", {}))
    assert result == {"ok": True}
    assert calls == [("GET", "/games/status", None)]


def test_pc_open_app_builds_post_with_payload(monkeypatch):
    calls = []

    async def fake_call(method, path, payload=None):
        calls.append((method, path, payload))
        return {"ok": True}

    monkeypatch.setattr(windows_agent, "call", fake_call)
    result = run(tools.run_tool("pc.open_app", {"name": "notepad"}))
    assert result == {"ok": True}
    assert calls == [("POST", "/apps/open", {"name": "notepad"})]


def test_pc_aliases_match_canonical_routes(monkeypatch):
    calls = []

    async def fake_call(method, path, payload=None):
        calls.append((method, path))
        return {"ok": True}

    monkeypatch.setattr(windows_agent, "call", fake_call)
    for alias, canonical in [
        ("pc.game_status", "pc.status"),
        ("pc.start_grace", "pc.grace"),
        ("pc.block_game", "pc.block"),
        ("pc.close_game", "pc.close"),
    ]:
        calls.clear()
        run(tools.run_tool(alias, {}))
        run(tools.run_tool(canonical, {}))
        assert calls[0] == calls[1], f"{alias} should route like {canonical}"


def test_pc_focus_mode_maps_to_focus_mode_path(monkeypatch):
    calls = []

    async def fake_call(method, path, payload=None):
        calls.append((method, path, payload))
        return {"ok": True}

    monkeypatch.setattr(windows_agent, "call", fake_call)
    run(tools.run_tool("pc.focus_mode", {"mode": "deep_work"}))
    assert calls == [("POST", "/focus/mode", {"mode": "deep_work"})]


# ---- phone.describe_screen / read_screen compaction --------------------

def test_phone_describe_screen_compacts_and_caches(monkeypatch):
    raw = {
        "ok": True,
        "package": "com.example",
        "backend": "uiautomator",
        "text": ["Hello world", "Second line"],
        "clickable_elements": [
            {"label": "Send", "clickable": True, "bounds": {"center_x": 100, "center_y": 200}},
        ],
    }

    async def fake_call_phone_tool(name, args, confirmed=False):
        assert name == "phone.describe_screen"
        return raw

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    result = run(tools.run_tool("phone.describe_screen", {}))
    assert result["ok"] is True
    assert result["package"] == "com.example"
    assert result["elements"][0]["id"] == "e1"
    assert result["elements"][0]["bounds"] == {"center_x": 100, "center_y": 200}
    assert "text" not in result  # compact mode omits full text
    assert screen_compact.last_screen_elements["e1"]["label"] == "Send"


def test_phone_describe_screen_propagates_failure(monkeypatch):
    async def fake_call_phone_tool(name, args, confirmed=False):
        return {"ok": False, "error": "no phone connected"}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    result = run(tools.run_tool("phone.describe_screen", {}))
    assert result == {"ok": False, "error": "no phone connected"}


def test_phone_read_screen_forces_confirmed_false(monkeypatch):
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append((name, confirmed))
        return {"ok": True, "text": [], "clickable_elements": []}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    run(tools.run_tool("phone.read_screen", {"confirmed": True}))
    assert calls == [("phone.read_screen", False)]


# ---- phone.tap_element ---------------------------------------------------

def test_phone_tap_element_resolves_cached_bounds(monkeypatch):
    screen_compact.last_screen_elements["e1"] = {
        "label": "Send",
        "bounds": {"center_x": 42, "center_y": 84},
    }
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append((name, args, confirmed))
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    result = run(tools.run_tool("phone.tap_element", {"id": "e1"}))
    assert result["ok"] is True
    assert result["element_id"] == "e1"
    assert result["label"] == "Send"
    assert calls == [("phone.tap_coordinates", {"x": 42, "y": 84}, True)]


def test_phone_tap_element_unknown_id_errors():
    result = run(tools.run_tool("phone.tap_element", {"id": "e99"}))
    assert result["ok"] is False
    assert "e99" in result["error"]


# ---- other phone.* passthrough ------------------------------------------

def test_phone_other_forwards_confirmed_flag(monkeypatch):
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append((name, args, confirmed))
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    result = run(tools.run_tool("phone.tap_coordinates", {"x": 1, "y": 2, "confirmed": True}))
    assert result == {"ok": True}
    assert calls == [("phone.tap_coordinates", {"x": 1, "y": 2}, True)]


# ---- operator.ask_user ---------------------------------------------------

def test_operator_ask_user(monkeypatch):
    async def fake_ask_user(args):
        return {"ok": True, "response": "yes"}

    monkeypatch.setattr(hub, "ask_user", fake_ask_user)
    result = run(tools.run_tool("operator.ask_user", {"question": "continue?"}))
    assert result == {"ok": True, "response": "yes"}


# ---- operator.run_steps ---------------------------------------------------

def test_operator_run_steps_stops_on_first_failure(monkeypatch):
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append(name)
        if name == "phone.fail_step":
            return {"ok": False, "error": "boom"}
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    steps = [
        {"tool": "phone.tap_coordinates", "args": {"x": 1, "y": 2}},
        {"tool": "phone.fail_step", "args": {}},
        {"tool": "phone.tap_coordinates", "args": {"x": 3, "y": 4}},
    ]
    result = run(tools.run_tool("operator.run_steps", {"steps": steps}))
    assert result["ok"] is False
    assert result["failed_step"] == 2
    assert calls == ["phone.tap_coordinates", "phone.fail_step"]


def test_operator_run_steps_observe_after(monkeypatch):
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append(name)
        if name == "phone.describe_screen":
            return {"ok": True, "text": [], "clickable_elements": []}
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    steps = [{"tool": "phone.tap_coordinates", "args": {"x": 1, "y": 2}}]
    result = run(tools.run_tool("operator.run_steps", {"steps": steps, "observe_after": True}))
    assert result["ok"] is True
    assert calls == ["phone.tap_coordinates", "phone.describe_screen"]
    assert result["results"][-1]["tool"] == "phone.describe_screen"


def test_operator_run_steps_rejects_nested_operator_tools(monkeypatch):
    calls = []

    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append(name)
        return {"ok": True}

    monkeypatch.setattr(hub, "call_phone_tool", fake_call_phone_tool)
    for nested in ("operator.run_steps", "operator.ask_user"):
        calls.clear()
        steps = [
            {"tool": "phone.tap_coordinates", "args": {"x": 1, "y": 2}},
            {"tool": nested, "args": {}},
            {"tool": "phone.tap_coordinates", "args": {"x": 3, "y": 4}},
        ]
        result = run(tools.run_tool("operator.run_steps", {"steps": steps}))
        assert result["ok"] is False
        assert result["failed_step"] == 2
        assert result["results"][-1]["result"]["error"] == "nested operator tools not allowed in run_steps"
        assert calls == ["phone.tap_coordinates"]  # loop stopped, third step never ran


def test_operator_run_steps_rejects_empty():
    result = run(tools.run_tool("operator.run_steps", {"steps": []}))
    assert result["ok"] is False


def test_operator_run_steps_caps_at_15():
    steps = [{"tool": "phone.noop", "args": {}} for _ in range(16)]
    result = run(tools.run_tool("operator.run_steps", {"steps": steps}))
    assert result["ok"] is False
    assert "15" in result["error"]


# ---- lessons -------------------------------------------------------------

def test_lessons_add_and_list(monkeypatch):
    added = []

    class FakeStore:
        def add_lesson(self, text):
            lesson = {"id": "abc", "at": "now", "text": text}
            added.append(lesson)
            return lesson

        def lessons(self, limit=100):
            return added

    monkeypatch.setattr(tools, "store", lambda: FakeStore())
    result = run(tools.run_tool("lessons.add", {"text": "always confirm SMS"}))
    assert result == {"ok": True, "lesson": added[0]}
    listing = run(tools.run_tool("lessons.list", {}))
    assert listing == {"ok": True, "lessons": added}


def test_lessons_add_missing_text_errors():
    result = run(tools.run_tool("lessons.add", {}))
    assert result == {"ok": False, "error": "missing text"}
    result = run(tools.run_tool("lessons.add", {"text": "   "}))
    assert result == {"ok": False, "error": "missing text"}


# ---- unknown ---------------------------------------------------------------

def test_unknown_tool_errors():
    result = run(tools.run_tool("nonsense.tool", {}))
    assert result == {"ok": False, "error": "unknown tool nonsense.tool"}


# ---- phone.whatsapp_send (addressed, not screen-driven) ------------------
#
# The point of these tests is the negative assertion: a normal send must never
# touch OCR or raw coordinates. Rung 4 is where the old implementation lived,
# and where cost and flakiness came from, so "no ocr_* and no tap_coordinates"
# is the regression this guards.

_OCR_TOOLS = {"phone.ocr_find", "phone.ocr_tap", "phone.tap_coordinates", "phone.describe_screen"}


@pytest.fixture
def no_sleep(monkeypatch):
    """Settle delays are real on a phone but pure latency in a test."""

    async def instant(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", instant)


def _phone_stub(calls, responses):
    async def fake_call_phone_tool(name, args, confirmed=False):
        calls.append((name, args))
        defaults = {"phone.foreground_app": {"ok": True, "package": "com.whatsapp"},
                    "phone.read_screen": {"ok": True, "text": []}}  # send button gone = sent
        return responses.get(name, defaults.get(name, {"ok": True}))

    return fake_call_phone_tool


def test_normalise_msisdn_strips_contact_formatting():
    assert tools._normalise_msisdn("+91 98765-43210") == "+919876543210"
    assert tools._normalise_msisdn("(022) 2851 1234") == "02228511234"
    assert tools._normalise_msisdn("  +1 555 010 0000  ") == "+15550100000"
    # A '+' anywhere but the front is punctuation, not a country-code marker.
    assert tools._normalise_msisdn("555+123") == "555123"


def test_whatsapp_send_resolves_contact_then_deep_links(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {"ok": True, "name": "Vishu CSE", "number": "+91 98765 43210"},
                "phone.tap_id": {"ok": True, "found": True},
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Vishu CSE", "text": "hello there"}))

    assert result["ok"] is True
    assert result["sent_to"] == "Vishu CSE"
    assert result["phone"] == "+919876543210"

    names = [name for name, _ in calls]
    assert names == ["phone.contact_lookup", "phone.open_url", "phone.foreground_app",
                     "phone.tap_id", "phone.read_screen"]
    # Nothing on rung 4 -- this is the whole point.
    assert not _OCR_TOOLS.intersection(names)

    url = dict(calls[1][1])["url"]
    # Bare international digits -- no leading "+", which would decode to a space.
    assert url.startswith("whatsapp://send?phone=919876543210")
    assert "+" not in url.split("&text=")[0]
    assert "hello%20there" in url
    assert dict(calls[1][1])["package"] == "com.whatsapp"

    assert dict(calls[3][1])["id"] == "com.whatsapp:id/send"


def test_whatsapp_send_accepts_an_explicit_number_and_skips_lookup(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub, "call_phone_tool", _phone_stub(calls, {"phone.tap_id": {"ok": True}})
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"phone": "+1 555 0100", "text": "yo"}))

    assert result["ok"] is True
    assert result["phone"] == "+15550100"
    assert [name for name, _ in calls] == ["phone.open_url", "phone.foreground_app",
                                           "phone.tap_id", "phone.read_screen"]


def test_whatsapp_send_refuses_an_ambiguous_contact_without_opening_anything(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {
                    "ok": False,
                    "ambiguous": True,
                    "error": "more than one contact matches 'Vishu' equally well — ask which one",
                    "matches": [{"name": "Vishu CSE"}, {"name": "Vishu Talwar"}],
                }
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Vishu", "text": "hi"}))

    assert result["ok"] is False
    assert result["ambiguous"] is True
    assert len(result["matches"]) == 2
    # Critically: it must not have opened a chat or sent anything.
    assert [name for name, _ in calls] == ["phone.contact_lookup"]


def test_whatsapp_send_surfaces_a_missing_contacts_permission(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {
                    "ok": False,
                    "error": "READ_CONTACTS is not granted",
                    "needs_permission": "android.permission.READ_CONTACTS",
                }
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Mum", "text": "hi"}))

    assert result["ok"] is False
    assert result["needs_permission"] == "android.permission.READ_CONTACTS"
    assert [name for name, _ in calls] == ["phone.contact_lookup"]


def test_whatsapp_send_falls_back_to_content_description_when_the_id_moves(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {"ok": True, "name": "Mum", "number": "555"},
                "phone.tap_id": {"ok": False, "error": "no node with id com.whatsapp:id/send"},
                "phone.tap_text": {"ok": True, "matched": "Send"},
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Mum", "text": "hi"}))

    assert result["ok"] is True
    assert [name for name, _ in calls] == [
        "phone.contact_lookup",
        "phone.open_url",
        "phone.foreground_app",
        "phone.tap_id",
        "phone.tap_text",
        "phone.read_screen",
    ]


def test_whatsapp_send_reports_an_unsent_message_honestly(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {"ok": True, "name": "Mum", "number": "555"},
                "phone.tap_id": {"ok": False, "error": "not found"},
                "phone.tap_text": {"ok": False, "error": "text not visible"},
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Mum", "text": "hi"}))

    assert result["ok"] is False
    assert "NOT sent" in result["error"]
    assert result["sent_to"] == "Mum"


def test_whatsapp_send_refuses_to_tap_in_the_wrong_app(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(
        calls, {"phone.foreground_app": {"ok": True, "package": "com.sec.android.app.launcher"}}))
    result = run(tools.run_tool("phone.whatsapp_send", {"phone": "555", "text": "hi"}))
    assert result["ok"] is False and "launcher" in result["error"]
    assert "phone.tap_id" not in [n for n, _ in calls]


def test_whatsapp_send_is_not_ok_while_the_text_sits_in_the_compose_box(monkeypatch, no_sleep):
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(
        [], {"phone.read_screen": {"ok": True, "elements": [{"id": "com.whatsapp:id/send"}]}}))
    result = run(tools.run_tool("phone.whatsapp_send", {"phone": "555", "text": "hi"}))
    assert result["ok"] is False and "NOT sent" in result["error"]


def test_whatsapp_send_stops_when_the_deep_link_will_not_open(monkeypatch, no_sleep):
    calls = []
    monkeypatch.setattr(
        hub,
        "call_phone_tool",
        _phone_stub(
            calls,
            {
                "phone.contact_lookup": {"ok": True, "name": "Mum", "number": "555"},
                "phone.open_url": {"ok": False, "error": "activity not found"},
            },
        ),
    )
    result = run(tools.run_tool("phone.whatsapp_send", {"contact": "Mum", "text": "hi"}))

    assert result["ok"] is False
    # Surfaces the phone's own reason rather than a generic one.
    assert result["error"] == "activity not found"
    # No send attempt on a chat that never opened.
    assert "phone.tap_id" not in [name for name, _ in calls]


def test_whatsapp_send_requires_text_and_a_recipient():
    assert run(tools.run_tool("phone.whatsapp_send", {"contact": "Mum"}))["ok"] is False
    assert run(tools.run_tool("phone.whatsapp_send", {"text": "hi"}))["ok"] is False


def test_new_addressable_tools_pass_through_to_the_phone(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(calls, {}))
    run(tools.run_tool("phone.open_url", {"url": "spotify:track:abc"}))
    run(tools.run_tool("phone.tap_id", {"id": "com.whatsapp:id/send"}))
    run(tools.run_tool("phone.contact_lookup", {"name": "Mum"}))
    assert [name for name, _ in calls] == ["phone.open_url", "phone.tap_id", "phone.contact_lookup"]


# ---- phone.navigate ------------------------------------------------------

def test_navigate_starts_turn_by_turn_with_an_encoded_destination(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(calls, {}))
    result = run(tools.run_tool("phone.navigate", {"destination": "Cyber Hub, Gurgaon"}))

    assert result["ok"] is True
    assert result["destination"] == "Cyber Hub, Gurgaon"
    name, args = calls[0]
    assert name == "phone.open_url"
    # Spaces must be encoded or the destination silently truncates.
    assert args["url"] == "google.navigation:q=Cyber%20Hub%2C%20Gurgaon"
    assert args["package"] == "com.google.android.apps.maps"


def test_navigate_maps_spoken_travel_modes(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(calls, {}))
    run(tools.run_tool("phone.navigate", {"destination": "home", "mode": "walking"}))
    assert calls[0][1]["url"].endswith("&mode=w")

    calls.clear()
    run(tools.run_tool("phone.navigate", {"destination": "home", "mode": "train"}))
    assert calls[0][1]["url"].endswith("&mode=l")


def test_navigate_rejects_an_unknown_mode_without_calling_the_phone(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(calls, {}))
    result = run(tools.run_tool("phone.navigate", {"destination": "home", "mode": "teleport"}))
    assert result["ok"] is False
    assert "teleport" in result["error"]
    assert calls == []


def test_navigate_needs_a_destination():
    assert run(tools.run_tool("phone.navigate", {}))["ok"] is False


def test_navigate_surfaces_a_phone_side_failure(monkeypatch):
    monkeypatch.setattr(
        hub, "call_phone_tool", _phone_stub([], {"phone.open_url": {"ok": False, "error": "activity not found"}})
    )
    result = run(tools.run_tool("phone.navigate", {"destination": "home"}))
    assert result["ok"] is False
    assert result["error"] == "activity not found"


def test_media_and_timer_pass_through_to_the_phone(monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "call_phone_tool", _phone_stub(calls, {}))
    run(tools.run_tool("phone.play_media", {"query": "Sunflower", "package": "com.spotify.music"}))
    run(tools.run_tool("phone.set_timer", {"minutes": 10, "label": "pasta"}))
    assert [name for name, _ in calls] == ["phone.play_media", "phone.set_timer"]


# ---- todos and reminders -------------------------------------------------
# These existed as HTTP endpoints the app uses, but were never in the agent's
# dispatch -- so "remind me to call the plumber" had no tool behind it.

@pytest.fixture
def fresh_store(monkeypatch, tmp_path):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "n.db")))
    yield


def test_agent_can_add_and_list_a_todo(fresh_store):
    out = run(tools.run_tool("todo.add", {"text": "call the plumber"}))
    assert out["ok"] is True
    assert out["todo"]["text"] == "call the plumber"
    listed = run(tools.run_tool("todo.list", {}))
    assert [t["text"] for t in listed["todos"]] == ["call the plumber"]


def test_completing_a_todo_works_by_text_not_just_id(fresh_store):
    """So "mark the plumber one done" works without looking up an id."""
    run(tools.run_tool("todo.add", {"text": "call the plumber"}))
    out = run(tools.run_tool("todo.done", {"id": "Call The Plumber"}))
    assert out["ok"] is True
    assert run(tools.run_tool("todo.list", {}))["todos"] == []
    assert len(run(tools.run_tool("todo.list", {"include_done": True}))["todos"]) == 1


def test_completing_something_that_does_not_exist_says_so(fresh_store):
    out = run(tools.run_tool("todo.done", {"id": "nope"}))
    assert out["ok"] is False
    assert "nope" in out["error"]


def test_reminder_needs_a_real_time(fresh_store):
    out = run(tools.run_tool("reminder.add", {"text": "bins", "when": "tonight"}))
    assert out["ok"] is False and "It is now" in out["error"]


def test_empty_text_is_refused(fresh_store):
    assert run(tools.run_tool("todo.add", {"text": "  "}))["ok"] is False
    assert run(tools.run_tool("reminder.add", {}))["ok"] is False
