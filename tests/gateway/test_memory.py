"""Memory files and the daily session roll decision."""

import asyncio
from datetime import datetime

import pytest

from gateway import memory_jobs, tools
from gateway.config import settings


@pytest.fixture(autouse=True)
def brain_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "brain_dir", str(tmp_path))


def test_remember_forget_and_cap():
    r = asyncio.run(tools.run_tool("memory.remember", {"fact": "likes dal"}))
    assert r["ok"]
    text = (memory_jobs._memory_path()).read_text()
    assert text.startswith("# Memory") and "likes dal" in text
    for i in range(120):
        memory_jobs.remember({"fact": f"fact {i}"})
    lines = memory_jobs._memory_path().read_text().splitlines()
    assert len(lines) <= memory_jobs.MAX_LINES
    assert lines[0] == "# Memory" and "likes dal" not in "\n".join(lines) and "fact 119" in lines[-1]
    assert asyncio.run(tools.run_tool("memory.forget", {"text": "FACT 119"}))["removed"] == 1
    assert "fact 119" not in memory_jobs._memory_path().read_text()
    assert not memory_jobs.remember({})["ok"]


def test_day_log_and_seed(tmp_path):
    assert not memory_jobs.day({"date": "../x"})["ok"]
    assert not memory_jobs.day({"date": "2026-10-26"})["ok"]
    (tmp_path / "log").mkdir()
    (tmp_path / "log" / "2026-10-26.md").write_text("- cheat day\n")
    assert memory_jobs.day({"date": "2026-10-26"})["log"] == "- cheat day\n"
    assert memory_jobs.seed_message(datetime(2026, 10, 27, 9)).startswith("Yesterday, for context:")
    assert memory_jobs.seed_message(datetime(2026, 10, 28, 9)) is None


def test_roll_decision():
    d = datetime(2026, 10, 27, 3, 59)
    assert not memory_jobs.should_roll(d, None)
    d = datetime(2026, 10, 27, 4, 0)
    assert memory_jobs.should_roll(d, None)
    assert memory_jobs.should_roll(d, "2026-10-26")
    assert not memory_jobs.should_roll(d, "2026-10-27")
