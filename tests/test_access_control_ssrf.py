"""URL-fetching routes: public destinations only, pinned per hop, raster images only."""

from __future__ import annotations

import io
import socket

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wechat_decrypt_tool import safe_fetch

PUBLIC = "93.184.216.34"


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(document.domain)</script></svg>'
HTML = b"<html><body><script>alert(1)</script></body></html>"


def _dns(monkeypatch, table: dict[str, str]):
    def getaddrinfo(host, port, *args, **kwargs):
        if host not in table:
            raise socket.gaierror("unknown host")
        return [(socket.AF_INET6 if ":" in table[host] else socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port))]

    monkeypatch.setattr(safe_fetch.socket, "getaddrinfo", getaddrinfo)


def _mock_http(monkeypatch, handler):
    real_client = httpx.Client
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    def factory(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(recording), **kwargs)

    monkeypatch.setattr(safe_fetch.httpx, "Client", factory)
    return seen


# --------------------------------------------------------------------------- helper


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "ftp://example.com/x", "http://user:pw@example.com/", "http://localhost/x",
     "http://a.localhost/x", "gopher://example.com", "http://example.com./x", "http://[::1]/x", "http://127.0.0.1/x"],
)
def test_unacceptable_urls(monkeypatch, url):
    _dns(monkeypatch, {"example.com": PUBLIC, "::1": "::1", "127.0.0.1": "127.0.0.1"})
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public(url)


@pytest.mark.parametrize("address", ["10.0.0.8", "192.168.1.1", "169.254.169.254", "127.0.0.1", "100.64.0.1", "::1", "fd00::1", "::ffff:127.0.0.1"])
def test_private_resolution_is_refused(monkeypatch, address):
    _dns(monkeypatch, {"rebind.example": address})
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.resolve_public("rebind.example", 80)


def test_resolution_failure_fails_closed(monkeypatch):
    _dns(monkeypatch, {})
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public("http://nowhere.example/")


def test_connection_is_pinned_to_the_validated_address(monkeypatch):
    _dns(monkeypatch, {"example.com": PUBLIC})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"ok"))
    result = safe_fetch.fetch_public("https://example.com/icon.png?x=1")
    assert result.content == b"ok"
    request = seen[0]
    assert request.url.host == PUBLIC  # connects to the checked IP
    assert request.headers["host"] == "example.com"  # but speaks to the right virtual host
    assert request.extensions.get("sni_hostname") == "example.com"  # and verifies TLS for the name
    assert request.url.path == "/icon.png" and request.url.query == b"x=1"


def test_every_redirect_hop_is_rechecked(monkeypatch):
    _dns(monkeypatch, {"public.example": PUBLIC, "internal.example": "10.1.2.3"})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(302, headers={"location": "http://internal.example/admin"}))
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public("http://public.example/")
    assert len(seen) == 1  # the internal hop was never connected to


def test_https_is_never_redirected_down_to_http(monkeypatch):
    _dns(monkeypatch, {"public.example": PUBLIC})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(302, headers={"location": "http://public.example/next"}))
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public("https://public.example/")
    assert len(seen) == 1  # the plain-http hop was never connected to


def test_host_name_with_a_control_character_is_refused(monkeypatch):
    # getaddrinfo would stop at the NUL and resolve the attacker's address, while the
    # whole string still ends with an allowed suffix.
    _dns(monkeypatch, {"1.2.3.4": "1.2.3.4"})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"ok"))
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public("http://1.2.3.4\x00.qpic.cn/x", host_allowed=lambda h: h.endswith(".qpic.cn"))
    assert seen == []


def test_host_allowlist_applies_to_every_hop(monkeypatch):
    _dns(monkeypatch, {"mmbiz.qpic.cn": PUBLIC, "other.example": PUBLIC})
    _mock_http(monkeypatch, lambda request: httpx.Response(302, headers={"location": "https://other.example/x.png"}))
    with pytest.raises(safe_fetch.UnsafeDestination):
        safe_fetch.fetch_public("https://mmbiz.qpic.cn/a.png", host_allowed=lambda h: h.endswith(".qpic.cn"))


def test_body_size_is_capped(monkeypatch):
    _dns(monkeypatch, {"example.com": PUBLIC})
    _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 2048))
    with pytest.raises(safe_fetch.FetchTooLarge):
        safe_fetch.fetch_public("http://example.com/", max_bytes=1024)


def test_sink_streams_the_body_under_the_same_cap(monkeypatch):
    _dns(monkeypatch, {"example.com": PUBLIC})
    _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 2048))
    sink = io.BytesIO()
    result = safe_fetch.fetch_public("http://example.com/", max_bytes=4096, sink=sink)
    assert result.content == b"" and sink.getvalue() == b"x" * 2048
    with pytest.raises(safe_fetch.FetchTooLarge):
        safe_fetch.fetch_public("http://example.com/", max_bytes=1024, sink=io.BytesIO())


def test_cancelled_fetch_never_connects(monkeypatch):
    _dns(monkeypatch, {"example.com": PUBLIC})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"ok"))
    with pytest.raises(safe_fetch.FetchCancelled):
        safe_fetch.fetch_public("http://example.com/", cancelled=lambda: True)
    assert seen == []


