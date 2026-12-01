"""Conversation list."""

from __future__ import annotations

from typing import Any

from ..registry import ToolContext, ToolResult, tool
from ..render import compact_item, one_line
from ..resolve import account_arg, kind_of
from ._util import ACCOUNT_PROP, bool_arg, clip_text, int_arg


@tool(
    name="wechat_list_sessions",
    title="List recent conversations",
    description=(
        "List WeChat conversations ordered by latest activity. Each line: display name, kind (group/direct/"
        "official), `username` (the exact id other tools accept), unread count, last activity time and a "
        "preview of the last message. Use `query` to filter by name, `kind` to keep only groups or direct chats."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Only conversations whose name contains this text."},
            "kind": {"type": "string", "enum": ["any", "group", "direct", "official"], "default": "any"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 300, "default": 30},
            "include_official": {"type": "boolean", "default": False, "description": "Include official/service accounts."},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_sessions(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = int_arg(arguments, "limit", 30, 1, 300)
    kind = str(arguments.get("kind") or "any")
    query = str(arguments.get("query") or "").strip().lower()
    include_official = bool_arg(arguments, "include_official", kind == "official")
    data = await context.api.get(
        "/api/chat/sessions",
        {
            "limit": 400 if (query or kind != "any") else limit,
            "account": account_arg(context, arguments),
            "include_official": include_official,
        },
    )
    sessions = []
    for item in data.get("sessions") or []:
        username = str(item.get("username") or "")
        item_kind = kind_of(username)
        if kind != "any" and item_kind != kind:
            continue
        if query and query not in str(item.get("name") or "").lower() and query not in username.lower():
            continue
        sessions.append(item)
        if len(sessions) >= limit:
            break
    lines = []
    for item in sessions:
        username = str(item.get("username") or "")
        unread = int(item.get("unreadCount") or 0)
        flags = []
        if unread:
            flags.append(f"{unread} unread")
        if item.get("isTop"):
            flags.append("pinned")
        flag_text = f", {', '.join(flags)}" if flags else ""
        preview = one_line(item.get("lastMessage") or "", 80)
        lines.append(
            f"- {one_line(item.get('name') or username, 40)} ({kind_of(username)}, username={username}{flag_text}) "
            f"{item.get('lastMessageTime') or ''} | {preview}"
        )
    text = "\n".join(lines) if lines else "No conversations found."
    return ToolResult(
        text=clip_text(text),
        structured={"account": data.get("account"), "sessions": [compact_item(s) for s in sessions]},
    )
