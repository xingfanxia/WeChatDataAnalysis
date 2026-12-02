"""Let slow GET handlers notice that the client went away (fork).

`@app.middleware("http")` layers (Starlette's BaseHTTPMiddleware, two of them in
api.py) hide the server's `http.disconnect` from endpoints: inside them
`request.is_disconnected()` stays false after the browser has left. A handler
that downloads a large file first would keep downloading for nobody.

`ClientDisconnectWatch` sits outside those layers for a few GET paths. It takes
the (bodyless) request message from the server itself, hands it to the app when
asked, and meanwhile waits on the server's receive channel; the server answers
`http.disconnect` when the client closes the connection (or once the response
is complete). The handler reads the result through `client_gone(request)`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

CLIENT_GONE_SCOPE_KEY = "fork.client_gone"
WATCHED_PATHS = frozenset({"/api/sns/video_remote"})


class ClientDisconnectWatch:
    def __init__(self, app: ASGIApp, paths: Iterable[str] = WATCHED_PATHS) -> None:
        self.app = app
        self.paths = frozenset(paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "GET" or scope.get("path") not in self.paths:
            await self.app(scope, receive, send)
            return

        gone = asyncio.Event()
        scope[CLIENT_GONE_SCOPE_KEY] = gone
        first = await receive()
        if first.get("type") == "http.disconnect":
            gone.set()
        pending: list[Message] = [first]

        async def app_receive() -> Message:
            if pending:
                return pending.pop()
            await gone.wait()
            return {"type": "http.disconnect"}

        async def watch() -> None:
            if gone.is_set() or first.get("more_body"):
                return
            message = await receive()
            if message.get("type") == "http.disconnect":
                gone.set()

        watcher = asyncio.ensure_future(watch())
        try:
            await self.app(scope, app_receive, send)
        finally:
            watcher.cancel()


async def client_gone(request: Any) -> bool:
    """True once the client has disconnected (watched paths), else `request.is_disconnected()`."""
    scope = getattr(request, "scope", None)
    event = scope.get(CLIENT_GONE_SCOPE_KEY) if isinstance(scope, dict) else None
    if isinstance(event, asyncio.Event):
        return event.is_set()
    return bool(await request.is_disconnected())


def install_client_disconnect_watch(app: Any) -> None:
    """Called from api.py after the `@app.middleware("http")` layers, so it wraps them."""
    app.add_middleware(ClientDisconnectWatch)
