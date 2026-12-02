"""Tool registry shared by the MCP server and the built-in AI assistant.

One tool definition serves both callers: `routers/mcp.py` exposes every
registered tool over MCP, and `ai/` hands the same list to the model as
function tools. Add a tool once, in `agent_api/tools/`.

Citations: every message a tool returns is tagged with `message_ref()` so an
answer can point at the exact message. The frontend turns the tag into a link
that opens the chat at that message.
"""

from __future__ import annotations

import contextvars
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from ..logging_config import get_logger
from .internal_api import InternalApi, InternalApiError

logger = get_logger(__name__)

# `[[msg:<session username>|<message id>]]` — `message id` is the `id` field of
# /api/chat/messages items (also the `anchor_id` of /api/chat/messages/around).
MESSAGE_REF_RE = re.compile(r"\[\[msg:([^|\]\s]+)\|([^\]\s]+)\]\]")


def message_ref(session_username: str, message_id: str) -> str:
    return f"[[msg:{session_username}|{message_id}]]"


class ToolError(Exception):
    """A failure the caller (model or MCP client) can act on. Message is shown as-is."""


@dataclass(frozen=True)
class ToolImage:
    data: bytes
    mime_type: str


@dataclass
class ToolResult:
    text: str
    structured: Optional[dict[str, Any]] = None
    images: list[ToolImage] = field(default_factory=list)
    is_error: bool = False


@dataclass
class ToolContext:
    api: InternalApi
    # Default account for tools whose `account` argument is omitted. None means
    # the backend's own default account.
    account: Optional[str] = None
    # "mcp" | "assistant" | "task" — for logging and per-caller limits.
    caller: str = "mcp"
    # Reads a picture from files on this computer: `local_media.read_local_picture` unless a test injects one.
    pictures: Optional[Callable[..., tuple[bytes, str]]] = None

    def read_picture(self, account: Optional[str], **kwargs: Any) -> tuple[bytes, str]:
        if self.pictures is not None:
            return self.pictures(account, **kwargs)
        from .local_media import read_local_picture

        return read_local_picture(account, **kwargs)


# Whether the current call may use account-wide lookups by a checksum the sender supplied (forwarded
# attachments: hardlink table, the app's cache, name search, msg/file by md5). Such a checksum proves the
# bytes are the same, not that this chat received them. MCP calls carry the owner's account-wide access;
# the assistant sets this per call from its question scope (ai/agent.py `_run_tool`): True only for an
# unrestricted question. Anything else (unset, restricted) gets in-chat lookups only.
ACCOUNT_WIDE_LOOKUPS: contextvars.ContextVar[Optional[bool]] = contextvars.ContextVar("wda_account_wide_lookups", default=None)


def account_wide_lookups(context: ToolContext) -> bool:
    if context.caller == "mcp":
        return True
    return ACCOUNT_WIDE_LOOKUPS.get() is True


ToolHandler = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    # False for tools that change state (start an export, trigger a sync, send).
    read_only: bool = True
    category: str = "chat"
    # True for tools that may contact a server outside this computer (MCP `openWorldHint`).
    open_world: bool = False


_REGISTRY: dict[str, ToolSpec] = {}
_builtin_loaded = False


def register(spec: ToolSpec) -> None:
    if spec.name in _REGISTRY:
        raise ValueError(f"Duplicate agent tool: {spec.name}")
    _REGISTRY[spec.name] = spec


def tool(
    *,
    name: str,
    title: str,
    description: str,
    input_schema: dict[str, Any],
    read_only: bool = True,
    category: str = "chat",
    open_world: bool = False,
) -> Callable[[ToolHandler], ToolHandler]:
    def decorator(handler: ToolHandler) -> ToolHandler:
        register(
            ToolSpec(
                name=name,
                title=title,
                description=description,
                input_schema=input_schema,
                handler=handler,
                read_only=read_only,
                category=category,
                open_world=open_world,
            )
        )
        return handler

    return decorator


def _load_builtin_tools() -> None:
    global _builtin_loaded
    if _builtin_loaded:
        return
    _builtin_loaded = True
    from . import tools  # noqa: F401  (import registers the built-in tools)


def list_tools() -> list[ToolSpec]:
    _load_builtin_tools()
    return sorted(_REGISTRY.values(), key=lambda spec: spec.name)


def get_tool(name: str) -> Optional[ToolSpec]:
    _load_builtin_tools()
    return _REGISTRY.get(name)


def _check_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> None:
    schema = spec.input_schema or {}
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if arguments.get(key) in (None, ""):
            raise ToolError(f"Missing required argument: {key}")
    unknown = sorted(set(arguments) - set(properties))
    if unknown:
        raise ToolError(
            f"Unknown argument(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(properties))}"
        )


# Absolute local paths (`/Users/...`, `/private/...`, `~/...`) in error text, including following space-separated
# pieces that still contain `/` (an unquoted path with spaces); API routes (`/api/...`, `/mcp`) and URLs
# (`https://host/...`) are left alone.
_LOCAL_PATH_RE = re.compile(
    r"(?<![\w.:/~-])(?:~|/(?!api/|mcp\b))[^\s'\"<>|,;()\[\]]*/[^\s'\"<>|,;()\[\]]*(?:\s+[^\s'\"<>|,;()\[\]]*/[^\s'\"<>|,;()\[\]]*)*"
)
_QUOTED_PATH_RE = re.compile(r"""(['"])(?:~|/(?!api/|mcp\b))[^'"\n]*\1""")


def redact_paths(text: str) -> str:
    """Error text without local file-system paths (they name the user, the account and folder layout)."""

    text = _QUOTED_PATH_RE.sub("<path>", str(text or ""))
    return _LOCAL_PATH_RE.sub("<path>", text)


async def call_tool(name: str, arguments: Optional[dict[str, Any]], context: ToolContext) -> ToolResult:
    """Run a tool. Never raises: failures come back as `is_error` results, with local paths removed."""

    spec = get_tool(name)
    if spec is None:
        return ToolResult(text=f"Unknown tool: {name}", is_error=True)
    args = dict(arguments or {})
    try:
        _check_arguments(spec, args)
        return await spec.handler(context, args)
    except ToolError as exc:
        return ToolResult(text=redact_paths(str(exc)), is_error=True)
    except InternalApiError as exc:
        return ToolResult(text=redact_paths(str(exc)), is_error=True)
    except OSError as exc:
        logger.exception("[agent-api] tool failed name=%s caller=%s", name, context.caller)
        # OSError messages carry the file name; report only the kind of failure.
        return ToolResult(text=f"Tool {name} failed: {type(exc).__name__} ({exc.strerror or 'file error'})", is_error=True)
    except Exception as exc:
        logger.exception("[agent-api] tool failed name=%s caller=%s", name, context.caller)
        return ToolResult(text=redact_paths(f"Tool {name} failed: {type(exc).__name__}: {exc}"), is_error=True)