def test_cancel_stops_the_body_within_one_chunk(monkeypatch):
    _dns(monkeypatch, {"example.com": PUBLIC})
    pulled: list[int] = []
    stop = {"now": False}

    def body():
        for i in range(100):
            pulled.append(i)
            if i == 3:
                stop["now"] = True
            yield b"x" * 1024

    _mock_http(monkeypatch, lambda request: httpx.Response(200, content=body()))
    sink = io.BytesIO()
    with pytest.raises(safe_fetch.FetchCancelled):
        safe_fetch.fetch_public("http://example.com/", sink=sink, cancelled=lambda: stop["now"])
    assert len(pulled) == 4  # the chunk that saw the flag is not written, nothing after it is read
    assert sink.getvalue() == b"x" * 3 * 1024


def test_raster_image_accepts_only_decodable_rasters():
    data, mime = safe_fetch.raster_image(_png())
    assert mime == "image/png"
    for bad in (SVG, HTML, b"", b"GIF89a-not-really"):
        with pytest.raises(safe_fetch.NotAnImage):
            safe_fetch.raster_image(bad)


# --------------------------------------------------------------------------- routes


def _fake_fetch(monkeypatch, responses: dict[str, tuple[int, bytes, str]]):
    calls: list[str] = []

    def fake(url, **kwargs):
        calls.append(url)
        status, body, ctype = responses[url]
        return safe_fetch.FetchResult(url, status, httpx.Headers({"content-type": ctype}), body)

    monkeypatch.setattr(safe_fetch, "fetch_public", fake)
    return calls


def test_article_thumb_returns_only_raster_images(monkeypatch):
    from wechat_decrypt_tool.routers.sns import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    page = b'<html><img data-src="https://mmbiz.qpic.cn/mmbiz_jpg/abc/0?wx_fmt=jpeg"></html>'
    image_url = "https://mmbiz.qpic.cn/mmbiz_jpg/abc/0?wx_fmt=jpeg"

    _fake_fetch(monkeypatch, {"https://mp.weixin.qq.com/s/x": (200, page, "text/html"), image_url: (200, SVG, "image/svg+xml")})
    svg = client.get("/api/sns/article_thumb", params={"url": "https://mp.weixin.qq.com/s/x"})
    assert svg.status_code == 404 and b"<svg" not in svg.content

    _fake_fetch(monkeypatch, {"https://mp.weixin.qq.com/s/x": (200, page, "text/html"), image_url: (200, HTML, "image/jpeg")})
    assert client.get("/api/sns/article_thumb", params={"url": "https://mp.weixin.qq.com/s/x"}).status_code == 404

    _fake_fetch(monkeypatch, {"https://mp.weixin.qq.com/s/x": (200, page, "text/html"), image_url: (200, _png(), "text/html")})
    ok = client.get("/api/sns/article_thumb", params={"url": "https://mp.weixin.qq.com/s/x"})
    assert ok.status_code == 200
    assert ok.headers["content-type"] == "image/png"  # decoded type, not the remote's claim
    assert ok.headers["x-content-type-options"] == "nosniff"


def test_article_thumb_refuses_internal_destinations(monkeypatch):
    from wechat_decrypt_tool.routers.sns import router

    _dns(monkeypatch, {"intranet.example": "192.168.1.10"})
    seen = _mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"secret"))
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/sns/article_thumb", params={"url": "http://intranet.example/admin"})
    assert response.status_code == 404 and seen == []


def test_biz_proxy_image(monkeypatch):
    from wechat_decrypt_tool.routers.biz import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/api/biz/proxy_image", params={"url": "file:///etc/passwd"}).status_code == 400
    _dns(monkeypatch, {"nas.local.example": "192.168.1.2"})
    assert client.get("/api/biz/proxy_image", params={"url": "http://nas.local.example/"}).status_code == 400

    _fake_fetch(monkeypatch, {"https://mmbiz.qpic.cn/a": (200, SVG, "image/svg+xml")})
    assert client.get("/api/biz/proxy_image", params={"url": "https://mmbiz.qpic.cn/a"}).status_code == 502
    _fake_fetch(monkeypatch, {"https://mmbiz.qpic.cn/b": (200, _png(), "image/svg+xml")})
    ok = client.get("/api/biz/proxy_image", params={"url": "https://mmbiz.qpic.cn/b"})
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/png"
    assert ok.headers["x-content-type-options"] == "nosniff"


def test_favicon_never_serves_svg(monkeypatch, tmp_path):
    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WECHAT_TOOL_AVATAR_CACHE_ENABLED", "0")
    from wechat_decrypt_tool.routers import chat_media

    _fake_fetch(
        monkeypatch,
        {
            "https://site.example/": (200, b"", "text/html"),
            "https://site.example/favicon.ico": (200, SVG, "image/svg+xml"),
        },
    )
    app = FastAPI()
    app.include_router(chat_media.router)
    response = TestClient(app).get("/api/chat/media/favicon", params={"url": "https://site.example/"})
    assert response.status_code != 200 or b"<svg" not in response.content
    assert "svg" not in response.headers.get("content-type", "")
