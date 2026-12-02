"""Reading messages: a chat over a time range, context around a message, one message in full."""

from __future__ import annotations

import hashlib
import io
import re
import time
from datetime import date, datetime
from typing import Any, Optional

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolResult, message_ref, tool
from ..render import (
    _QUOTE_TYPE_LABELS as QUOTE_MEDIA_TYPES,
    MAX_QUOTE_CHARS,
    compact_item,
    human_size,
    message_line,
    one_line,
    RecordError,
    parse_record_document,
    project_displayed_record,
    record_from_message,
    render_content,
    render_messages,
)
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


def chat_tables(username: str) -> set[str]:
    """Table names (lower case) the backend uses for a chat's messages: `Msg_<md5>` or `Chat_<md5>`."""

    digest = hashlib.md5(str(username).encode("utf-8")).hexdigest()
    return {f"msg_{digest}", f"chat_{digest}"}


def check_message_in_chat(username: str, message_id: str) -> None:
    """Refuse a message id that names another chat's table.

    A message id is `<db>:<table>:<local id>`, and the table is `Msg_<md5(chat
    username)>` (`_resolve_msg_table_name`). The backend reads the table named in
    the id, so without this check a ref like `[[msg:<chat A>|<db>:Msg_<md5(B)>:<n>]]`
    would return chat B's message under chat A's name, and the assistant's
    per-conversation scope (which checks the chat in the ref) would not see it.
    The table must equal one of the chat's own names, not merely contain its
    digest. Locally added messages (`local:...`) are looked up per chat by the
    backend.
    """

    if str(message_id).startswith("local:"):
        return
    parts = str(message_id).split(":", 2)
    table = parts[1].strip().lower() if len(parts) == 3 else ""
    if table and table not in chat_tables(username):
        raise ToolError("That message id does not belong to the chat in the ref. Pass the [[msg:...]] tag exactly as a tool returned it.")


HIDDEN_MESSAGE = (
    "This message is hidden in the owner's app (hidden locally); its content, attachments and quoted text "
    "are not available to tools."
)


async def _around(context: ToolContext, username: str, account: Optional[str], anchor_id: str, before: int, after: int):
    check_message_in_chat(username, anchor_id)
    data = await context.api.get(
        "/api/chat/messages/around",
        {"account": account, "username": username, "anchor_id": anchor_id, "before": before, "after": after},
    )
    messages = list(data.get("messages") or [])
    index = int(data.get("anchorIndex") or 0)
    if not (0 <= index < len(messages)) or str(messages[index].get("id")) != anchor_id:
        index = next((i for i, m in enumerate(messages) if str(m.get("id")) == anchor_id), -1)
    return messages, index


