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

    @app.api_route("/mcp", methods=["GET", "POST", "OPTIONS"])
    async def mcp():
        return JSONResponse({"ok": True})

    @app.get("/api/import_decrypted")
    async def import_start():
        return {"started": True}

    @app.get("/")
    async def ui():
        return Response("<html></html>", media_type="text/html")

    from wechat_decrypt_tool.routers.access import router as access_router

    app.include_router(access_router)
    ac.install_access_control(app)
    return app


def _request(app: FastAPI, method: str, path: str, *, client: str = "127.0.0.1", headers: Any = None, **kw: Any) -> httpx.Response:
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
        # cross-site is always rejected, even when the Referer or Origin is allowlisted
        ({"Sec-Fetch-Site": "cross-site", "Referer": "http://localhost:3034/chat"}, 403),
        ({"Sec-Fetch-Site": "cross-site", "Origin": "http://localhost:3034"}, 403),
        ({"Sec-Fetch-Site": "cross-site", "Referer": "https://evil.example/"}, 403),
        # same-site only with an allowlisted Origin (not Referer)
        ({"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3034"}, 200),
        ({"Sec-Fetch-Site": "same-site", "Referer": "http://localhost:3034/chat"}, 403),
        # Referer without Fetch Metadata must point at this app or an allowlisted origin
        ({"Referer": "https://evil.example/page"}, 403),
        ({"Referer": f"{BASE}/chat"}, 200),
        ({"Referer": "http://localhost:3034/chat"}, 200),
        # strict Origin parsing
        ({"Origin": "http://user@localhost:3034"}, 403),
        ({"Origin": "http://localhost:3034?x=1"}, 403),
        ({"Origin": "http://localhost:3034#f"}, 403),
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


# --------------------------------------------------------------------------- review fixes


def _scope(headers: list[tuple[bytes, bytes]], *, path: str = "/api/chat/sessions", client: str = "127.0.0.1",
           method: str = "GET", root_path: str = "") -> dict:
    return {
        "type": "http", "method": method, "path": root_path + path, "root_path": root_path,
        "headers": headers, "client": (client, 50000), "server": ("127.0.0.1", PORT), "scheme": "http",
    }


@pytest.mark.parametrize(
    "host",
    ["::1", f"[::1]x:{PORT}", "127.0.0.1:", "127.0.0.1:abc", "127.0.0.1:99999", "localhost.", f"localhost.:{PORT}", "", "a b"],
)
def test_malformed_host_is_rejected(env, host):
    response = ac.check_request(_scope([(b"host", host.encode())]))
    assert response is not None and response.status_code in {400, 403}
    mcp = ac.check_request(_scope([(b"host", host.encode()), (b"authorization", f"Bearer {ac.get_token()}".encode())], path="/mcp", method="POST"))
    assert mcp is not None and mcp.status_code in {400, 403}


def test_missing_or_repeated_host_and_repeated_origin(env):
    assert ac.check_request(_scope([])).status_code == 400
    two_hosts = [(b"host", f"127.0.0.1:{PORT}".encode()), (b"host", b"evil.example")]
    assert ac.check_request(_scope(two_hosts)).status_code == 400
    two_origins = [(b"host", f"127.0.0.1:{PORT}".encode()), (b"origin", BASE.encode()), (b"origin", b"https://evil.example")]
    assert ac.check_request(_scope(two_origins)).status_code == 403
    # Through a real transport as well.
    app = _app()
    assert _request(app, "GET", "/api/chat/sessions", headers=[("Origin", BASE), ("Origin", BASE)]).status_code == 403
    assert ac.check_request(_scope([(b"host", f"127.0.0.1:{PORT}".encode())])) is None


