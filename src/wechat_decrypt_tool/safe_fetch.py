"""Outbound fetches of URLs taken from message content or query parameters (fork).

Every hop of every request:
- only `http`/`https`, no userinfo, a valid port, not `localhost`;
- the host is resolved here; resolution failure or any non-public address
  (loopback, private, link-local, CGNAT, reserved, multicast) refuses the hop;
- the connection goes to the address that was validated (pinned), with the
  original `Host` header and, for HTTPS, SNI and certificate verification
  against the original host name, so a second DNS answer cannot redirect it;
- redirects are followed by hand and each target is checked the same way;
  an https request is never redirected down to http.

Bodies are size-capped, in memory or, with `sink`, streamed to a file.
With `cancelled`, a request stops (`FetchCancelled`) before each hop and
after each received chunk once the callback returns true.
`raster_image()` accepts only bytes that decode as a raster image and reports
the type it decoded, never the remote's claim.
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import socket
from dataclasses import dataclass, field
from typing import BinaryIO, Callable, Mapping, Optional
from urllib.parse import urljoin, urlsplit

import httpx

from .logging_config import get_logger

logger = get_logger(__name__)

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
MAX_IMAGE_PIXELS = 40_000_000

# PIL format -> MIME served for it.
RASTER_MIME = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "GIF": "image/gif",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
    "ICO": "image/x-icon",
}
RASTER_MIME_TYPES = frozenset(RASTER_MIME.values()) | {"image/vnd.microsoft.icon"}

# Headers for responses that carry proxied remote bytes.
PROXY_RESPONSE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


class UnsafeDestination(ValueError):
    """The URL (or a redirect target) is not a public http(s) destination."""


class FetchTooLarge(ValueError):
    pass


class FetchCancelled(Exception):
    """The caller's `cancelled` callback asked the request to stop."""


class NotAnImage(ValueError):
    pass


@dataclass
class FetchResult:
    url: str
    status_code: int
    headers: httpx.Headers
    content: bytes = field(repr=False)

    def header(self, name: str) -> str:
        return str(self.headers.get(name) or "").strip()