async def load_ref(context: ToolContext, ref: Any, account: Optional[str], *, before: int = 0, after: int = 0):
    """The one way ref-taking tools read a message: `(username, message_id, messages, anchor index)`.

    Refuses a ref whose id names another chat's table, a missing message, and a
    message the owner hid in this app: the backend still returns a hidden anchor
    (content blanked, attachment fields kept) so the UI can draw its placeholder,
    but no tool renders it, returns its fields or looks up its media or file.
    """

    username, message_id = parse_ref(ref)
    messages, index = await _around(context, username, account, message_id, before, after)
    if index < 0:
        raise ToolError("Message not found for that ref.")
    anchor = messages[index]
    check_message_in_chat(username, str(anchor.get("id") or message_id))
    if anchor.get("localHidden"):
        raise ToolError(HIDDEN_MESSAGE)
    return username, message_id, messages, index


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
        if m.get("localHidden"):  # a hidden anchor the backend returned for positioning; never listed
            return False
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
    before = int_arg(arguments, "before", 15, 0, 100)
    after = int_arg(arguments, "after", 15, 0, 100)
    username, message_id, messages, index = await load_ref(context, arguments.get("ref"), account, before=before, after=after)
    anchor = messages[index]
    messages = [m for m in messages if m is anchor or not m.get("localHidden")]
    index = messages.index(anchor)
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
        "Full details of one message by citation tag: every parsed field, the complete text, the quoted message "
        "in full, link URL, file name/size, a video's length and size, transfer details, voice transcript, and "
        "for forwarded chat histories the numbered list of forwarded messages (#1, #2, ...). Use wechat_get_image "
        "for picture content and wechat_read_file for a file's text."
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
    username, message_id, messages, index = await load_ref(context, arguments.get("ref"), account)
    m = messages[index]
    chat = await chat_for_username(context, username, account=account)
    render_type = str(m.get("renderType") or "")
    lines = [
        f"Chat: {chat.describe()}",
        f"Time: {format_ts(m.get('createTime'), seconds=True)} ({local_tz_label()})",
        f"Sender: {'Me' if m.get('isSent') else (m.get('senderDisplayName') or m.get('senderUsername') or '?')}"
        f" (username={m.get('senderUsername') or ''})",
        f"Type: {render_type}",
        f"Rendered: {render_content(m)}",
        f"Ref: {message_ref(username, message_id)}",
    ]
    full_text = str(m.get("content") or "")
    if full_text and len(full_text) > 200:
        lines.append("Full text:\n" + full_text[:20000])
    quoted = str(m.get("quoteContent") or "").strip()
    if render_type == "quote" and len(quoted) > MAX_QUOTE_CHARS and str(m.get("quoteType") or "") not in QUOTE_MEDIA_TYPES:
        lines.append(f"Quoted message in full ({one_line(m.get('quoteTitle') or 'a message', 40)}):\n" + quoted[:QUOTE_FULL_CHARS])
    video: dict[str, Any] = {}
    if render_type == "video":
        video = await video_meta(context, username, str(m.get("id") or message_id), account)
        described = describe_video(video)
        lines.append(f"Video: {described or 'length unknown'}. wechat_get_image shows its cover.")
    elif render_type == "file":
        lines.append("Read the file's text with wechat_read_file (text, PDF, Word, Excel and PowerPoint files).")
    records: list[dict[str, str]] = []
    total = 0
    confirmed = False
    if render_type == "chatHistory":
        # Numbers come from the stored record (the binding path) whenever it can be read; the app's parsed
        # text is only a fallback for showing the items, and then none of them can be opened.
        # What is shown is always what the chat window lists (`project_displayed_record`); numbers and
        # files come from the stored record, which must agree with it in every value shown.
        try:
            total, _stored, records = await stored_forwarded_items(context, username, str(m.get("id") or message_id),
                                                                   account, str(m.get("recordItem") or ""))
            confirmed = True
        except ToolError as stored_error:
            try:
                total, records = project_displayed_record(str(m.get("recordItem") or ""), MAX_FORWARDED_ITEMS)
            except RecordError as exc:
                lines.append(f"Forwarded messages: not shown ({exc}).")
            if records:
                lines.append(f"{stored_error} Items are listed as the app shows them and cannot be opened.")
    if records:
        more = f", the first {len(records)} listed" if total > len(records) else ""
        lines.append(f"Forwarded messages ({total}{more}):")
        media = False
        for number, r in enumerate(records, start=1):
            mark = "" if confirmed or r["kind"] not in {"image", "video", "sticker", "file"} else " (cannot be confirmed)"
            lines.append(f"  #{number} {r['time']} {r['sender']}: {_record_item_text(r)}{mark}")
            media = media or r["kind"] in {"image", "video", "sticker", "file"}
        if media and confirmed:
            lines.append(
                "Pictures, video covers and stickers of these items: wechat_get_image with this ref and item=<#>; "
                "files: wechat_read_file with this ref and item=<#>."
            )
    structured = {"chat": chat.to_dict(), "message": compact_item(m, drop={"recordItem"})}
    if video:
        structured["video"] = video
    if records:
        structured["forwarded"] = [{k: v for k, v in r.items() if k not in _RECORD_ID_FIELDS} for r in records]
    return ToolResult(text=clip_text("\n".join(lines)), structured=structured)


