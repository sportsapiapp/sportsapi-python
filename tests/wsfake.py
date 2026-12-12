"""A local WebSocket server that plays one script per connection, in a background thread."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve

Script = Callable[["Conn"], Awaitable[None]]

WELCOME = {"type": "welcome", "protocol": 5, "heartbeatMs": 30000, "maxChannels": 50, "replay": True}


class Conn:
    def __init__(self, ws: ServerConnection) -> None:
        self.ws = ws

    async def send(self, frame: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(frame))

    async def recv(self) -> dict[str, Any]:
        frame: dict[str, Any] = json.loads(await asyncio.wait_for(self.ws.recv(), 5))
        return frame

    async def close(self, code: int, reason: str) -> None:
        await self.ws.close(code, reason)

    def cut(self) -> None:
        """Drop the TCP connection without a close frame (the client sees 1006, as when a proxy cuts it)."""
        self.ws.transport.abort()


class FakeServer:
    """Connection n runs scripts[n]; every frame a client sends is recorded in `received`."""

    def __init__(self, scripts: list[Script]) -> None:
        self.scripts = scripts
        self.connections = 0
        self.paths: list[str] = []
        self.errors: list[BaseException] = []
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._server: Server | None = None
        self.port = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> FakeServer:
        self._thread.start()
        self._ready.wait(5)
        return self

    def __exit__(self, *_: object) -> None:
        async def stop() -> None:
            if self._server:
                self._server.close()
                await self._server.wait_closed()

        asyncio.run_coroutine_threadsafe(stop(), self._loop).result(5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        self._loop.close()
        if self.errors:
            raise self.errors[0]

    def url(self, n: int) -> str:
        return f"ws://127.0.0.1:{self.port}/?ticket=t{n}"

    async def _handler(self, ws: ServerConnection) -> None:
        n = self.connections
        self.connections += 1
        self.paths.append(ws.request.path if ws.request else "")
        if n >= len(self.scripts):
            await ws.close(1011, "no script")
            return
        try:
            await self.scripts[n](Conn(ws))
            await ws.wait_closed()
        except Exception as exc:  # recorded and re-raised in the test thread
            from websockets.exceptions import ConnectionClosed

            if not isinstance(exc, ConnectionClosed):
                self.errors.append(exc)
                # A policy close ends the client's stream, so the test fails instead of hanging.
                await ws.close(1008, "fake server script failed")

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)

        async def start() -> None:
            self._server = await serve(self._handler, "127.0.0.1", 0)
            self.port = next(iter(self._server.sockets)).getsockname()[1]
            self._ready.set()

        self._loop.run_until_complete(start())
        self._loop.run_forever()