def is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(str(value).split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return bool(address.is_global) and not address.is_multicast


def resolve_public(host: str, port: int) -> list[str]:
    """All addresses of `host`; refuses if resolution fails or any address is not public."""

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeDestination(f"cannot resolve {host!r}") from exc
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise UnsafeDestination(f"no address for {host!r}")
    for address in addresses:
        if not is_public_ip(address):
            raise UnsafeDestination(f"{host!r} resolves to a non-public address")
    return addresses


def split_public_url(url: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, path+query) of an acceptable URL, or UnsafeDestination."""

    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError as exc:
        raise UnsafeDestination("malformed URL") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeDestination("only http and https URLs are fetched")
    if parts.username is not None or parts.password is not None:
        raise UnsafeDestination("URLs with credentials are not fetched")
    host = (parts.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".localhost") or host.endswith("."):
        raise UnsafeDestination("missing or local host name")
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in host):
        # getaddrinfo stops at a NUL, so "1.2.3.4\x00.allowed.example" would resolve as 1.2.3.4.
        raise UnsafeDestination("malformed host name")
    port = port or (443 if scheme == "https" else 80)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return scheme, host, port, target


def fetch_public(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 15.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    host_allowed: Optional[Callable[[str], bool]] = None,
    sink: Optional[BinaryIO] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> FetchResult:
    """Fetch `url` under the rules in the module docstring. Blocking; see `fetch_public_async`.

    With `sink`, the final response body is written to it chunk by chunk (still
    capped at `max_bytes`) and `FetchResult.content` is empty.
    With `cancelled`, the request raises `FetchCancelled` before connecting each
    hop and after each chunk once the callback returns true; a read that is
    already waiting ends at the next chunk or the `timeout`.
    """

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise FetchCancelled("fetch cancelled")

    current = str(url or "").strip()
    method = method.upper()
    for _ in range(max_redirects + 1):
        check_cancelled()
        scheme, host, port, target = split_public_url(current)
        if host_allowed is not None and not host_allowed(host):
            raise UnsafeDestination(f"host {host!r} is not allowed here")
        address = resolve_public(host, port)[0]
        netloc = f"[{address}]" if ":" in address else address
        default_port = 443 if scheme == "https" else 80
        host_header = host if port == default_port else f"{host}:{port}"
        request_headers = {k: v for k, v in (headers or {}).items() if k.lower() != "host"}
        request_headers["Host"] = host_header
        extensions = {"sni_hostname": host} if scheme == "https" else {}
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            request = client.build_request(
                method, f"{scheme}://{netloc}:{port}{target}", headers=request_headers, extensions=extensions
            )
            response = client.send(request, stream=True)
            try:
                location = response.headers.get("location")
                if response.status_code in REDIRECT_STATUSES and location:
                    if response.status_code == 303:
                        method = "GET"
                    current = urljoin(current, location.strip())
                    if scheme == "https" and urlsplit(current).scheme.lower() == "http":
                        raise UnsafeDestination("redirect from https to http is not followed")
                    continue
                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchTooLarge("response too large")
                chunks: list[bytes] = []
                total = 0
                if method != "HEAD":
                    for chunk in response.iter_bytes():
                        check_cancelled()
                        total += len(chunk)
                        if total > max_bytes:
                            raise FetchTooLarge("response too large")
                        if sink is not None:
                            sink.write(chunk)
                        else:
                            chunks.append(chunk)
                return FetchResult(current, response.status_code, response.headers, b"".join(chunks))
            finally:
                response.close()
    raise UnsafeDestination("too many redirects")


async def fetch_public_async(url: str, **kwargs) -> FetchResult:
    return await asyncio.to_thread(fetch_public, url, **kwargs)


def raster_image(data: bytes) -> tuple[bytes, str]:
    """Return (bytes, mime) if `data` fully decodes as a raster image; NotAnImage otherwise.

    The bytes are returned unchanged (so animation survives) with the MIME of
    the decoded format. ICO and BMP are re-encoded as PNG.
    """

    from PIL import Image

    if not data:
        raise NotAnImage("empty")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = str(probe.format or "").upper()
            width, height = probe.size
            if fmt not in RASTER_MIME:
                raise NotAnImage(f"unsupported format {fmt or 'unknown'}")
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise NotAnImage("image dimensions out of range")
            probe.load()
            if fmt in {"ICO", "BMP"}:
                out = io.BytesIO()
                probe.convert("RGBA").save(out, format="PNG")
                return out.getvalue(), "image/png"
    except NotAnImage:
        raise
    except Exception as exc:
        raise NotAnImage("not a decodable image") from exc
    return bytes(data), RASTER_MIME[fmt]


class FetchHTTPError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class CompatResponse:
    """The slice of `requests.Response` the upstream download loops use, over a FetchResult."""

    def __init__(self, result: FetchResult):
        self._result = result
        self.status_code = result.status_code
        self.headers = result.headers
        self.url = result.url
        self.content = result.content
        self.is_redirect = False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise FetchHTTPError(self.status_code)

    def iter_content(self, chunk_size: int = 64 * 1024):
        data = self._result.content
        for start in range(0, len(data), max(1, int(chunk_size))):
            yield data[start : start + chunk_size]

    def close(self) -> None:
        return None

    def __enter__(self) -> "CompatResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def get_compat(url: str, *, headers: Optional[Mapping[str, str]] = None, timeout: float = 20.0,
               max_bytes: int = DEFAULT_MAX_BYTES, method: str = "GET",
               host_allowed: Optional[Callable[[str], bool]] = None, **_ignored: object) -> CompatResponse:
    """Drop-in for `requests.get(url, headers=..., timeout=..., stream=True)` with the safe-fetch rules."""

    return CompatResponse(
        fetch_public(url, method=method, headers=headers, timeout=timeout, max_bytes=max_bytes, host_allowed=host_allowed)
    )