QUOTE_FULL_CHARS = 4000
_RECORD_ID_FIELDS = {"fullmd5", "thumbfullmd5", "md5", "fromnewmsgid", "srcMsgCreateTime"}
_RAW_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}:[A-Za-z0-9_]{1,80}:\d{1,12}$")
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
RAW_XML_MAX_BYTES = 1024 * 1024  # cap of `_raw_xml`'s own decoding (hex bytes, zstd frames; plain text passes as is)
# and of `_column_state` (every column read to bind a forwarded record: serialized size, then decoded size)
_ZSTD_MAX_WINDOW = 1 << 21


def _record_item_text(r: dict[str, Any]) -> str:
    kind = r.get("kind")
    if kind == "file":
        size = human_size(r.get("size"))
        return f"[file: {one_line(r.get('title') or r.get('text') or '?', 160)}{', ' + size if size else ''}]"
    if kind == "video":
        seconds = _int(r.get("duration"))
        return f"[video{f' {seconds}s' if seconds else ''}]"
    if kind in {"image", "sticker"}:
        return f"[{'picture' if kind == 'image' else 'sticker'}]"
    return one_line(r.get("text") or "", 500)


def _int(value: Any) -> int:
    try:
        return int(str(value or "").strip() or 0)
    except ValueError:
        return 0


def _raw_xml(value: Any) -> str:
    """Message XML from a /api/chat/messages/raw column (text, or hex of a zstd frame).

    Text that already looks like XML is returned unchanged. Only what this helper decodes itself is
    bounded, the same way as the forwarded-record path: hex is size-checked before any copy or
    conversion and checked linearly (`_hex_column_bytes`), and a zstd frame is decompressed by streaming
    (`_bounded_zstd`), at `RAW_XML_MAX_BYTES`; over it the result is "" (no video metadata). This is not a
    limit on the message path as a whole: the /around route the tools use renders the same row with its
    own decoder.
    """

    text = str(value or "")
    if "<" in text:
        return text
    data, status = _hex_column_bytes(text)  # the raw route writes binary columns as `0x<hex>`
    if status != "ok" or not data:
        return ""
    if data.startswith(_ZSTD_MAGIC):
        data = _bounded_zstd(data)
    if len(data) > RAW_XML_MAX_BYTES:
        return ""  # no metadata rather than a large read; the caller treats it as unknown
    return data.decode("utf-8", errors="replace")


def _hex_column_bytes(text: str) -> tuple[Optional[bytes], str]:
    """(bytes, "ok"|"too_large"|"invalid") of a binary column as /raw serializes it (`0x<hex>`, or bare hex).

    The size is checked before any copy or conversion (at most 2 * RAW_XML_MAX_BYTES hex digits), and the
    characters by a linear test, not a regex (a backtracking `(?:..)*` pattern reserves memory per digit pair).
    """

    start = 2 if text.startswith("0x") else 0
    digits = len(text) - start
    if digits > 2 * RAW_XML_MAX_BYTES:
        return None, "too_large"
    if digits % 2 or not text.isascii() or not text.isalnum():
        return None, "invalid"
    try:
        return bytes.fromhex(text[start:] if start else text), "ok"
    except ValueError:
        return None, "invalid"


def _bounded_zstd(data: bytes) -> bytes:
    """Decompress a zstd frame by streaming, stopping at `RAW_XML_MAX_BYTES`; b"" when over it or invalid."""

    out, status = _bounded_zstd_status(data)
    return out if status == "ok" else b""


def _bounded_zstd_status(data: bytes) -> tuple[bytes, str]:
    """(bytes, "ok"|"too_large"|"invalid"): a zstd frame decompressed by streaming, up to `RAW_XML_MAX_BYTES`.

    `ZstdDecompressor().decompress()` allocates the content size the frame header
    declares (ignoring `max_output_size`), so a row can make it reserve any amount.
    The stream reader fills small buffers instead, and the window is capped.
    """

    try:
        import zstandard

        reader = zstandard.ZstdDecompressor(max_window_size=_ZSTD_MAX_WINDOW).stream_reader(io.BytesIO(data))
        chunks: list[bytes] = []
        total = 0
        with reader:
            while True:
                chunk = reader.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > RAW_XML_MAX_BYTES:
                    return b"", "too_large"
                chunks.append(chunk)
        return b"".join(chunks), "ok"
    except Exception:
        return b"", "invalid"


