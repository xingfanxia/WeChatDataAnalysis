"""MCP endpoint: Streamable HTTP at `/mcp` (stateless, JSON responses).

Every request to `/mcp` is authenticated by `access_control` (API token, Host
and Origin checks) before it reaches this handler, so stateless mode means
every request is authenticated on its own; no session id is needed. The SDK
serves both the 2026-07-28 per-request protocol and the older initialize
handshake.

The SDK's session manager needs a running task group. api.py has no lifespan
hook for it, so the manager is started lazily on the first request in a
background task bound to the running event loop, and stopped on shutdown.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from ..agent_api.internal_api import InternalApi
from ..agent_api.mcp_server import build_server
from ..agent_api.registry import ToolContext
from ..logging_config import get_logger

logger = get_logger(__name__)


class McpHttpEndpoint:
    """ASGI app for `/mcp` that owns a lazily started session manager."""

    def __init__(self) -> None:
        self._lock: Optional[asyncio.Lock] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._manager: Optional[StreamableHTTPSessionManager] = None
        self._task: Optional[asyncio.Task[Any]] = None
        self._stop: Optional[asyncio.Event] = None

    def _running(self) -> bool:
        return (
            self._manager is not None
            and self._task is not None
            and not self._task.done()
            and self._loop is asyncio.get_running_loop()
        )

    async def _ensure_started(self) -> StreamableHTTPSessionManager:
        loop = asyncio.get_running_loop()
        if self._running():
            assert self._manager is not None
            return self._manager
        if self._lock is None or self._loop is not loop:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._running():
                assert self._manager is not None
                return self._manager
            server = build_server(lambda: ToolContext(api=InternalApi(), caller="mcp"))
            manager = StreamableHTTPSessionManager(app=server, json_response=True, stateless=True)
            ready = asyncio.Event()
            stop = asyncio.Event()

            async def run() -> None:
                async with manager.run():
                    ready.set()
                    await stop.wait()

            task = loop.create_task(run(), name="mcp-session-manager")
            waiter = loop.create_task(ready.wait())
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
            if not ready.is_set():
                waiter.cancel()
                task.result()  # re-raise the startup failure
                raise RuntimeError("MCP session manager stopped during startup")
            self._loop, self._manager, self._task, self._stop = loop, manager, task, stop
            logger.info("[mcp] streamable HTTP session manager started")
            return manager

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        manager = await self._ensure_started()
        await manager.handle_request(scope, receive, send)

    async def shutdown(self) -> None:
        task, stop = self._task, self._stop
        self._manager = self._task = self._stop = None
        if stop is not None:
            stop.set()
        if task is not None and self._loop is asyncio.get_running_loop():
            try:
                await asyncio.wait_for(task, timeout=5)
            except Exception:
                task.cancel()


MCP_ENDPOINT = McpHttpEndpoint()

router = APIRouter()
# FastAPI's include_router copies these into the app's shutdown handlers.
router.on_shutdown.append(MCP_ENDPOINT.shutdown)
router.add_route("/mcp", MCP_ENDPOINT, methods=["GET", "POST", "DELETE"], include_in_schema=False)