@pytest.mark.parametrize(
    "header",
    ["Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "CF-Connecting-IP", "Tailscale-User-Login", "Via"],
)
def test_forwarded_requests_only_reach_mcp(env, header):
    app = _app()
    value = "for=127.0.0.1" if header == "Forwarded" else "127.0.0.1"
    assert _request(app, "GET", "/api/chat/sessions", headers={header: value}).status_code == 403
    assert _request(app, "GET", "/", headers={header: value}).status_code == 403
    assert _request(app, "POST", "/mcp", headers={header: value, **_bearer()}).status_code == 200
    assert _request(app, "POST", "/mcp", headers={header: value}).status_code == 401


def test_nuxt_dev_proxy_exception_is_narrow(env, monkeypatch):
    app = _app()
    dev = {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Port": "3034", "X-Forwarded-Proto": "http", "Referer": "http://localhost:3034/chat"}
    assert _request(app, "GET", "/api/chat/sessions", headers=dev).status_code == 200
    assert _request(app, "GET", "/api/chat/sessions", headers={**dev, "X-Forwarded-For": "100.64.0.9"}).status_code == 403
    assert _request(app, "GET", "/api/chat/sessions", headers={**dev, "X-Forwarded-For": "1.2.3.4, 127.0.0.1"}).status_code == 403
    assert _request(app, "GET", "/api/chat/sessions", headers={**dev, "X-Forwarded-Host": "tunnel.example"}).status_code == 403
    assert _request(app, "GET", "/api/chat/sessions", headers={**dev, "Referer": f"{BASE}/"}).status_code == 403
    monkeypatch.delenv(ac.ENV_UI_ORIGINS_KEY)
    assert _request(app, "GET", "/api/chat/sessions", headers=dev).status_code == 403


def test_mcp_path_is_exact(env):
    app = _app()
    # /mcp/x is an ordinary path: UI rules, no token needed locally, nothing for remote peers.
    assert _request(app, "GET", "/mcp/x").status_code == 404
    assert _request(app, "GET", "/mcp/x", client="192.168.1.20", headers={**_bearer(), "Host": "127.0.0.1:10494"}).status_code == 403
    assert _request(app, "GET", "/mcp/x", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert ac.is_mcp_request(_scope([], path="/mcp", root_path="/prefix"))
    assert not ac.is_mcp_request(_scope([], path="/mcp/", root_path=""))
    assert not ac.is_mcp_request(_scope([], path="/mcpx"))


def test_mcp_cors_preflight(env):
    app = _app()
    ok = _request(app, "OPTIONS", "/mcp", headers={"Origin": "http://localhost:3034", "Access-Control-Request-Method": "POST",
                                                    "Access-Control-Request-Headers": "authorization,content-type"})
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3034"
    bad = _request(app, "OPTIONS", "/mcp", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert bad.status_code == 403
    not_preflight = _request(app, "OPTIONS", "/mcp", headers={"Origin": "http://localhost:3034"})
    assert not_preflight.status_code == 401


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({}, 200),  # header-less local caller (scripts, Electron main process)
        ({"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}, 200),  # the app's EventSource/fetch
        ({"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"}, 403),
        ({"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-User": "?1"}, 403),  # link opened from another app
        ({"Sec-Fetch-Mode": "no-cors"}, 403),
    ],
)
def test_side_effect_get_routes(env, headers, expected):
    app = _app()
    assert _request(app, "GET", "/api/import_decrypted", headers=headers).status_code == expected
    # Ordinary read routes keep the general rule (a typed URL is fine there).
    assert _request(app, "GET", "/api/chat/sessions", headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"}).status_code == 200


def test_side_effect_get_from_inprocess_is_allowed(env):
    async def internal():
        return await InternalApi(_app()).get("/api/import_decrypted")

    assert asyncio.run(internal()) == {"started": True}


def test_api_responses_are_nosniff(env):
    response = _request(_app(), "GET", "/api/chat/sessions")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_access_routes_are_not_cacheable(env):
    app = _app()
    for method, path in (("GET", "/api/access/token"), ("POST", "/api/access/token/rotate"), ("GET", "/api/access/connection")):
        response = _request(app, method, path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store", path


def test_mcp_host_entries_share_the_trailing_dot_policy(env):
    with pytest.raises(ValueError):
        ac.set_mcp_allowed_hosts(["box.example.ts.net."])
    ac.set_mcp_allowed_hosts(["box.example.ts.net"])
    app = _app()
    assert _request(app, "POST", "/mcp", headers={**_bearer(), "Host": "box.example.ts.net."}).status_code == 400
    assert _request(app, "POST", "/mcp", headers={**_bearer(), "Host": "localhost."}).status_code == 400
