"""Access control for the HTTP API and the MCP endpoint.

Rules (docs/fork/README.md, 访问控制; docs/fork/agent-access.md):

- In-process requests from `InternalApi` carry an ASGI scope marker that a
  network client cannot set; they are always allowed.
- `/mcp` is the only route reachable from another machine, and the API token
  is required on every request to it, from anywhere. Its `Host` must be a
  loopback name or one of the "extra allowed hosts" (tunnel host names). A
  present `Origin` must be the request's own origin or allowlisted.
- The token authorises `/mcp` only. Every other route is served to loopback
  peers in a trusted UI context, judged per request, and to nobody else:
  * `Host` is a loopback name with the port this connection was accepted on;
  * a present `Origin` equals the served origin or is in `WECHAT_TOOL_UI_ORIGINS`
    (the literal `null` never is);
  * `Sec-Fetch-Site: cross-site|same-site` is rejected unless the Origin (or,
    for no-CORS requests without Origin, the Referer origin) is allowlisted.
    This covers `<img>`, navigations and EventSource, which CORS does not stop.
  Requests without Origin and Sec-Fetch headers (curl, the Electron main
  process, local scripts) are trusted: same-user local processes can read.
- `/api/` responses get `Cross-Origin-Resource-Policy: same-origin`, and
  `Cache-Control: public` is downgraded to `private`.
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
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers, MutableHeaders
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
    entry = str(value or "").strip().lower().rstrip(".")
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


def _parse_host(host_header: Optional[str]) -> tuple[str, Optional[int]]:
    raw = str(host_header or "").strip().lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return raw, None
        name, rest = raw[1:end], raw[end + 1 :]
        port = rest[1:] if rest.startswith(":") else ""
    elif raw.count(":") == 1:
        name, port = raw.split(":", 1)
    else:
        name, port = raw, ""
    if not port:
        return name, None
    try:
        return name, int(port)
    except ValueError:
        return name, -1


def is_loopback_hostname(host_header: Optional[str]) -> bool:
    return _parse_host(host_header)[0] in _LOOPBACK_HOSTNAMES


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
    """Normalise an origin to `scheme://host[:port]` (default ports dropped); '' if invalid."""

    raw = str(origin or "").strip()
    if not raw or raw == "null":
        return ""
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme in {"app", "file"}:
        return f"{scheme}://{(parts.hostname or '').lower()}"
    if scheme not in {"http", "https"} or not parts.hostname or parts.path not in {"", "/"}:
        return ""
    host = parts.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _served_origin(scope: Scope, host_header: Optional[str]) -> str:
    scheme = str(scope.get("scheme") or "http").lower()
    return _origin_key(f"{scheme}://{str(host_header or '').strip()}")


def _connection_port(scope: Scope) -> Optional[int]:
    server = scope.get("server")
    try:
        return int(server[1]) if server and server[1] else None
    except (TypeError, ValueError, IndexError):
        return None


def served_host_ok(scope: Scope, host_header: Optional[str]) -> bool:
    """Host is a loopback name with the port this connection was accepted on."""

    name, port = _parse_host(host_header)
    if name not in _LOOPBACK_HOSTNAMES:
        return False
    actual = _connection_port(scope)
    if actual is None:
        return True
    scheme_default = 443 if str(scope.get("scheme") or "http") == "https" else 80
    return (port if port is not None else scheme_default) == actual


def mcp_host_ok(host_header: Optional[str]) -> bool:
    if is_loopback_hostname(host_header):
        return True
    raw = str(host_header or "").strip().lower().rstrip(".")
    name, _ = _parse_host(raw)
    for entry in mcp_allowed_hosts_setting() + mcp_allowed_hosts_env():
        if entry == raw or (":" not in entry and entry == name):
            return True
    return False


def ui_origin_ok(scope: Scope, origin: str, host_header: Optional[str]) -> bool:
    key = _origin_key(origin)
    if not key:
        return False
    return key == _served_origin(scope, host_header) or key in ui_origin_allowlist()


def request_token(headers: Headers) -> str:
    auth = str(headers.get("authorization") or "").strip()
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return str(headers.get(TOKEN_HEADER) or "").strip()


def _client_host(scope: Scope) -> str:
    client = scope.get("client")
    try:
        return str(client[0]) if client else ""
    except (TypeError, IndexError):
        return ""


def trusted_ui_rejection(scope: Scope, headers: Optional[Headers] = None) -> Optional[tuple[str, str]]:
    """Why a loopback request is not a trusted UI request, or None when it is."""

    headers = headers or Headers(scope=scope)
    if not is_loopback_ip(_client_host(scope)):
        return "remote_client", "Only /mcp is reachable from other machines."
    host = headers.get("host")
    if not served_host_ok(scope, host):
        return "host_not_allowed", "Host not allowed. Use the address the app is served on (127.0.0.1 or localhost)."
    origin = headers.get("origin")
    allowlist = ui_origin_allowlist()
    if origin is not None and not ui_origin_ok(scope, origin, host):
        return "origin_not_allowed", "Origin not allowed."
    site = str(headers.get("sec-fetch-site") or "").strip().lower()
    if site in {"cross-site", "same-site"}:
        if origin is not None:
            vouched = _origin_key(origin) in allowlist
        else:
            vouched = _origin_key(_referer_origin(headers.get("referer"))) in allowlist
        if not vouched:
            return "cross_site", "Cross-site requests are not allowed."
    return None


def _referer_origin(referer: Optional[str]) -> str:
    try:
        parts = urlsplit(str(referer or "").strip())
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def is_trusted_local(scope: Scope) -> bool:
    return is_internal_scope(scope) or trusted_ui_rejection(scope) is None


def _is_mcp_path(path: str) -> bool:
    return path == MCP_PATH or path.startswith(MCP_PATH + "/")


def _deny(status: int, message: str, *, code: str) -> JSONResponse:
    response = JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)
    if status == 401:
        response.headers["WWW-Authenticate"] = 'Bearer realm="wechat-data-analysis"'
    return response


def check_request(scope: Scope) -> Optional[JSONResponse]:
    """None to let the request through, else the rejection response."""

    if is_internal_scope(scope):
        return None
    headers = Headers(scope=scope)
    path = str(scope.get("path") or "")

    if _is_mcp_path(path):
        host = headers.get("host")
        if not mcp_host_ok(host):
            return _deny(403, "Host not allowed for /mcp. Add it under 设置 → 接口与 MCP.", code="host_not_allowed")
        origin = headers.get("origin")
        if origin is not None and not ui_origin_ok(scope, origin, host):
            return _deny(403, "Origin not allowed.", code="origin_not_allowed")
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

        if scope["type"] != "http" or not str(scope.get("path") or "").startswith("/api/"):
            await self.app(scope, receive, send)
            return

        async def send_private(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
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
