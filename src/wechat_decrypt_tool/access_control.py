"""Access control for the HTTP API and the MCP endpoint.

Rules (docs/fork/README.md, 访问控制; docs/fork/agent-access.md):

- In-process requests from `InternalApi` carry an ASGI scope marker that a
  network client cannot set; they are always allowed.
- Headers are read from the raw ASGI list. A missing or repeated `Host`, a
  repeated `Origin`, or a malformed Host/Origin is rejected. Host names with a
  trailing dot are malformed (one policy for loopback names and MCP hosts).
- `/mcp` (exact path) is the only route reachable from another machine, and the
  API token is required on every request to it, from anywhere. Its `Host` must
  be a loopback name or one of the "extra allowed hosts" (tunnel host names).
  A present `Origin` must be the request's own origin or allowlisted. A CORS
  preflight from an allowlisted Origin is answered without the token.
- The token authorises `/mcp` only. Every other route is served to loopback
  peers in a trusted UI context, judged per request, and to nobody else:
  * no forwarding headers (`Forwarded`, `X-Forwarded-*`, `X-Real-IP`,
    `CF-Connecting-IP`, `Tailscale-User-*`, ...): a proxied request is not a
    local UI request. One narrow exception, for the Nuxt dev proxy: when
    `WECHAT_TOOL_UI_ORIGINS` is set, a request whose only forwarding headers are
    `X-Forwarded-For` (a single loopback address), `-Port` and `-Proto`, and
    whose Origin or Referer is an allowlisted origin, is treated as local;
  * `Host` is a loopback name with the port this connection was accepted on;
  * a present `Origin` equals the served origin or is in `WECHAT_TOOL_UI_ORIGINS`
    (the literal `null` never is); a present `Referer` must point at one of them;
  * `Sec-Fetch-Site: cross-site` is always rejected; `same-site` only with an
    allowlisted `Origin`. This covers `<img>`, navigations and EventSource,
    which CORS does not stop;
  * GET routes that start work (`SIDE_EFFECT_GET_PATHS`) additionally need, when
    any `Sec-Fetch-*` header is present, `Sec-Fetch-Site: same-origin` and a
    non-navigation `Sec-Fetch-Mode`.
  Requests without Origin, Referer and Sec-Fetch headers (curl, the Electron
  main process, local scripts) are trusted: same-user local processes can read.
- `/api/` responses get `Cross-Origin-Resource-Policy: same-origin`,
  `X-Content-Type-Options: nosniff`, and `Cache-Control: public` becomes `private`.
- The token lives in `<output dir>/agent_access.json`, created 0600;
  `WECHAT_TOOL_MCP_TOKEN` overrides it. It is never logged or accepted in a
  query string.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .agent_api.internal_api import is_internal_scope
from .app_paths import get_output_dir
from .logging_config import get_logger

logger = get_logger(__name__)

ACCESS_FILENAME = "agent_access.json"
ENV_TOKEN_KEY = "WECHAT_TOOL_MCP_TOKEN"
ENV_UI_ORIGINS_KEY = "WECHAT_TOOL_UI_ORIGINS"
ENV_MCP_HOSTS_KEY = "WECHAT_TOOL_MCP_ALLOWED_HOSTS"
TOKEN_HEADER = "x-mcp-token"
TOKEN_PREFIX = "wda_"
MCP_PATH = "/mcp"
MAX_ALLOWED_HOSTS = 16

_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
_HOST_ENTRY_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*(:\d{1,5})?$")


# --------------------------------------------------------------------------- settings file


class _AccessStore:
    """Token and access settings in `agent_access.json` (0600 from creation)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: Optional[dict[str, Any]] = None
        self._cache_path: Optional[Path] = None

    @staticmethod
    def path() -> Path:
        return get_output_dir() / ACCESS_FILENAME

    def _load_locked(self) -> dict[str, Any]:
        path = self.path()
        if self._cache is not None and self._cache_path == path:
            return self._cache
        data = _read_json(path)
        if len(str(data.get("token") or "")) < 24:
            data["token"] = _new_token()
            data.setdefault("createdAt", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            _write_private_json(path, data)
            logger.info("[access] generated a new API token file=%s", path)
        self._cache, self._cache_path = data, path
        return data

    def _save_locked(self, data: dict[str, Any]) -> None:
        path = self.path()
        _write_private_json(path, data)
        self._cache, self._cache_path = data, path

    def file_token(self) -> str:
        with self._lock:
            return str(self._load_locked()["token"])

    def rotate(self) -> str:
        with self._lock:
            data = dict(self._load_locked())
            data["token"] = _new_token()
            data["rotatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            self._save_locked(data)
            logger.info("[access] rotated the API token")
            return str(data["token"])

    def mcp_hosts(self) -> list[str]:
        with self._lock:
            return list(self._load_locked().get("mcpAllowedHosts") or [])

    def set_mcp_hosts(self, hosts: list[str]) -> list[str]:
        with self._lock:
            data = dict(self._load_locked())
            data["mcpAllowedHosts"] = list(hosts)
            self._save_locked(data)
            return list(hosts)

    def reset_cache(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_path = None


def _new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        logger.warning("[access] cannot read %s", path)
        return {}
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o600)  # repair a file loosened by hand
    except OSError:
        pass
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("[access] %s is not valid JSON; regenerating", path)
        return {}
    return data if isinstance(data, dict) else {}


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write `data`; the file is created with mode 0600, never widened."""

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, **{k: v for k, v in data.items() if k != "version"}}, indent=2)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


STORE = _AccessStore()


def env_token() -> str:
    return str(os.environ.get(ENV_TOKEN_KEY, "") or "").strip()


def token_source() -> str:
    return "env" if env_token() else "file"


def get_token() -> str:
    return env_token() or STORE.file_token()


def rotate_token() -> str:
    if env_token():
        raise RuntimeError(f"The token is set by the {ENV_TOKEN_KEY} environment variable; change it there.")
    return STORE.rotate()


def verify_token(candidate: Optional[str]) -> bool:
    value = str(candidate or "").strip()
    if not value:
        return False
    return hmac.compare_digest(value.encode("utf-8"), get_token().encode("utf-8"))


def _split_env_list(name: str) -> list[str]:
    return [item.strip() for item in str(os.environ.get(name, "") or "").split(",") if item.strip()]


def normalize_host_entry(value: str) -> str:
    entry = str(value or "").strip().lower()
    if not entry or not _HOST_ENTRY_RE.match(entry):
        raise ValueError(f"Invalid host name: {value!r}. Use a host name or host:port, without scheme or path.")
    if ":" in entry and not (1 <= int(entry.rsplit(":", 1)[1]) <= 65535):
        raise ValueError(f"Invalid port in {value!r}.")
    return entry


def set_mcp_allowed_hosts(values: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    for value in values:
        entry = normalize_host_entry(value)
        if entry not in cleaned:
            cleaned.append(entry)
    if len(cleaned) > MAX_ALLOWED_HOSTS:
        raise ValueError(f"At most {MAX_ALLOWED_HOSTS} host names.")
    return STORE.set_mcp_hosts(cleaned)


def mcp_allowed_hosts_setting() -> list[str]:
    return STORE.mcp_hosts()


def mcp_allowed_hosts_env() -> list[str]:
    out = []
    for item in _split_env_list(ENV_MCP_HOSTS_KEY):
        try:
            out.append(normalize_host_entry(item))
        except ValueError:
            logger.warning("[access] ignoring invalid entry in %s", ENV_MCP_HOSTS_KEY)
    return out


def ui_origin_allowlist() -> list[str]:
    out = []
    for item in _split_env_list(ENV_UI_ORIGINS_KEY):
        origin = _origin_key(item)
        if origin:
            out.append(origin)
    return out


# --------------------------------------------------------------------------- request checks

# Host header: a bracketed IPv6 literal or a DNS-style name (no trailing dot), optional numeric port.
_HOST_RE = re.compile(
    r"^(?:\[(?P<v6>[0-9a-f:.]+)\]|(?P<name>[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?))(?::(?P<port>[0-9]{1,5}))?$"
)

FORWARDING_HEADERS = frozenset(
    {
        "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port",
        "x-forwarded-server", "x-forwarded-prefix", "x-original-forwarded-for", "x-real-ip", "x-client-ip",
        "x-cluster-client-ip", "true-client-ip", "cf-connecting-ip", "cf-connecting-ipv6", "fastly-client-ip",
        "tailscale-user-login", "tailscale-user-name", "tailscale-user-profile-pic", "tailscale-app-capabilities",
        "via",
    }
)
# What the Nuxt (nitro) dev proxy adds; see the module docstring.
_DEV_PROXY_HEADERS = frozenset({"x-forwarded-for", "x-forwarded-port", "x-forwarded-proto"})

# Upstream GET routes that start work (imports, decryption, key capture, downloads,
# native dialogs, index builds, sync write-back). Not rewritten; guarded here.
SIDE_EFFECT_GET_PATHS = frozenset(
    {
        "/api/import_decrypted",
        "/api/decrypt_stream",
        "/api/media/decrypt_all_stream",
        "/api/media/emoji/download_all_stream",
        "/api/get_keys",
        "/api/get_image_key",
        "/api/system/pick_directory",
        "/api/cdn/plan",
        "/api/chat/search-index/senders",
        "/api/chat/search",
        "/api/sns/timeline",
    }
)


@dataclass(frozen=True)
class HostValue:
    name: str
    port: Optional[int]
    raw: str


def parse_host(value: Optional[str]) -> Optional[HostValue]:
    """Strictly parse a Host header value; None when malformed."""

    raw = str(value or "").strip().lower()
    match = _HOST_RE.match(raw)
    if not match:
        return None
    name = match.group("v6") or match.group("name") or ""
    if match.group("v6"):
        try:
            ipaddress.IPv6Address(name)
        except ValueError:
            return None
    port: Optional[int] = None
    if match.group("port") is not None:
        port = int(match.group("port"))
        if not 1 <= port <= 65535:
            return None
    return HostValue(name=name, port=port, raw=raw)


def is_loopback_hostname(host_header: Optional[str]) -> bool:
    parsed = parse_host(host_header)
    return parsed is not None and parsed.name in _LOOPBACK_HOSTNAMES


def is_loopback_ip(value: Optional[str]) -> bool:
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)


def _origin_key(origin: Optional[str]) -> str:
    """Normalise an origin to `scheme://host[:port]` (default ports dropped); '' if not a strict origin."""

    raw = str(origin or "").strip()
    if not raw or raw == "null":
        return ""
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment or "#" in raw or "?" in raw:
        return ""
    if parts.path not in {"", "/"}:
        return ""
    if scheme in {"app", "file"}:
        return f"{scheme}://{(parts.hostname or '').lower()}"
    if scheme not in {"http", "https"}:
        return ""
    host = parse_host(parts.netloc.lower())
    if host is None:
        return ""
    name = f"[{host.name}]" if ":" in host.name else host.name
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{name}"
    return f"{scheme}://{name}:{port}"


def _referer_origin(referer: Optional[str]) -> str:
    try:
        parts = urlsplit(str(referer or "").strip())
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc or parts.username is not None or parts.password is not None:
        return ""
    return _origin_key(f"{parts.scheme}://{parts.netloc}")


def _served_origin(scope: Scope, host: Optional[HostValue]) -> str:
    if host is None:
        return ""
    scheme = str(scope.get("scheme") or "http").lower()
    return _origin_key(f"{scheme}://{host.raw}")


def _connection_port(scope: Scope) -> Optional[int]:
    server = scope.get("server")
    try:
        return int(server[1]) if server and server[1] else None
    except (TypeError, ValueError, IndexError):
        return None


def served_host_ok(scope: Scope, host: Optional[HostValue]) -> bool:
    """Host is a loopback name with the port this connection was accepted on."""

    if host is None or host.name not in _LOOPBACK_HOSTNAMES:
        return False
    actual = _connection_port(scope)
    if actual is None:
        return True
    scheme_default = 443 if str(scope.get("scheme") or "http") == "https" else 80
    return (host.port if host.port is not None else scheme_default) == actual


def mcp_host_ok(host: Optional[HostValue]) -> bool:
    if host is None:
        return False
    if host.name in _LOOPBACK_HOSTNAMES:
        return True
    for entry in mcp_allowed_hosts_setting() + mcp_allowed_hosts_env():
        if entry == host.raw or (":" not in entry and entry == host.name):
            return True
    return False


def ui_origin_ok(scope: Scope, origin: str, host: Optional[HostValue]) -> bool:
    key = _origin_key(origin)
    if not key:
        return False
    return key == _served_origin(scope, host) or key in ui_origin_allowlist()


class _RawHeaders:
    """Header access over the raw ASGI list, so repeated headers are visible."""

    def __init__(self, scope: Scope):
        self.values: dict[str, list[str]] = {}
        for key, value in scope.get("headers") or []:
            name = key.decode("latin-1").lower()
            self.values.setdefault(name, []).append(value.decode("latin-1"))

    def all(self, name: str) -> list[str]:
        return self.values.get(name, [])

    def one(self, name: str) -> Optional[str]:
        values = self.values.get(name)
        return values[0] if values else None

    def has(self, name: str) -> bool:
        return name in self.values


def request_token(headers: Any) -> str:
    get = headers.one if isinstance(headers, _RawHeaders) else headers.get
    auth = str(get("authorization") or "").strip()
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return str(get(TOKEN_HEADER) or "").strip()


def _client_host(scope: Scope) -> str:
    client = scope.get("client")
    try:
        return str(client[0]) if client else ""
    except (TypeError, IndexError):
        return ""


def route_path(scope: Scope) -> str:
    """The path the router matches: `path` without `root_path`, like Starlette does."""

    path = str(scope.get("path") or "")
    root = str(scope.get("root_path") or "")
    if root and path.startswith(root):
        path = path[len(root):] or "/"
    return path


def _dev_proxy_request(headers: _RawHeaders, forwarded: set[str], allowlist: list[str]) -> bool:
    if not allowlist or not forwarded <= _DEV_PROXY_HEADERS or "x-forwarded-for" not in forwarded:
        return False
    xff = headers.all("x-forwarded-for")
    if len(xff) != 1 or "," in xff[0] or not is_loopback_ip(xff[0].strip()):
        return False
    origin = headers.one("origin")
    vouch = _origin_key(origin) if origin is not None else _referer_origin(headers.one("referer"))
    return bool(vouch) and vouch in allowlist


def _structural_rejection(headers: _RawHeaders) -> Optional[tuple[int, str, str]]:
    hosts = headers.all("host")
    if len(hosts) != 1:
        return 400, "bad_host", "Exactly one Host header is required."
    if parse_host(hosts[0]) is None:
        return 400, "bad_host", "Malformed Host header."
    if len(headers.all("origin")) > 1:
        return 403, "origin_not_allowed", "Repeated Origin header."
    return None


def trusted_ui_rejection(scope: Scope, headers: Optional[_RawHeaders] = None) -> Optional[tuple[str, str]]:
    """Why a request is not a trusted local UI request, or None when it is."""

    headers = headers or _RawHeaders(scope)
    structural = _structural_rejection(headers)
    if structural is not None:
        return structural[1], structural[2]
    allowlist = ui_origin_allowlist()
    forwarded = {name for name in FORWARDING_HEADERS if headers.has(name)}
    if forwarded and not _dev_proxy_request(headers, forwarded, allowlist):
        return "forwarded", "Forwarded (proxied or tunnelled) requests may only reach /mcp."
    if not is_loopback_ip(_client_host(scope)):
        return "remote_client", "Only /mcp is reachable from other machines."
    host = parse_host(headers.one("host"))
    if not served_host_ok(scope, host):
        return "host_not_allowed", "Host not allowed. Use the address the app is served on (127.0.0.1 or localhost)."
    origin = headers.one("origin")
    if origin is not None and not ui_origin_ok(scope, origin, host):
        return "origin_not_allowed", "Origin not allowed."
    referer = headers.one("referer")
    if referer is not None and referer.strip():
        ref_origin = _referer_origin(referer)
        if not ref_origin or (ref_origin != _served_origin(scope, host) and ref_origin not in allowlist):
            return "referer_not_allowed", "Requests from other sites are not allowed."
    site = str(headers.one("sec-fetch-site") or "").strip().lower()
    if site == "cross-site":
        return "cross_site", "Cross-site requests are not allowed."
    if site == "same-site" and not (origin is not None and _origin_key(origin) in allowlist):
        return "cross_site", "Same-site requests need an allowlisted Origin."
    if scope.get("method") in {"GET", "HEAD"} and route_path(scope) in SIDE_EFFECT_GET_PATHS:
        if any(name.startswith("sec-fetch-") for name in headers.values):
            mode = str(headers.one("sec-fetch-mode") or "").strip().lower()
            if site != "same-origin" or mode == "navigate":
                return "side_effect_get", "This action can only be started from inside the app."
    return None


def is_trusted_local(scope: Scope) -> bool:
    return is_internal_scope(scope) or trusted_ui_rejection(scope) is None


def is_mcp_request(scope: Scope) -> bool:
    return route_path(scope) == MCP_PATH


def _deny(status: int, message: str, *, code: str) -> JSONResponse:
    response = JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)
    if status == 401:
        response.headers["WWW-Authenticate"] = 'Bearer realm="wechat-data-analysis"'
    return response


def check_request(scope: Scope) -> Optional[JSONResponse]:
    """None to let the request through, else the rejection response."""

    if is_internal_scope(scope):
        return None
    headers = _RawHeaders(scope)
    structural = _structural_rejection(headers)
    if structural is not None:
        status, code, message = structural
        return _deny(status, message, code=code)

    if is_mcp_request(scope):
        host = parse_host(headers.one("host"))
        if not mcp_host_ok(host):
            return _deny(403, "Host not allowed for /mcp. Add it under 设置 → 接口与 MCP.", code="host_not_allowed")
        origin = headers.one("origin")
        if origin is not None and not ui_origin_ok(scope, origin, host):
            return _deny(403, "Origin not allowed.", code="origin_not_allowed")
        if (
            scope.get("method") == "OPTIONS"
            and origin is not None
            and headers.has("access-control-request-method")
            and _origin_key(origin) in ui_origin_allowlist()
        ):
            return None  # CORS preflight; CORSMiddleware answers it
        token = request_token(headers)
        if not token:
            return _deny(401, "API token required. Send 'Authorization: Bearer <token>'.", code="token_required")
        if not verify_token(token):
            return _deny(401, "Invalid API token.", code="invalid_token")
        return None

    rejection = trusted_ui_rejection(scope, headers)
    if rejection is not None:
        code, message = rejection
        return _deny(403, message, code=code)
    return None


class AccessControlMiddleware:
    """Outermost ASGI middleware enforcing the rules in the module docstring."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        response = check_request(scope)
        if response is not None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await response(scope, receive, send)
            return

        if scope["type"] != "http" or not route_path(scope).startswith("/api/"):
            await self.app(scope, receive, send)
            return

        async def send_private(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
                headers["X-Content-Type-Options"] = "nosniff"
                cache = headers.get("cache-control")
                if cache and "public" in cache.lower():
                    headers["Cache-Control"] = re.sub(r"(?i)\bpublic\b", "private", cache)
            await send(message)

        await self.app(scope, receive, send_private)


# --------------------------------------------------------------------------- install


def _cors_middleware() -> Middleware:
    # Same-origin UI needs no CORS; only explicitly allowlisted dev origins get it.
    return Middleware(
        CORSMiddleware,
        allow_origins=ui_origin_allowlist(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _tighten_cors(app: FastAPI) -> None:
    """Replace upstream's `allow_origins=["*"]` CORS (with credentials) by the UI allowlist."""

    for index, middleware in enumerate(list(app.user_middleware)):
        if getattr(middleware, "cls", None) is CORSMiddleware:
            app.user_middleware[index] = _cors_middleware()
            return
    app.user_middleware.insert(0, _cors_middleware())


def install_access_control(app: FastAPI) -> None:
    """Called once from api.py after every router and middleware is registered."""

    _tighten_cors(app)
    # Added last, so it is the outermost middleware and runs before CORS.
    app.add_middleware(AccessControlMiddleware)
    try:
        get_token()
    except Exception:
        logger.exception("[access] failed to prepare the API token")
    logger.info(
        "[access] installed token_source=%s ui_origins=%d mcp_hosts=%d",
        token_source(),
        len(ui_origin_allowlist()),
        len(mcp_allowed_hosts_env()) + len(mcp_allowed_hosts_setting()),
    )
