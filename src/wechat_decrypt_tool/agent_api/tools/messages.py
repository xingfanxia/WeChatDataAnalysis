"""Reading messages: a chat over a time range, context around a message, one message in full."""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any, Optional

from ..registry import ToolContext, ToolError, ToolResult, message_ref, tool
from ..render import compact_item, message_line, record_items_full, render_content, render_messages
from ..resolve import Chat, account_arg, chat_for_username, resolve_chat, resolve_member
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, clip_text, int_arg, parse_ref

DEFAULT_LIMIT = 60
MAX_LIMIT = 200
SCAN_BUDGET = 5000
AROUND_MAX = 200
MAX_MONTHS_SCANNED = 240

TYPE_ALIASES = {
    "sticker": "emoji", "stickers": "emoji", "red_packet": "redPacket", "redpacket": "redPacket",
    "call": "voip", "calls": "voip", "chat_history": "chatHistory", "forward": "chatHistory",
    "images": "image", "photo": "image", "photos": "image", "files": "file", "links": "link",
    "reply": "quote", "replies": "quote", "videos": "video", "voices": "voice", "transfers": "transfer",
}
RENDER_TYPES = [
    "text", "quote", "image", "emoji", "video", "voice", "file", "link", "chatHistory",
    "transfer", "redPacket", "location", "voip", "system",
]


# --------------------------------------------------------------------------- backend calls


async def _around(context: ToolContext, username: str, account: Optional[str], anchor_id: str, before: int, after: int):
    data = await context.api.get(
        "/api/chat/messages/around",
        {"account": account, "username": username, "anchor_id": anchor_id, "before": before, "after": after},
    )
    messages = list(data.get("messages") or [])
    index = int(data.get("anchorIndex") or 0)
    if not (0 <= index < len(messages)) or str(messages[index].get("id")) != anchor_id:
        index = next((i for i, m in enumerate(messages) if str(m.get("id")) == anchor_id), -1)
    return messages, index


async def _month_counts(context: ToolContext, username: str, account: Optional[str], year: int, month: int) -> dict[str, int]:
    data = await context.api.get(
        "/api/chat/messages/daily_counts",
        {"account": account, "username": username, "year": year, "month": month},
    )
    return {str(k): int(v or 0) for k, v in dict(data.get("counts") or {}).items()}


def _month_seq(start: date, end: date, *, forward: bool):
    y, m = (start.year, start.month) if forward else (end.year, end.month)
    stop = (end.year, end.month) if forward else (start.year, start.month)
    for _ in range(MAX_MONTHS_SCANNED):
        yield y, m
        if (y, m) == stop:
            return
        if forward:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        else:
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)


async def _find_day(
    context: ToolContext, username: str, account: Optional[str], start_ts: int, end_ts: int, *, forward: bool
) -> Optional[str]:
    """First (forward) or last (backward) local day in [start, end] that has messages."""

    start_day = date.fromtimestamp(max(0, start_ts))
    end_day = date.fromtimestamp(max(0, end_ts))
    lo, hi = start_day.isoformat(), end_day.isoformat()
    for year, month in _month_seq(start_day, end_day, forward=forward):
        counts = await _month_counts(context, username, account, year, month)
        days = sorted((d for d, c in counts.items() if c > 0 and lo <= d <= hi), reverse=not forward)
        if days:
            return days[0]
    return None


async def _day_anchor(context: ToolContext, username: str, account: Optional[str], day: str) -> Optional[str]:
    data = await context.api.get(
        "/api/chat/messages/anchor", {"account": account, "username": username, "kind": "day", "date": day}
    )
    return str(data.get("anchorId") or "") or None


async def _first_message_ts(context: ToolContext, username: str, account: Optional[str]) -> Optional[int]:
    data = await context.api.get("/api/chat/messages/anchor", {"account": account, "username": username, "kind": "first"})
    ts = data.get("createTime")
    return int(ts) if ts else None


# --------------------------------------------------------------------------- filters


def normalize_types(value: Any) -> Optional[set[str]]:
    if value in (None, "", []):
        return None
    items = value if isinstance(value, list) else str(value).split(",")
    out = set()
    for item in items:
        key = str(item).strip()
        if not key:
            continue
        key = TYPE_ALIASES.get(key.lower(), key)
        match = next((t for t in RENDER_TYPES if t.lower() == key.lower()), None)
        if match is None:
            raise ToolError(f"Unknown message type {item!r}. Use: {', '.join(RENDER_TYPES)}.")
        out.add(match)
    return out or None


