"""Conversation list tool (reference implementation for the tool pattern)."""

from __future__ import annotations

import time
from typing import Any

from ..registry import ToolContext, ToolResult, tool


def _format_time(timestamp: Any) -> str:
    try:
        value = int(timestamp or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


@tool(
    name="wechat_list_sessions",
    title="List recent conversations",
    description=(
        "List WeChat conversations ordered by latest activity. Returns each "
        "conversation's display name, its `username` (the id other tools take), "
        "whether it is a group, and a preview of the last message."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
            "account": {"type": "string", "description": "Account wxid; omit for the default account."},
        },
    },
)
async def list_sessions(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = max(1, min(int(arguments.get("limit") or 30), 200))
    data = await context.api.get(
        "/api/chat/sessions",
        {"limit": limit, "account": arguments.get("account") or context.account},
    )
    sessions = list(data.get("sessions") or [])
    lines = []
    for item in sessions:
        kind = "group" if item.get("isGroup") else "direct"
        preview = str(item.get("lastMessage") or "").replace("\n", " ")[:80]
        when = _format_time(item.get("lastMessageTime"))
        lines.append(f"- {item.get('name') or item.get('username')} ({kind}, username={item.get('username')}) {when} | {preview}")
    text = "\n".join(lines) if lines else "No conversations found."
    return ToolResult(text=text, structured={"account": data.get("account"), "sessions": sessions})