RECORD_UNCONFIRMED = "The forwarded items' pictures and files cannot be confirmed:"
DISPLAY_MISMATCH = "the record the app displays and the stored record cannot be confirmed to be the same."
# Fields compared between the displayed record and the stored one, item by item (with the item count).
# Compared between the stored record and what the chat window lists, item by item (with the item count):
# for every item its type and the text the window shows for it (sender, time, name, description); for items
# that can be opened also their format, size, length and checksums. (A nested history's format and size are
# a nested item's in the window's data and not shown; they are not compared, and what is returned is the
# window's value.)
_COMPARED_FIELDS = ("dataType", "kind", "sender", "time", "title", "desc")
_COMPARED_OPENABLE = ("format", "size", "duration", "fullmd5", "thumbfullmd5", "md5")
_OPENABLE_KINDS = {"image", "video", "sticker", "file"}
MAX_FORWARDED_ITEMS = 200  # items read from a forwarded history; only these can be listed and opened


async def stored_forwarded_items(context: ToolContext, username: str, message_id: str, account: Optional[str],
                                 displayed_record: str) -> tuple[int, list[dict[str, str]], list[dict[str, str]]]:
    """Items of a forwarded chat history read from the stored message row itself (binding path).

    Which file or picture an item is, and the checksum it must match, come only from the strict parse of the
    stored row (`render.record_from_message`, `render.parse_record_document`):
    1. Each of the row's two columns (`compress_content`, `message_content`) is size-checked as /raw serialized
       it, then decoded with bounds only (`_column_state`: streamed zstd and strict UTF-8, at most
       `RAW_XML_MAX_BYTES`) and parsed strictly. A column over a bound refuses the row (which copy the app
       shows cannot be told within the bounds). Two records with different items refuse it; none refuses it.
    2. The record the app displays for this message (`displayed_record`, the `recordItem` the /around route
       rendered) is projected the way the chat window lists it (`render.project_displayed_record`) and must
       match the stored record (`_same_record`): the same number of items, and for each of the first
       MAX_FORWARDED_ITEMS every value the tools return (`_COMPARED_FIELDS`), plus the checksums of items
       that can be opened. Otherwise refused.
    Returns (item count, stored items, listed items): the stored items choose files and checksums; the listed
    items are what is shown (equal in every compared value). ToolError when refused.
    """

    if not _RAW_MESSAGE_ID_RE.match(str(message_id or "")):
        raise ToolError(f"{RECORD_UNCONFIRMED} the stored message cannot be located.")
    check_message_in_chat(username, message_id)
    try:
        data = await context.api.get("/api/chat/messages/raw", {"account": account, "username": username, "message_id": message_id})
    except InternalApiError as exc:
        raise ToolError(f"{RECORD_UNCONFIRMED} the stored message cannot be read.") from exc
    row = dict(data.get("row") or {})
    states = [_column_state(row.get(column)) for column in ("compress_content", "message_content")]
    if any(state == "too_large" for state, _detail in states):
        raise ToolError(f"{RECORD_UNCONFIRMED} the stored message is too large to tell which copy the app shows.")
    records = [detail for state, detail in states if state == "record"]
    if not records:
        reasons = [str(detail) for state, detail in states if state == "not_a_record"]
        raise ToolError(f"{RECORD_UNCONFIRMED} {reasons[-1] if reasons else 'the stored message cannot be read.'}")
    if len(records) == 2 and records[0] != records[1]:
        raise ToolError(f"{RECORD_UNCONFIRMED} the message is stored twice with different contents.")
    count, items = records[0]
    try:
        shown_count, shown = project_displayed_record(str(displayed_record or ""), MAX_FORWARDED_ITEMS)
    except RecordError as exc:
        raise ToolError(f"{RECORD_UNCONFIRMED} {DISPLAY_MISMATCH} ({exc})") from exc
    if not _same_record(count, items, shown_count, shown):
        raise ToolError(f"{RECORD_UNCONFIRMED} {DISPLAY_MISMATCH}")
    return count, items, shown