class _Filter:
    def __init__(self, *, since: Optional[int], until: Optional[int], types: Optional[set[str]],
                 sender: Optional[str], sender_is_me: bool):
        self.since, self.until, self.types = since, until, types
        self.sender, self.sender_is_me = sender, sender_is_me

    @property
    def narrows(self) -> bool:
        return bool(self.types or self.sender or self.sender_is_me)

    def keep(self, m: dict[str, Any]) -> bool:
        if self.types and str(m.get("renderType") or "") not in self.types:
            return False
        if self.sender_is_me and not m.get("isSent"):
            return False
        if self.sender and str(m.get("senderUsername") or "") != self.sender:
            return False
        return True


def _ts(m: dict[str, Any]) -> int:
    try:
        return int(m.get("createTime") or 0)
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- paging


async def _walk_forward(context, chat: Chat, account, anchor_id: str, *, include_anchor: bool,
                        flt: _Filter, limit: int):
    """Collect up to `limit` messages after `anchor_id` (oldest first)."""

    collected: list[dict[str, Any]] = []
    scanned = 0
    cursor_id = anchor_id
    include = include_anchor
    more = True
    while len(collected) < limit and scanned < SCAN_BUDGET:
        messages, index = await _around(context, chat.username, account, cursor_id, 0, AROUND_MAX)
        if index < 0:
            raise ToolError("The cursor message no longer exists; restart without `cursor`.")
        chunk = messages[index:] if include else messages[index + 1:]
        include = False
        if not chunk:
            more = False
            break
        stop = False
        for m in chunk:
            scanned += 1
            cursor_id = str(m.get("id"))
            ts = _ts(m)
            if flt.until is not None and ts > flt.until:
                more, stop = False, True
                break
            if flt.since is not None and ts < flt.since:
                continue
            if flt.keep(m):
                collected.append(m)
                if len(collected) >= limit:
                    stop = True
                    break
        if stop:
            break
        if len(messages) - index - 1 < AROUND_MAX:
            more = False
            break
    return collected, more, cursor_id


async def _walk_backward(context, chat: Chat, account, anchor_id: str, *, include_anchor: bool,
                         flt: _Filter, limit: int):
    """Collect up to `limit` messages before `anchor_id` (returned newest first)."""

    collected: list[dict[str, Any]] = []
    scanned = 0
    cursor_id = anchor_id
    more = True
    if include_anchor:
        messages, index = await _around(context, chat.username, account, anchor_id, 0, 0)
        if index >= 0:
            m = messages[index]
            if (flt.until is None or _ts(m) <= flt.until) and flt.keep(m):
                collected.append(m)
    while len(collected) < limit and scanned < SCAN_BUDGET:
        messages, index = await _around(context, chat.username, account, cursor_id, AROUND_MAX, 0)
        if index < 0:
            raise ToolError("The cursor message no longer exists; restart without `cursor`.")
        chunk = list(reversed(messages[:index]))
        if not chunk:
            more = False
            break
        stop = False
        for m in chunk:
            scanned += 1
            cursor_id = str(m.get("id"))
            if flt.until is not None and _ts(m) > flt.until:
                continue
            if flt.keep(m):
                collected.append(m)
                if len(collected) >= limit:
                    stop = True
                    break
        if stop:
            break
        if index < AROUND_MAX:
            more = False
            break
    return collected, more, cursor_id


async def _latest(context, chat: Chat, account, *, flt: _Filter, limit: int):
    data = await context.api.get(
        "/api/chat/messages",
        {"account": account, "username": chat.username, "limit": min(MAX_LIMIT, limit), "offset": 0, "order": "desc"},
    )
    newest_first = list(data.get("messages") or [])
    more = bool(data.get("hasMore"))
    collected = [m for m in newest_first if flt.keep(m)][:limit]
    cursor_id = str(newest_first[-1].get("id")) if newest_first else ""
    if len(collected) < limit and more and cursor_id:
        rest, more, cursor_id = await _walk_backward(
            context, chat, account, cursor_id, include_anchor=False, flt=flt, limit=limit - len(collected)
        )
        collected.extend(rest)
    elif len(collected) >= limit:
        cursor_id = str(collected[-1].get("id"))
        more = more or len(newest_first) > len(collected)
    return collected, more, cursor_id


# --------------------------------------------------------------------------- tools


