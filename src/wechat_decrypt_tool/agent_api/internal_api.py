"""In-process calls to this backend's own HTTP API.

Agent tools reuse the existing `/api/...` handlers (message parsing, search,
moments, favorites, ...) instead of re-reading sqlite. Requests go through the
ASGI app directly, so no socket is involved, and carry a process-local secret
that `access_control` accepts in place of an API token.
"""

from __future__ import annotations

import secrets
from typing import Any, Optional

import httpx

INTERNAL_HEADER = "x-wechat-tool-internal"
# Regenerated on every start; never written to disk or returned by any route.
INTERNAL_SECRET = secrets.token_urlsafe(32)


class InternalApiError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _error_message(response: httpx.Response) -> str:
    detail: Any = None
    try:
        detail = response.json().get("detail")
    except Exception:
        detail = None
    if isinstance(detail, dict):
        detail = detail.get("message") or detail
    text = str(detail if detail else response.text[:300]).strip()
    return f"{response.request.method} {response.request.url.path} -> {response.status_code}: {text}"


class InternalApi:
    def __init__(self, app: Any = None, *, timeout: float = 120.0):
        self._app = app
        self._timeout = timeout

    def _client(self) -> httpx.AsyncClient:
        app = self._app
        if app is None:
            from ..api import app as backend_app

            app = backend_app
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 0)),
            base_url="http://127.0.0.1",
            headers={INTERNAL_HEADER: INTERNAL_SECRET},
            timeout=self._timeout,
        )

    @staticmethod
    def _clean(params: Optional[dict[str, Any]]) -> dict[str, Any]:
        cleaned: dict[str, Any] = {}
        for key, value in (params or {}).items():
            if value is None or value == "":
                continue
            cleaned[key] = str(value).lower() if isinstance(value, bool) else value
        return cleaned

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json: Any = None,
    ) -> httpx.Response:
        async with self._client() as client:
            response = await client.request(method, path, params=self._clean(params), json=json)
        if response.status_code >= 400:
            raise InternalApiError(response.status_code, _error_message(response))
        return response

    async def get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        return (await self.request("GET", path, params=params)).json()

    async def post(self, path: str, *, params: Optional[dict[str, Any]] = None, json: Any = None) -> Any:
        return (await self.request("POST", path, params=params, json=json)).json()

    async def get_bytes(self, path: str, params: Optional[dict[str, Any]] = None) -> tuple[bytes, str]:
        response = await self.request("GET", path, params=params)
        content_type = str(response.headers.get("content-type", "application/octet-stream")).split(";")[0].strip()
        return response.content, content_type
