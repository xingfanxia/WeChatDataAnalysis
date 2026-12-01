"""Full-text message search over the local search index."""

from __future__ import annotations

from typing import Any, Optional

from ..registry import ToolContext, ToolError, ToolResult, tool
from ..render import compact_item, message_line, render_content
from ..resolve import account_arg, resolve_chat, resolve_member
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, bool_arg, clip_text, int_arg
from .messages import RENDER_TYPES, normalize_types


RECENT_SCAN_LIMIT = 3000


def _index_built_at(index: dict[str, Any]) -> int:
    try:
        return int((index.get("meta") or {}).get("built_at") or 0)
    except (TypeError, ValueError):
        return 0


def _index_stale(index: dict[str, Any]) -> bool:
    return index.get("upToDate") is False or index.get("staleForSourceData") is True


async def _scan_recent(context: ToolContext, *, account, chat, query: str, newer_than: int, since, until,
                       sender: Optional[str], types) -> list[dict[str, Any]]:
    """Substring-scan one chat's messages newer than the index (newest first)."""

    tokens = [t.lower() for t in query.split() if t]
    found: list[dict[str, Any]] = []
    offset = 0
    while offset < RECENT_SCAN_LIMIT:
        data = await context.api.get(
            "/api/chat/messages",
            {"account": account, "username": chat.username, "limit": 200, "offset": offset, "order": "desc"},
        )
        page = list(data.get("messages") or [])
        stop = False
        for m in page:
            ts = int(m.get("createTime") or 0)
            if ts <= newer_than or (since is not None and ts < since):
                stop = True
                break
            if until is not None and ts > until:
                continue
            if sender and str(m.get("senderUsername") or "") != sender:
                continue
            if types and str(m.get("renderType") or "") not in types:
                continue
            haystack = " ".join(str(m.get(k) or "") for k in ("content", "title", "quoteContent", "from")).lower()
            haystack += " " + render_content(m).lower()
            if all(t in haystack for t in tokens):
                found.append({**m, "username": chat.username, "conversationName": chat.name})
        offset += len(page)
        if stop or not page or not data.get("hasMore"):
            break
    return found


def _index_note(index: dict[str, Any]) -> str:
    if not index:
        return ""
    meta = dict(index.get("meta") or {})
    built = format_ts(meta.get("built_at"))
    count = meta.get("message_count")
    stale = _index_stale(index)
    note = f"Index: {count or '?'} messages, built {built or 'unknown'}"
    if stale:
        note += "; newer messages may be missing (use wechat_get_messages for the latest days)"
    return note


@tool(
    name="wechat_search_messages",
    title="Search messages",
    description=(
        "Full-text search across all chats, or inside one `chat`, newest first. Optional filters: `sender` "
        "(name, remark or username), time range (`since`/`until`/`period`), message `types`, `kind` "
        "(group/direct). Each hit is one line with the chat name, time, sender, content and a citation tag; "
        "pass a tag to wechat_get_message_context to read the surrounding conversation. Matching is by "
        "words/characters (Chinese works); try synonyms or shorter keywords if nothing matches. The first "
        "search builds the index; if it is still building the tool says so — retry after a short wait."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Keywords to find in message text, link titles, file names."},
            "chat": {"type": "string", "description": "Limit to this contact or group (name, remark or username)."},
            "sender": {"type": "string", "description": "Only messages sent by this person."},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "period": {"type": "string", "description": "Shortcut for since+until, e.g. last_week, this_month, 2026-11."},
            "types": {"type": "array", "items": {"type": "string", "enum": RENDER_TYPES}},
            "kind": {"type": "string", "enum": ["any", "group", "direct"], "default": "any"},
            "include_official": {"type": "boolean", "default": False},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
        "required": ["query"],
    },
)
async def search_messages(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    query = str(arguments.get("query") or "").strip()
    if not query:
        raise ToolError("Missing `query`.")
    limit = int_arg(arguments, "limit", 30, 1, 100)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    since, until = resolve_range(arguments)
    types = normalize_types(arguments.get("types"))
    chat = None
    if arguments.get("chat"):
        chat = await resolve_chat(context, arguments.get("chat"), account=account)
    sender = None
    if arguments.get("sender"):
        sender = await resolve_member(context, arguments.get("sender"), account=account, group=chat)
    kind = str(arguments.get("kind") or "any")
    params = {
        "account": account,
        "q": query,
        "username": chat.username if chat else None,
        "sender": sender.username if sender else None,
        "session_type": {"group": "group", "direct": "single"}.get(kind),
        "start_time": since,
        "end_time": until,
        "render_types": ",".join(sorted(types)) if types else None,
        "include_official": bool_arg(arguments, "include_official", False),
        "limit": limit,
        "offset": offset,
    }
    data = await context.api.get("/api/chat/search", params)
    status = str(data.get("status") or "")
    index = dict(data.get("index") or {})
    if status == "index_building":
        build = dict(index.get("build") or {})
        progress = ""
        done, total = build.get("completedConversations"), build.get("totalConversations")
        if total:
            progress = f" ({done or 0}/{total} conversations, {build.get('indexedMessages') or 0} messages so far)"
        return ToolResult(
            text=(
                f"The search index is being built{progress}; no results yet. Retry this search in a minute. "
                "Meanwhile wechat_get_messages can read a known chat directly."
            ),
            structured={"status": "index_building", "index": index},
        )
    if status == "index_error":
        return ToolResult(
            text=f"The search index failed to build: {data.get('message') or 'unknown error'}.",
            structured={"status": "index_error"},
            is_error=True,
        )

    hits = list(data.get("hits") or [])
    total = data.get("total")
    recent: list[dict[str, Any]] = []
    built_at = _index_built_at(index)
    if chat is not None and offset == 0 and _index_stale(index) and built_at:
        recent = await _scan_recent(
            context, account=account, chat=chat, query=query, newer_than=built_at, since=since, until=until,
            sender=sender.username if sender else None, types=types,
        )
        seen = {str(h.get("id")) for h in hits}
        recent = [m for m in recent if str(m.get("id")) not in seen][:limit]
    more = bool(data.get("hasMore"))
    scope = f" in {chat.describe()}" if chat else ""
    who = f" from {sender.name}" if sender else ""
    header = (
        f"Search {query!r}{scope}{who}: {total if total is not None else len(hits)}"
        f"{'' if data.get('totalExact', True) else '+'} hits, showing {offset + 1 if hits else 0}-{offset + len(hits)}"
        f" ({local_tz_label()})"
    )
    lines = [header]
    if recent:
        lines.append(f"{len(recent)} newer matches found by scanning messages after the index was built:")
        for m in recent:
            lines.append(message_line(m, chat.username, chat_name=chat.name))
        lines.append("Indexed matches:")
    for h in hits:
        session = str(h.get("username") or "")
        name = str(h.get("conversationName") or session)
        lines.append(message_line(h, session, chat_name=name, show_chat=chat is None))
    if not hits and not recent:
        lines.append("(no matches)")
    if more:
        lines.append(f"(more: call again with offset={offset + len(hits)})")
    note = _index_note(index)
    if note:
        lines.append(note)
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "query": query,
            "total": total,
            "has_more": more,
            "next_offset": offset + len(hits) if more else None,
            "hits": [compact_item(h, drop={"db", "table"}) for h in recent + hits],
            "recent_scan_hits": len(recent),
        },
    )
