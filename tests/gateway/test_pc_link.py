"""The PC calls home: a queued call reaches the PC's poll and its answer comes back."""

import asyncio

from gateway import pc_link


def test_call_round_trips_through_the_pcs_poll():
    async def scenario():
        pc_link._queue = None
        pc_link._pending.clear()
        assert await pc_link.call("agent", "GET", "/games/status") is None  # PC not polling yet

        async def pc():
            commands = await pc_link.poll()
            assert commands[0]["path"] == "/games/status"
            pc_link.result({"id": commands[0]["id"], "status": 200, "json": {"ok": True}})

        poller = asyncio.create_task(pc())
        await asyncio.sleep(0)  # the PC starts polling -> online
        answer = await pc_link.call("agent", "GET", "/games/status", timeout=5)
        await poller
        assert answer["json"] == {"ok": True}

    asyncio.run(scenario())


def test_a_call_nobody_waits_for_is_never_handed_out():
    async def scenario():
        pc_link._queue = None
        pc_link._pending.clear()
        pc_link._last_poll = __import__("time").monotonic()  # online
        assert await pc_link.call("agent", "POST", "/games/extend", json={"minutes": 30}, timeout=0.01) is None
        pc_link.POLL_HOLD_SECONDS, hold = 0.05, pc_link.POLL_HOLD_SECONDS
        try:
            assert await pc_link.poll() == []  # the timed-out extension is dropped
        finally:
            pc_link.POLL_HOLD_SECONDS = hold

    asyncio.run(scenario())