@tool(
    name="wechat_get_messages",
    title="Read a chat's messages",
    description=(
        "Read messages of one conversation (a contact or a group), oldest first, one line per message: "
        "time, sender, content rendered by type (quotes show what they reply to; images, voice, files, links, "
        "transfers, red packets, locations and calls appear as short placeholders), and a citation tag "
        "[[msg:<chat>|<id>]]. `chat` accepts a name, remark, WeChat ID or username. "
        "With `since` (or `period`) it reads forward from that time up to `until`; without it, it returns "
        "the most recent messages before `until` (default: now). Optional filters: `sender`, `types`. "
        "Paging: when more exist the output ends with a `cursor`; call again with the same arguments plus "
        "that cursor. To find specific content across a long history, use wechat_search_messages first."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat": {"type": "string", "description": "Contact or group: display name, remark, WeChat ID or username."},
            "since": {"type": "string", "description": "Start of range (inclusive). " + TIME_ARG_HELP},
            "until": {"type": "string", "description": "End of range (inclusive; a bare date means end of that day). " + TIME_ARG_HELP},
            "period": {"type": "string", "description": "Shortcut for since+until: today, yesterday, this_week, last_week, this_month, last_month, last_7_days, 2026-11, 2026-11-25 ..."},
            "sender": {"type": "string", "description": "Only messages from this person (name, remark or username), or 'me'."},
            "types": {"type": "array", "items": {"type": "string", "enum": RENDER_TYPES}, "description": "Only these message types."},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT},
            "cursor": {"type": "string", "description": "Paging cursor from a previous call."},
            "account": ACCOUNT_PROP,
        },
        "required": ["chat"],
    },
)
async def get_messages(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    chat = await resolve_chat(context, arguments.get("chat"), account=account)
    limit = int_arg(arguments, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
    since, until = resolve_range(arguments)
    types = normalize_types(arguments.get("types"))
    sender_value = str(arguments.get("sender") or "").strip()
    sender_is_me = sender_value.lower() in {"me", "self", "我", "自己"}
    sender_username = None
    if sender_value and not sender_is_me:
        sender_username = (await resolve_member(context, sender_value, account=account, group=chat)).username
    flt = _Filter(since=since, until=until, types=types, sender=sender_username, sender_is_me=sender_is_me)

    cursor = str(arguments.get("cursor") or "").strip()
    now = int(time.time())
    forward = since is not None
    if cursor:
        direction, _, cursor_id = cursor.partition(":")
        if direction not in {"a", "b"} or not cursor_id:
            raise ToolError("Invalid cursor; pass it exactly as returned.")
        forward = direction == "a"
        if forward:
            msgs, more, last_id = await _walk_forward(
                context, chat, account, cursor_id, include_anchor=False, flt=flt, limit=limit
            )
        else:
            msgs, more, last_id = await _walk_backward(
                context, chat, account, cursor_id, include_anchor=False, flt=flt, limit=limit
            )
    elif forward:
        day = await _find_day(context, chat.username, account, since, until if until is not None else now, forward=True)
        anchor = await _day_anchor(context, chat.username, account, day) if day else None
        if not anchor:
            msgs, more, last_id = [], False, ""
        else:
            msgs, more, last_id = await _walk_forward(
                context, chat, account, anchor, include_anchor=True, flt=flt, limit=limit
            )
    elif until is not None and until < now - 60:
        first_ts = await _first_message_ts(context, chat.username, account)
        day = None
        if first_ts is not None and first_ts <= until:
            day = await _find_day(context, chat.username, account, first_ts, until, forward=False)
        anchor = await _day_anchor(context, chat.username, account, day) if day else None
        if not anchor:
            msgs, more, last_id = [], False, ""
        else:
            # Messages of that day up to `until`, then older ones before the day's first message.
            same_day, _, _ = await _walk_forward(
                context, chat, account, anchor, include_anchor=True,
                flt=_Filter(since=None, until=until, types=flt.types, sender=flt.sender, sender_is_me=flt.sender_is_me),
                limit=SCAN_BUDGET,
            )
            newest_first = list(reversed(same_day))[:limit]
            more, last_id = True, anchor
            if len(newest_first) < limit:
                older, more, last_id = await _walk_backward(
                    context, chat, account, anchor, include_anchor=False, flt=flt, limit=limit - len(newest_first)
                )
                newest_first.extend(older)
            else:
                last_id = str(newest_first[-1].get("id"))
            msgs = newest_first
    else:
        msgs, more, last_id = await _latest(context, chat, account, flt=flt, limit=limit)

    if not forward:
        msgs = list(reversed(msgs))
    next_cursor = f"{'a' if forward else 'b'}:{last_id}" if more and last_id else None
    return _messages_result(chat, msgs, more=more, next_cursor=next_cursor, since=since, until=until, forward=forward)


def _messages_result(chat: Chat, msgs: list[dict[str, Any]], *, more: bool, next_cursor: Optional[str],
                     since: Optional[int], until: Optional[int], forward: bool) -> ToolResult:
    span = ""
    if msgs:
        span = f", {format_ts(msgs[0].get('createTime'))} → {format_ts(msgs[-1].get('createTime'))}"
    header = f"Chat: {chat.describe()} — {len(msgs)} messages{span} ({local_tz_label()})"
    body = render_messages(msgs, chat.username, chat_name=chat.name) if msgs else "(no messages in this range)"
    if more and next_cursor:
        direction = "newer" if forward else "older"
        footer = f"(more {direction} messages: call again with cursor=\"{next_cursor}\" and the same other arguments)"
    else:
        footer = "(no more messages in this range)"
    return ToolResult(
        text=clip_text(f"{header}\n{body}\n{footer}"),
        structured={
            "chat": chat.to_dict(),
            "messages": [compact_item(m) for m in msgs],
            "count": len(msgs),
            "has_more": bool(more and next_cursor),
            "next_cursor": next_cursor,
            "since": format_ts(since, seconds=True) if since else None,
            "until": format_ts(until, seconds=True) if until else None,
        },
    )


@tool(
    name="wechat_get_message_context",
    title="Messages around a message",
    description=(
        "Show the conversation around one message, given its citation tag [[msg:<chat>|<id>]] from another "
        "tool (e.g. a search hit). Returns `before` messages, the message itself (marked with ▶), and `after` "
        "messages, with citation tags."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Citation tag [[msg:<chat>|<id>]] (or '<chat>|<id>')."},
            "before": {"type": "integer", "minimum": 0, "maximum": 100, "default": 15},
            "after": {"type": "integer", "minimum": 0, "maximum": 100, "default": 15},
            "account": ACCOUNT_PROP,
        },
        "required": ["ref"],
    },
)
async def get_message_context(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    username, message_id = parse_ref(arguments.get("ref"))
    before = int_arg(arguments, "before", 15, 0, 100)
    after = int_arg(arguments, "after", 15, 0, 100)
    messages, index = await _around(context, username, account, message_id, before, after)
    if index < 0:
        raise ToolError("Message not found for that ref.")
    chat = await chat_for_username(context, username, account=account)
    lines = [f"Chat: {chat.describe()} ({local_tz_label()})"]
    for i, m in enumerate(messages):
        mark = "▶ " if i == index else "  "
        lines.append(mark + message_line(m, username, chat_name=chat.name))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "chat": chat.to_dict(),
            "anchor_index": index,
            "messages": [compact_item(m) for m in messages],
        },
    )


