import asyncio

from gateway import approvals


def test_first_tap_in_the_app_decides(monkeypatch):
    pushed = []

    async def push(msg):
        pushed.append(msg)
    monkeypatch.setattr(approvals.hub, "push", push)

    async def flow():
        assert await approvals.ask("r1", "Mimir wants to run calendar.delete", "{}", 0.01) == "pending"
        assert [a["id"] for a in approvals.pending()] == ["r1"]  # the app shows the card
        assert await approvals.resolve("r1", True)
        assert await approvals.ask("r1", "x", "{}", 0.01) == "allow"  # the waiting call sees his tap
        assert not await approvals.resolve("r1", False)  # a second tap changes nothing
        assert approvals.pending() == []
    asyncio.run(flow())
    assert [m["type"] for m in pushed] == ["approval", "approval_done"]
