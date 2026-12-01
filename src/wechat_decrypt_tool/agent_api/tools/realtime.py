"""Waiting for new messages (fork: backed by standalone sync's journal)."""

from __future__ import annotations

from typing import Any

from ..registry import ToolContext, ToolResult, tool
from ..render import compact_item, render_messages
from ..resolve import Chat, account_arg, chat_for_username, resolve_chat
from ..timeparse import local_tz_label
from ._util import ACCOUNT_PROP, bool_arg, clip_text, int_arg

DEFAULT_TIMEOUT = 25
MAX_TIMEOUT = 50
DEFAULT_LIMIT = 100
MAX_LIMIT = 500


@tool(
    name="wechat_wait_for_messages",
    title="Wait for new messages",
    description=(
        "Block until new WeChat messages arrive, then return them; or return an empty list after `timeout_seconds` "
        f"(default {DEFAULT_TIMEOUT}, max {MAX_TIMEOUT}). `chats` limits it to some conversations (names, remarks, "
        "WeChat IDs or usernames); empty means any chat, excluding official/service accounts unless "
        "`include_official`. Messages use the same one-line format and [[msg:<chat>|<id>]] citation tags as "
        "wechat_get_messages. Always pass the returned `cursor` to the next call: it continues exactly where this "
        "call stopped, so nothing is missed or repeated between calls. Without a cursor only messages arriving "
        "after the call are returned."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chats": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Conversations to watch; empty = any chat.",
            },
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT, "default": DEFAULT_TIMEOUT},
            "cursor": {"type": "string", "description": "Cursor from the previous call."},
            "include_official": {"type": "boolean", "default": False},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT},
            "account": ACCOUNT_PROP,
        },
    },
)
async def wait_for_messages(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    raw_chats = arguments.get("chats") or []
    if isinstance(raw_chats, str):
        raw_chats = [c for c in raw_chats.split(",") if c.strip()]
    chats: dict[str, Chat] = {}
    for value in raw_chats:
        chat = await resolve_chat(context, value, account=account)
        chats[chat.username] = chat
    timeout = int_arg(arguments, "timeout_seconds", DEFAULT_TIMEOUT, 1, MAX_TIMEOUT)
    data = await context.api.get(
        "/api/standalone-sync/messages/wait",
        {
            "account": account,
            "usernames": ",".join(chats) or None,
            "include_official": bool_arg(arguments, "include_official", False),
            "cursor": str(arguments.get("cursor") or "").strip() or None,
            "timeout": timeout,
            "limit": int_arg(arguments, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
        },
    )
    cursor = str(data.get("cursor") or "")
    by_chat: dict[str, list[dict[str, Any]]] = {}
    for item in data.get("messages") or []:
        by_chat.setdefault(str(item.get("username") or ""), []).append(dict(item.get("message") or {}))
    for username in by_chat:
        if username not in chats:
            chats[username] = await chat_for_username(context, username, account=account)

    total = sum(len(v) for v in by_chat.values())
    notes = []
    if data.get("cursorReset"):
        notes.append("the cursor was from an older sync journal, so waiting restarted from now")
    if not data.get("journal"):
        notes.append("standalone sync has not recorded any messages yet; is the sync running?")
    if total:
        header = f"{total} new messages in {len(by_chat)} chat(s) ({local_tz_label()})"
        blocks = [
            f"Chat: {chats[u].describe()} — {len(msgs)} new\n{render_messages(msgs, u, chat_name=chats[u].name)}"
            for u, msgs in by_chat.items()
        ]
        body = "\n\n".join(blocks)
    else:
        header = f"No new messages within {timeout}s"
        body = ""
    footer = f"(cursor=\"{cursor}\": pass it to the next wechat_wait_for_messages call)"
    text = "\n".join(part for part in (header, *(f"Note: {n}" for n in notes), body, footer) if part)
    return ToolResult(
        text=clip_text(text),
        structured={
            "cursor": cursor,
            "timed_out": not total,
            "count": total,
            "chats": [chats[u].to_dict() for u in by_chat],
            "messages": [
                {"chat": u, **compact_item(m)} for u, msgs in by_chat.items() for m in msgs
            ],
        },
    )
