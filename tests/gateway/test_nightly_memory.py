"""The nightly pass reads the day's real conversation, writes the log, and
rewrites MEMORY.md only when the rewrite looks sane (a backup is kept)."""

import asyncio
import json
from datetime import date, datetime

import pytest

from gateway import brain, memory_jobs
from gateway.config import settings

DAY = date(2026, 11, 8)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from gateway import state as state_mod
    monkeypatch.setattr(state_mod, "_store", state_mod.Store(str(tmp_path / "t.db")))
    monkeypatch.setattr(settings, "brain_dir", str(tmp_path))
    (tmp_path / "MEMORY.md").write_text("# Memory\n- 2026-11-02 Day job at an office\n- 2026-10-29 Lives in Example City\n")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    at = datetime(2026, 11, 8, 18, 0).astimezone().isoformat()
    (sessions / "s.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"type": "user", "timestamp": at, "message": {"content": "I want to give you my spare WhatsApp number"}},
        {"type": "assistant", "timestamp": at, "message": {"content": [{"type": "text", "text": "Aye, which one?"},
                                                                        {"type": "tool_use", "name": "x"}]}},
        {"type": "user", "timestamp": at, "message": {"content": "<system-reminder>noise</system-reminder>"}},
    ]))
    monkeypatch.setattr(memory_jobs, "SESSIONS_DIR", sessions)
    seen = {}

    def answer(reply):
        async def fake(prompt):
            seen["prompt"] = prompt
            return reply
        monkeypatch.setattr(brain, "oneshot", fake)
    return tmp_path, seen, answer


def test_log_and_memory_come_from_the_conversation(setup):
    tmp, seen, answer = setup
    answer("=== LOG ===\n- He offered a spare WhatsApp number\n=== MEMORY ===\n# Memory\n"
           "- 2026-11-02 Day job at an office\n- 2026-10-29 Lives in Example City\n- 2026-11-08 Has a spare WhatsApp Business number")
    assert asyncio.run(memory_jobs.write_day_log(DAY)) is True
    assert "spare WhatsApp number" in seen["prompt"] and "noise" not in seen["prompt"]
    assert "spare WhatsApp" in (tmp / "log" / "2026-11-08.md").read_text()
    assert "Has a spare WhatsApp Business number" in (tmp / "MEMORY.md").read_text()
    assert "Lives in Example City" in (tmp / "MEMORY.md.bak").read_text()


def test_a_rewrite_that_wipes_memory_is_refused(setup):
    tmp, _, answer = setup
    answer("=== LOG ===\n- quiet day\n=== MEMORY ===\n# Memory\n")
    asyncio.run(memory_jobs.write_day_log(DAY))
    assert "Lives in Example City" in (tmp / "MEMORY.md").read_text()  # kept
    assert (tmp / "log" / "2026-11-08.md").exists()  # the log still lands
