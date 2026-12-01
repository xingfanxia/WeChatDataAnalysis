"""Access control: who may reach /api and /mcp, the token store, CORS and response headers."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from typing import Any, Optional

import httpx
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response

from wechat_decrypt_tool import access_control as ac
from wechat_decrypt_tool.agent_api.internal_api import InternalApi

PORT = 10494
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_TOOL_OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv(ac.ENV_TOKEN_KEY, raising=False)
    monkeypatch.delenv(ac.ENV_MCP_HOSTS_KEY, raising=False)
    monkeypatch.setenv(ac.ENV_UI_ORIGINS_KEY, "http://localhost:3034")
    ac.STORE.reset_cache()
    yield tmp_path
    ac.STORE.reset_cache()


def _app() -> FastAPI:
    app = FastAPI()
    # Upstream's permissive CORS, which install_access_control must replace.
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/chat/sessions")
    async def sessions():
        return {"sessions": []}

    @app.get("/api/keys")
    async def keys():
        return {"key": "fixture"}

    @app.get("/api/chat/media/image")
    async def media():
        return Response(b"img", media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.post("/mcp")
    async def mcp():
        return JSONResponse({"ok": True})

    @app.get("/")
    async def ui():
        return Response("<html></html>", media_type="text/html")

    from wechat_decrypt_tool.routers.access import router as access_router

    app.include_router(access_router)
    ac.install_access_control(app)
    return app


def _request(app: FastAPI, method: str, path: str, *, client: str = "127.0.0.1", headers: Optional[dict[str, str]] = None, **kw: Any) -> httpx.Response:
    async def go():
        transport = httpx.ASGITransport(app=app, client=(client, 51234))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as http:
            return await http.request(method, path, headers=headers or {}, **kw)

    return asyncio.run(go())


def _bearer() -> dict[str, str]:
    return {"Authorization": f"Bearer {ac.get_token()}"}


# --------------------------------------------------------------------------- token store


def test_token_file_created_0600_and_stable(env):
    token = ac.get_token()
    path = env / ac.ACCESS_FILENAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert token.startswith(ac.TOKEN_PREFIX) and len(token) > 40
    ac.STORE.reset_cache()
    assert ac.get_token() == token
    assert json.loads(path.read_text())["token"] == token


def test_rotate_and_env_override(env, monkeypatch):
    old = ac.get_token()
    new = ac.rotate_token()
    assert new != old and ac.verify_token(new) and not ac.verify_token(old)
    assert stat.S_IMODE((env / ac.ACCESS_FILENAME).stat().st_mode) == 0o600
    monkeypatch.setenv(ac.ENV_TOKEN_KEY, "wda_from_env_fixture_value_0123456789")
    assert ac.token_source() == "env"
    assert ac.verify_token("wda_from_env_fixture_value_0123456789")
    with pytest.raises(RuntimeError):
        ac.rotate_token()


# --------------------------------------------------------------------------- loopback UI requests


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({}, 200),
        ({"Origin": BASE}, 200),
        ({"Origin": "http://localhost:3034"}, 200),  # allowlisted dev origin
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://localhost:5555"}, 403),  # another localhost port is not this origin
        ({"Host": "evil.example:10494"}, 403),
        ({"Host": "127.0.0.1:9999"}, 403),
        ({"Host": f"localhost:{PORT}"}, 200),
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": "same-origin"}, 200),
        ({"Sec-Fetch-Site": "none"}, 200),
        ({"Sec-Fetch-Site": "cross-site", "Referer": "http://localhost:3034/chat"}, 200),
        ({"Sec-Fetch-Site": "cross-site", "Referer": "https://evil.example/"}, 403),
    ],
)
def test_loopback_api_requests(env, headers, expected):
    app = _app()
    assert _request(app, "GET", "/api/chat/sessions", headers=headers).status_code == expected


def test_no_cors_media_request_from_another_site_is_rejected(env):
    app = _app()
    # An <img> on a foreign page: no Origin, Sec-Fetch-Site cross-site.
    response = _request(app, "GET", "/api/chat/media/image", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "image"})
    assert response.status_code == 403


def test_private_media_headers(env):
    response = _request(_app(), "GET", "/api/chat/media/image")
    assert response.status_code == 200
    assert response.headers["cross-origin-resource-policy"] == "same-origin"
    assert response.headers["cache-control"] == "private, max-age=86400"


def test_cors_is_limited_to_allowlisted_origins(env):
    app = _app()
    ok = _request(app, "GET", "/api/chat/sessions", headers={"Origin": "http://localhost:3034"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3034"
    preflight = _request(
        app, "OPTIONS", "/api/chat/sessions", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}
    )
    assert preflight.status_code == 403
    assert "access-control-allow-origin" not in preflight.headers


# --------------------------------------------------------------------------- remote peers and the token


def test_remote_peer_cannot_use_api_even_with_token(env):
    app = _app()
    for path in ("/api/chat/sessions", "/api/keys", "/api/access/token", "/"):
        response = _request(app, "GET", path, client="192.168.1.20", headers={**_bearer(), "Host": f"192.168.1.5:{PORT}"})
        assert response.status_code == 403, path
    # Also from a loopback peer the token does not unlock a cross-site request.
    response = _request(app, "GET", "/api/keys", headers={**_bearer(), "Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_mcp_requires_token_everywhere(env):
    app = _app()
    assert _request(app, "POST", "/mcp").status_code == 401
    assert _request(app, "POST", "/mcp", headers={"Authorization": "Bearer wda_wrong"}).status_code == 401
    assert _request(app, "POST", "/mcp", headers=_bearer()).status_code == 200
    assert _request(app, "POST", "/mcp", headers={"X-MCP-Token": ac.get_token()}).status_code == 200
    assert _request(app, "POST", "/mcp", headers={**_bearer(), "Origin": "https://evil.example"}).status_code == 403
    assert _request(app, "POST", "/mcp", headers={**_bearer(), "Origin": "null"}).status_code == 403
    # The token is not accepted from a query string.
    assert _request(app, "POST", f"/mcp?token={ac.get_token()}").status_code == 401


def test_mcp_tunnel_host_needs_allowlisting(env):
    app = _app()
    headers = {**_bearer(), "Host": "box.example.ts.net"}
    assert _request(app, "POST", "/mcp", headers=headers).status_code == 403
    ac.set_mcp_allowed_hosts(["box.example.ts.net"])
    assert _request(app, "POST", "/mcp", headers=headers).status_code == 200
    # Allowlisting a host for /mcp does not open /api to it.
    assert _request(app, "GET", "/api/chat/sessions", headers=headers).status_code == 403
    remote = _request(app, "POST", "/mcp", client="100.64.0.7", headers=headers)
    assert remote.status_code == 200
    with pytest.raises(ValueError):
        ac.set_mcp_allowed_hosts(["https://bad/path"])


# --------------------------------------------------------------------------- in-process marker


def test_internal_marker_only_from_inprocess_transport(env):
    app = _app()
    # The pre-revision header name sent over a socket gets no special treatment.
    spoof = {"x-wechat-tool-internal": "anything", "wechat_tool.internal": "1"}
    assert _request(app, "GET", "/api/keys", client="192.168.1.20", headers={**spoof, "Host": f"127.0.0.1:{PORT}"}).status_code == 403
    assert _request(app, "GET", "/api/keys", headers={**spoof, "Sec-Fetch-Site": "cross-site"}).status_code == 403

    async def internal():
        return await InternalApi(app).get("/api/keys")

    assert asyncio.run(internal()) == {"key": "fixture"}


# --------------------------------------------------------------------------- settings routes


def test_access_routes_are_local_ui_only(env):
    app = _app()
    ok = _request(app, "GET", "/api/access/connection")
    assert ok.status_code == 200
    body = ok.json()
    assert body["mcpUrl"] == f"http://127.0.0.1:{PORT}/mcp"
    assert ac.get_token() not in json.dumps(body)
    assert _request(app, "GET", "/api/access/token").json()["token"] == ac.get_token()
    assert _request(app, "GET", "/api/access/token", headers={"Origin": "https://evil.example"}).status_code == 403
    bad = _request(app, "PUT", "/api/access/mcp-hosts", json={"hosts": ["not a host!"]})
    assert bad.status_code == 400
    good = _request(app, "PUT", "/api/access/mcp-hosts", json={"hosts": ["Box.Example.ts.net", "box.example.ts.net"]})
    assert good.json()["mcpAllowedHosts"] == ["box.example.ts.net"]
    rotated = _request(app, "POST", "/api/access/token/rotate").json()["token"]
    assert ac.verify_token(rotated)
