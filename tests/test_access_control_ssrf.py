"""Link-favicon fetches must not reach loopback/private/link-local hosts, including via redirects."""

from __future__ import annotations

import socket

import pytest

from wechat_decrypt_tool.routers import chat_media


class _FakeResponse:
    def __init__(self, status: int, location: str = ""):
        self.status_code = status
        self.headers = {"location": location} if location else {}
        self.is_redirect = bool(location) and status in {301, 302, 303, 307, 308}
        self.closed = False

    def close(self):
        self.closed = True


def _fake_dns(monkeypatch, table: dict[str, str]):
    def getaddrinfo(host, *args, **kwargs):
        if host not in table:
            raise socket.gaierror("unknown host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], 0))]

    monkeypatch.setattr(chat_media.socket, "getaddrinfo", getaddrinfo)


def test_redirect_to_loopback_is_refused(monkeypatch):
    _fake_dns(monkeypatch, {"public.example": "93.184.216.34", "localhost.example": "127.0.0.1"})
    seen = []

    def fake_request(method, url, **kwargs):
        seen.append(url)
        assert kwargs.get("allow_redirects") is False
        return _FakeResponse(302, "http://localhost.example/admin")

    monkeypatch.setattr(chat_media.requests, "get", lambda url, **kw: fake_request("GET", url, **kw))
    with pytest.raises(ValueError):
        chat_media._guarded_request("GET", "http://public.example/favicon.ico", timeout=1)
    assert seen == ["http://public.example/favicon.ico"]


@pytest.mark.parametrize("address", ["10.0.0.8", "192.168.1.1", "169.254.169.254", "127.0.0.1", "::1", "fd00::1"])
def test_private_destinations_are_refused(monkeypatch, address):
    _fake_dns(monkeypatch, {"rebind.example": address})
    assert chat_media._is_public_http_destination("http://rebind.example/x") is False


def test_public_redirect_chain_is_followed(monkeypatch):
    _fake_dns(monkeypatch, {"a.example": "93.184.216.34", "b.example": "93.184.216.35"})
    responses = iter([_FakeResponse(301, "https://b.example/icon.png"), _FakeResponse(200)])
    monkeypatch.setattr(chat_media.requests, "get", lambda url, **kw: next(responses))
    response = chat_media._guarded_request("GET", "http://a.example/", timeout=1)
    assert response.status_code == 200