def _same_record(count: int, items: list[dict[str, str]], shown_count: int, shown: list[dict[str, str]]) -> bool:
    """Same number of items, and the first MAX_FORWARDED_ITEMS equal in every compared value."""

    if count != shown_count or len(items) != len(shown):
        return False
    for a, b in zip(items, shown):
        if any(a.get(f, "") != b.get(f, "") for f in _COMPARED_FIELDS):
            return False
        if a.get("kind") in _OPENABLE_KINDS and any(a.get(f, "") != b.get(f, "") for f in _COMPARED_OPENABLE):
            return False
    return True


def _column_state(value: Any) -> tuple[str, Any]:
    """("empty"|"too_large"|"not_a_record"|"record", items or reason) for one stored column.

    The serialized value is size-checked before any conversion: `0x<hex>` (bytes) at most
    2 * RAW_XML_MAX_BYTES hex digits, text at most RAW_XML_MAX_BYTES characters. A zstd frame is decompressed
    by streaming up to RAW_XML_MAX_BYTES (`_bounded_zstd_status`); the result must be strict UTF-8.
    """

    if value is None or value == "":
        return "empty", None
    text = str(value)
    if text.startswith("0x"):
        hex_data, status = _hex_column_bytes(text)  # size-checked before any copy or conversion
        if status == "too_large":
            return "too_large", None
        if hex_data is None:
            return "not_a_record", "the stored message cannot be read."
        data = hex_data
    else:
        if len(text) > RAW_XML_MAX_BYTES:
            return "too_large", None
        data = text.encode("utf-8")
    if not data:
        return "empty", None
    if data.startswith(_ZSTD_MAGIC):
        data, status = _bounded_zstd_status(data)
        if status == "too_large":
            return "too_large", None
        if status != "ok":
            return "not_a_record", "the stored message cannot be read."
    if len(data) > RAW_XML_MAX_BYTES:
        return "too_large", None
    try:
        xml = data.decode("utf-8")
    except UnicodeDecodeError:
        return "not_a_record", "the stored message is not UTF-8 text."
    try:
        return "record", parse_record_document(record_from_message(xml), MAX_FORWARDED_ITEMS)
    except RecordError as exc:
        return "not_a_record", str(exc)


async def video_meta(context: ToolContext, username: str, message_id: str, account: Optional[str]) -> dict[str, int]:
    """Duration (seconds) and size (bytes) WeChat stored for a video message; {} when unknown.

    `message_id` must be the id the backend returned for that message (the raw
    route opens the database the id names).
    """

    if not _RAW_MESSAGE_ID_RE.match(str(message_id or "")):
        return {}
    check_message_in_chat(username, message_id)
    try:
        data = await context.api.get("/api/chat/messages/raw", {"account": account, "username": username, "message_id": message_id})
    except InternalApiError:
        return {}
    row = dict(data.get("row") or {})
    xml = _raw_xml(row.get("message_content")) or _raw_xml(row.get("compress_content"))
    meta: dict[str, int] = {}
    for key, attr in (("seconds", "playlength"), ("bytes", "length")):
        match = re.search(rf'\b{attr}\s*=\s*"(\d+)"', xml)
        if match and int(match.group(1)) > 0:
            meta[key] = int(match.group(1))
    return meta


def describe_video(meta: dict[str, Any]) -> str:
    seconds = _int(meta.get("seconds"))
    parts = []
    if seconds:
        parts.append(f"{seconds // 60}:{seconds % 60:02d} long")
    size = human_size(meta.get("bytes"))
    if size:
        parts.append(size)
    return ", ".join(parts)
