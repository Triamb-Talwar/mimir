"""video.fetch refuses what it shouldn't touch before running anything."""

import asyncio

from gateway import video


def test_needs_a_link_or_one_of_his_files(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "WORK", tmp_path / "work")
    monkeypatch.setattr(video.files, "ROOT", tmp_path)
    assert asyncio.run(video.fetch({}))["ok"] is False
    assert asyncio.run(video.fetch({"url": "file:///etc/passwd"}))["ok"] is False
    out = asyncio.run(video.fetch({"file": "../../gateway/.env"}))  # nothing outside his files
    assert out["ok"] is False and "one he sent" in out["error"]
