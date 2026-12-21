from gateway.state import Store


def test_kv_roundtrip(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.get("todos", []) == []
    s.put("todos", [{"id": "1", "text": "x"}])
    assert s.get("todos")[0]["text"] == "x"
    s.close()


def test_events_and_lessons(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.log_event("doomscroll", {"app": "insta", "duration_seconds": 60})
    evs = s.recent_events("doomscroll")
    assert evs[0]["payload"]["app"] == "insta"
    lesson = s.add_lesson("whatsapp send button is e7 after typing")
    assert lesson["id"]
    assert s.lessons()[0]["text"].startswith("whatsapp")
    s.close()
