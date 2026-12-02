"""Semantic (meaning-based) search over chat history, backed by the local index."""

from __future__ import annotations

from typing import Any, Optional

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolResult, message_ref, tool
from ..resolve import account_arg, resolve_chat, resolve_member
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, clip_text, int_arg

_API = "/api/semantic-search"


def _time_range(first: Any, last: Any) -> str:
    start, end = format_ts(first), format_ts(last)
    if not end or end == start:
        return start
    return f"{start} → {end[11:] if end[:10] == start[:10] else end}"


async def _setup_instruction(context: ToolContext, account: Optional[str]) -> str:
    status = await context.api.get(f"{_API}/status", {"account": account})
    model = status.get("model") or {}
    index = status.get("index") or {}
    build = status.get("build") or {}
    if not model.get("downloaded"):
        return (
            "Semantic search is not set up: the local embedding model is not downloaded. Ask the user to "
            f"download it (POST {_API}/model/download; it runs on this computer, no chat text leaves it) and "
            f"then build the index (POST {_API}/build). Meanwhile use wechat_search_messages (keywords)."
        )
    if build.get("status") == "building":
        done = build.get("chatsDone") or 0
        total = build.get("chatsToIndex") or build.get("chatsTotal") or 0
        eta = build.get("etaSeconds")
        eta_text = f", about {max(1, int(eta) // 60)} min left" if isinstance(eta, (int, float)) else ""
        return (
            f"The semantic index is being built ({done}/{total} chats{eta_text}) and has nothing searchable yet. "
            "Retry later; meanwhile use wechat_search_messages (keywords)."
        )
    if index.get("exists") and not index.get("modelMatches", True):
        reason = (model.get("selection") or {}).get("reason") or ""
        return (
            f"The semantic index was built with model {index.get('modelKey') or 'unknown'}, but the active model is "
            f"{model.get('key') or 'unknown'}{f' ({reason})' if reason else ''}. Rebuild the index "
            f"(POST {_API}/build?rebuild=true), or install the runtime of the model that built it. "
            "Meanwhile use wechat_search_messages (keywords)."
        )
    return (
        f"The semantic index has not been built for this account. Ask the user to build it (POST {_API}/build); "
        "meanwhile use wechat_search_messages (keywords)."
    )


@tool(
    name="wechat_semantic_search",
    title="Search chat history by meaning",
    description=(
        "Find past conversations by what they were about when the exact words are unknown "
        "(e.g. 'when we talked about moving house', 'someone recommended a dentist'). Searches "
        "conversation excerpts (consecutive messages of one chat) in a local embedding index; hybrid "
        "mode also ranks keyword matches so exact names and numbers still hit. Each result shows the "
        "chat, time range, the excerpt and a citation tag; pass a tag to wechat_get_message_context to "
        "read around it. Use wechat_search_messages instead when you know exact words."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What the conversation was about, in any language."},
            "keywords": {
                "type": "string",
                "description": "Optional exact names/numbers for the keyword half (space-separated, all must "
                "appear in one message). Defaults to `query`.",
            },
            "chat": {"type": "string", "description": "Limit to this contact or group (name, remark or username)."},
            "sender": {"type": "string", "description": "Only excerpts with messages from this person."},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "period": {"type": "string", "description": "Shortcut for since+until, e.g. last_week, this_month, 2026-11."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 8},
            "mode": {"type": "string", "enum": ["hybrid", "semantic"], "default": "hybrid"},
            "account": ACCOUNT_PROP,
        },
        "required": ["query"],
    },
    category="search",
)
async def semantic_search(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    query = str(arguments.get("query") or "").strip()
    if not query:
        raise ToolError("Missing `query`.")
    limit = int_arg(arguments, "limit", 8, 1, 30)
    since, until = resolve_range(arguments)
    chat = await resolve_chat(context, arguments.get("chat"), account=account) if arguments.get("chat") else None
    sender = None
    if arguments.get("sender"):
        sender = await resolve_member(context, arguments.get("sender"), account=account, group=chat)
    params = {
        "q": query,
        "account": account,
        "k": limit,
        "usernames": chat.username if chat else None,
        "sender": sender.username if sender else None,
        "start_time": since,
        "end_time": until,
        "mode": "semantic" if arguments.get("mode") == "semantic" else "hybrid",
        "keywords": arguments.get("keywords"),
    }
    try:
        data = await context.api.get(f"{_API}/query", params)
    except InternalApiError as exc:
        if exc.status_code == 409:
            return ToolResult(text=await _setup_instruction(context, account), is_error=True)
        raise

    results = list(data.get("results") or [])
    keyword = dict(data.get("keyword") or {})
    structured = {"query": query, "results": results, "keyword": keyword, "index": data.get("index")}
    if not results:
        return ToolResult(
            text="No matching conversation excerpts. Try other wording, fewer filters, or wechat_search_messages.",
            structured=structured,
        )

    how = "meaning + keyword" if keyword.get("used") else "meaning"
    scope = f" in {chat.describe()}" if chat else ""
    who = f" with {sender.name}" if sender else ""
    blocks = [f"Semantic search {query!r}{scope}{who}: {len(results)} excerpts, ranked by {how} ({local_tz_label()})"]
    for i, item in enumerate(results, start=1):
        username = str(item.get("username") or "")
        kind = "group" if item.get("isGroup") else "direct"
        head = (
            f"[{i}] {item.get('chatName') or username} ({kind}, username={username}) "
            f"{_time_range(item.get('firstTime'), item.get('lastTime'))}, {item.get('messageCount')} msgs"
        )
        lines = [f"  {line}" for line in item.get("snippet") or []]
        if item.get("snippetTruncated"):
            lines.append("  …")
        cite = str(item.get("citationMessageId") or item.get("firstMessageId") or "")
        lines.append(f"  cite: {message_ref(username, cite)}")
        blocks.append("\n".join([head, *lines]))
    return ToolResult(text=clip_text("\n\n".join(blocks)), structured=structured)