@tool(
    name="wechat_get_message",
    title="One message in full",
    description=(
        "Full details of one message by citation tag: every parsed field, the complete text, link URL, file "
        "name/size, transfer details, voice transcript, and for forwarded chat histories the full list of "
        "forwarded messages. Use wechat_get_image for picture content."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Citation tag [[msg:<chat>|<id>]]."},
            "account": ACCOUNT_PROP,
        },
        "required": ["ref"],
    },
)
async def get_message(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    username, message_id = parse_ref(arguments.get("ref"))
    messages, index = await _around(context, username, account, message_id, 0, 0)
    if index < 0:
        raise ToolError("Message not found for that ref.")
    m = messages[index]
    chat = await chat_for_username(context, username, account=account)
    lines = [
        f"Chat: {chat.describe()}",
        f"Time: {format_ts(m.get('createTime'), seconds=True)} ({local_tz_label()})",
        f"Sender: {'Me' if m.get('isSent') else (m.get('senderDisplayName') or m.get('senderUsername') or '?')}"
        f" (username={m.get('senderUsername') or ''})",
        f"Type: {m.get('renderType')}",
        f"Rendered: {render_content(m)}",
        f"Ref: {message_ref(username, message_id)}",
    ]
    full_text = str(m.get("content") or "")
    if full_text and len(full_text) > 200:
        lines.append("Full text:\n" + full_text[:20000])
    records = record_items_full(str(m.get("recordItem") or "")) if m.get("renderType") == "chatHistory" else []
    if records:
        lines.append(f"Forwarded messages ({len(records)}):")
        for r in records:
            lines.append(f"  {r['time']} {r['sender']}: {r['text'][:500]}")
    structured = {"chat": chat.to_dict(), "message": compact_item(m, drop={"recordItem"})}
    if records:
        structured["forwarded"] = records
    return ToolResult(text=clip_text("\n".join(lines)), structured=structured)
