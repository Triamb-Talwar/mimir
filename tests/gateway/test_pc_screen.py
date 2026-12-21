import asyncio

from gateway import tools


def test_click_by_name_locates_then_clicks(monkeypatch):
    calls = []

    async def call(method, path, payload=None):
        calls.append((path, payload))
        if path == "/screen/elements":
            return {"ok": True, "elements": []}  # Chrome exposes nothing: fall back to vision
        if path == "/screen/shot":
            return {"ok": True, "png_b64": "AA==", "width": 1920, "height": 1080, "scale": 1}
        return {"ok": True}

    async def describe(image, question):
        assert "1920x1080" in question
        return 'Sure: {"x": 120, "y": 44}'
    monkeypatch.setattr(tools.windows_agent, "call", call)
    monkeypatch.setattr(tools.vision, "describe", describe)
    out = asyncio.run(tools._pc_screen("click", {"target": "the Chrome address bar"}))
    assert out == {"ok": True, "clicked": [60, 22]}
    assert calls[-1] == ("/screen/click", {"target": "the Chrome address bar", "x": 60, "y": 22})


def test_not_visible_means_no_click(monkeypatch):
    async def call(method, path, payload=None):
        if path == "/screen/elements":
            return {"ok": True, "elements": []}
        assert path == "/screen/shot", "must not click what it can't see"
        return {"ok": True, "png_b64": "AA==", "width": 1920, "height": 1080, "scale": 1}

    async def describe(image, question):
        return '{"x": null}'
    monkeypatch.setattr(tools.windows_agent, "call", call)
    monkeypatch.setattr(tools.vision, "describe", describe)
    assert asyncio.run(tools._pc_screen("click", {"target": "a ghost"}))["ok"] is False


def test_an_exact_element_beats_vision(monkeypatch):
    async def call(method, path, payload=None):
        if path == "/screen/elements":
            return {"ok": True, "elements": [{"name": "File", "type": "MenuItem", "x": 27, "y": 8}]}
        assert path == "/screen/click", "no screenshot needed when the app names its buttons"
        return {"ok": True}
    monkeypatch.setattr(tools.windows_agent, "call", call)
    assert asyncio.run(tools._pc_screen("click", {"target": "file"})) == {"ok": True, "clicked": [27, 8]}


def test_a_phrase_that_names_the_element_finds_it(monkeypatch):
    async def call(method, path, payload=None):
        return {"ok": True, "elements": [{"name": "Minimize", "type": "Button", "x": 903, "y": 8},
                                         {"name": "Restore", "type": "Button", "x": 925, "y": 8}]}
    monkeypatch.setattr(tools.windows_agent, "call", call)
    assert asyncio.run(tools._pc_screen("find", {"target": "the Minimize button"})) == \
        {"ok": True, "x": 903, "y": 8, "via": "element"}
