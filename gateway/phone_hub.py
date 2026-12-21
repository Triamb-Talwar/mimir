import asyncio
import json
import logging
import time
import uuid
from typing import Awaitable, Callable

from fastapi import WebSocket, WebSocketDisconnect

from .config import settings

log = logging.getLogger("mimir.gateway.hub")

#: Every ping wakes the phone's radio. Every 15s is fine on wifi but keeps a
#: cellular radio awake all day, so ping like a chat app does: every few
#: minutes, just inside typical carrier NAT timeouts.
PING_INTERVAL = 240.0
STALE_AFTER = 600.0


class PhoneHub:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._last_pong: dict[WebSocket, float] = {}
        self._pending: dict[str, asyncio.Future[dict]] = {}
        # Which brain is driving right now ("Sonnet"/"DeepSeek"; "" = a direct tool call),
        # shown on his phone with each action so he can see who's on his screen.
        # ponytail: one global, fine while the Claude brain runs one turn at a time.
        self.driver = ""
        # Until when he has the phone (he touched it mid-job, or pressed Stop):
        # the brain may not drive it, so it has to stop and ask (2026-12-21).
        self.takeover_until = 0.0

    @property
    def connection_count(self) -> int:
        return len(self._connections)

    async def attach(
        self,
        websocket: WebSocket,
        on_message: Callable[[WebSocket, dict], Awaitable[None]],
    ) -> None:
        await websocket.accept()
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=10)
            hello = json.loads(raw)
            if hello.get("type") != "hello" or hello.get("token") != settings.shared_token:
                await self._close_4401(websocket)
                return
        except Exception:
            await self._close_4401(websocket)
            return
        self._connections.add(websocket)
        self._last_pong[websocket] = time.monotonic()
        log.info("phone connected. total=%d", len(self._connections))
        started, why = time.monotonic(), "server closed"
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    log.warning("ignoring malformed frame from phone")
                    continue
                if not isinstance(msg, dict):
                    log.warning("ignoring non-object frame from phone")
                    continue
                mtype = msg.get("type")
                if mtype == "server_pong":
                    self._last_pong[websocket] = time.monotonic()
                elif mtype in ("phone_tool_result", "operator_user_response"):
                    fut = self._pending.pop(str(msg.get("request_id", "")), None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                else:
                    await on_message(websocket, msg)
        except WebSocketDisconnect as exc:
            why = f"code {exc.code}"  # 1006 at regular gaps = NAT/idle kill; clustered at night = Doze
        except RuntimeError as exc:
            why = f"runtime: {exc}"
        finally:
            log.info("phone link closed after %ds (%s)", time.monotonic() - started, why)
            self._drop(websocket)

    @staticmethod
    async def _close_4401(websocket: WebSocket) -> None:
        try:
            await websocket.close(code=4401)
        except Exception:
            pass

    def _drop(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)
        self._last_pong.pop(websocket, None)
        if not self._connections and self._pending:
            pending, self._pending = self._pending, {}
            for fut in pending.values():
                if not fut.done():
                    fut.set_result({"ok": False, "error": "phone disconnected"})
        log.info("phone disconnected. total=%d", len(self._connections))

    async def _request(self, frame: dict, timeout: float) -> dict:
        if not self._connections:
            return {"ok": False, "error": "no phone connected"}
        request_id = uuid.uuid4().hex
        frame["request_id"] = request_id
        fut: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        await self.push(frame)
        try:
            reply = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            return {"ok": False, "error": f"phone did not answer within {timeout:.0f}s"}
        return reply

    async def call_phone_tool(self, name: str, args: dict, confirmed: bool = False) -> dict:
        if self.driver and time.time() < self.takeover_until and name not in ("phone.status", "phone.wait"):
            return {"ok": False, "error": "he took over the phone (touched it, or pressed Stop): stop driving it, "
                                          "tell him in one line where you got to, and ask before doing more"}
        # The self-update downloads ~120MB over mobile data before answering.
        timeout = 300.0 if name == "phone.update_app" else settings.phone_tool_timeout
        reply = await self._request(
            {"type": "phone_tool_request", "tool": name, "args": args, "confirmed": confirmed,
             "by": self.driver or "Mimir"},
            timeout,
        )
        if reply.get("ok") is False and "result" not in reply:
            return reply
        result = reply.get("result")
        return result if isinstance(result, dict) else {"ok": True, "result": result}

    async def ask_user(self, args: dict) -> dict:
        frame = {"type": "operator_user_prompt", **args}
        reply = await self._request(frame, timeout=180.0)
        if reply.get("ok") is False and "response" not in reply:
            return reply
        return {
            "ok": True,
            "response": reply.get("response", ""),
            "cancelled": bool(reply.get("cancelled")),
            **({"error": reply["error"]} if reply.get("error") else {}),
        }

    async def push(self, message: dict) -> int:
        dead: list[WebSocket] = []
        text = json.dumps(message)
        for ws in list(self._connections):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._drop(ws)
        return len(self._connections)

    async def ping_loop(self) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL)
            now = time.monotonic()
            for ws in list(self._connections):
                if now - self._last_pong.get(ws, now) > STALE_AFTER:
                    self._drop(ws)
                    try:
                        await ws.close()
                    except Exception:
                        pass
            await self.push({"type": "server_ping"})


hub = PhoneHub()
