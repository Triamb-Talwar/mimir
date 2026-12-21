import asyncio

import pytest

from gateway import state as state_mod
from gateway import workboard
from gateway.config import settings


@pytest.fixture(autouse=True)
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(state_mod, "_store", None)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    pushed = []

    async def push(msg):
        pushed.append(msg)
        return 1
    monkeypatch.setattr(workboard.hub, "push", push)
    return pushed


def run(tool, **args):
    return asyncio.run(workboard.run(tool, args))


def test_a_task_runs_its_plan_and_asks_one_question(board):
    t = run("task.create", title="Pitch Mimir", steps=["find people", "draft notes"])["task"]
    run("task.step", id=t["id"], index=0, result="21 found")
    t = run("task.ask", id=t["id"], question="demo link?")["task"]
    assert t["status"] == "needs_input" and t["steps"][0] == {"name": "find people", "status": "done", "result": "21 found"}
    t = run("task.step", id=t["id"], name="draft notes", result="18 drafts")["task"]
    assert t["status"] == "working" and t["question"] == ""  # answered: the old question is gone
    assert run("task.done", id=t["id"], summary="ready")["task"]["status"] == "ready"
    assert [m["type"] for m in board] == ["task"] * 5  # the app hears every change


def test_bad_input_is_refused_not_mangled():
    assert not run("task.create", title="x", steps="a string")["ok"]  # DeepSeek's review: not one step per char
    assert not run("task.step", id="nope", index=0)["ok"]


def test_canvas_is_kept_and_pushed(board):
    c = run("canvas.show", title="Plan", html="<svg/>")
    assert c["ok"] and workboard.canvases()[0]["body"] == "<svg/>" and board[-1]["type"] == "canvas"


def test_a_task_left_working_is_settled_for_review(board):
    import time
    t0 = time.time() - 1
    t = run("task.create", title="Plan tomorrow", steps=["check", "draw"])["task"]
    run("task.step", id=t["id"], index=0, result="calendar clear")
    asyncio.run(workboard.settle(t0, "**Here's your Tuesday.**\nmore"))
    t = workboard.tasks()[0]
    assert t["status"] == "ready" and t["summary"] == "Here's your Tuesday."
