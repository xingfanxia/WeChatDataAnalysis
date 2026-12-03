"""Favorites, payments, official accounts, other WeChat records and the annual summary."""

from __future__ import annotations

from typing import Any

from ..registry import ToolContext, ToolError, ToolResult, tool
from ..render import compact_item, human_size, one_line
from ..resolve import account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts, resolve_range
from ._util import ACCOUNT_PROP, clip_text, int_arg


def _name(contact: Any) -> str:
    if isinstance(contact, dict):
        return one_line(contact.get("displayName") or contact.get("name") or contact.get("username") or "", 40)
    return ""


# Favorites attachments wechat_get_favorite_attachment can open.
_ATTACHMENT_KINDS = {"image": "picture", "video": "video", "emoji": "sticker", "file": "file"}


def _page_footer(lines: list[str], *, has_more: bool, offset: int, count: int) -> None:
    if has_more:
        lines.append(f"(more: call again with offset={offset + count})")


@tool(
    name="wechat_list_favorites",
    title="Favorites (收藏)",
    description=(
        "Items saved to WeChat Favorites, newest first: type, time, source chat/person, title, text, numbered "
        "attachments (#1, #2, ... with names and links) and each favorite's id. Filter with `query` (matches "
        "title, text, source). Paging: `offset`. Open a picture or file with wechat_get_favorite_attachment."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_favorites(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = int_arg(arguments, "limit", 20, 1, 100)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    data = await context.api.get(
        "/api/favorites",
        {"account": account_arg(context, arguments), "q": arguments.get("query"), "limit": limit, "offset": offset, "source": "decrypted"},
    )
    items = list(data.get("items") or [])
    lines = [f"Favorites: {data.get('total')} matching, showing {offset + 1 if items else 0}-{offset + len(items)}"]
    viewable = False
    for item in items:
        source = _name(item.get("sourceContact")) or _name(item.get("conversationContact"))
        title = one_line(item.get("title") or "", 160)
        text = one_line(" ".join(str(t) for t in (item.get("textBlocks") or [])) or item.get("summary") or "", 600)
        attachments = []
        all_attachments = [a for a in (item.get("attachments") or []) if isinstance(a, dict)]
        for number, a in enumerate(all_attachments[:10], start=1):
            kind = str(a.get("renderType") or "")
            kind_label = _ATTACHMENT_KINDS.get(kind) or one_line(a.get("typeLabel") or kind or "item", 20)
            a_title = one_line(a.get("title") or "", 80)
            size = human_size(a.get("fullSize")) if kind == "file" else ""
            label = f"#{number} {kind_label}" + (f": {a_title}" if a_title and a_title != kind_label else "") + (f" ({size})" if size else "")
            url = str(a.get("url") or "")
            attachments.append(f"{label} <{url[:200]}>" if url else label)
            viewable = viewable or kind in _ATTACHMENT_KINDS
        if len(all_attachments) > 10:
            attachments.append(f"…{len(all_attachments) - 10} more")
        parts = [f"- {item.get('updateTimeText') or format_ts(item.get('updateTime'))} [{item.get('typeLabel') or item.get('type')}]"]
        if source:
            parts.append(f"from {source}:")
        if title:
            parts.append(title)
        if text and text != title:
            parts.append(f"— {text}")
        if attachments:
            parts.append(f"[{'; '.join(a for a in attachments if a)}]")
        parts.append(f"(favorite id {item.get('localId')})")
        lines.append(" ".join(parts))
    _page_footer(lines, has_more=bool(data.get("hasMore")), offset=offset, count=len(items))
    if viewable:
        lines.append("(open a picture, video cover, sticker or file: wechat_get_favorite_attachment with the favorite id and its #)")
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "total": data.get("total"),
            "has_more": bool(data.get("hasMore")),
            "items": [compact_item(i, drop={"displayItems", "sourceContact", "senderContact", "conversationContact"}) for i in items],
        },
    )


@tool(
    name="wechat_list_payments",
    title="Transfers and red packets",
    description=(
        "Transfers (转账) and red packets (红包) found in chats, newest first: time, chat, payer → receiver, "
        "amount, memo and status (pending/received/returned/expired). Filter by `kind`, `status`, `query`, "
        "`chat`, or time range. Set `kind`='wechat_pay' for WeChat Pay merchant notifications instead."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["all", "transfer", "redpacket", "wechat_pay"], "default": "all"},
            "status": {"type": "string", "enum": ["all", "pending", "received", "returned", "expired", "unknown"], "default": "all"},
            "query": {"type": "string", "description": "Matches names, memo, amount."},
            "chat": {"type": "string", "description": "Only this contact or group."},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_payments(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 100)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    since, until = resolve_range(arguments)
    kind = str(arguments.get("kind") or "all")
    if kind == "wechat_pay":
        data = await context.api.get("/api/biz/pay_records", {"account": account, "limit": limit, "offset": offset})
        items = list(data.get("data") or [])
        lines = ["WeChat Pay notifications:"]
        for r in items:
            lines.append(
                f"- {r.get('formatted_time') or format_ts(r.get('create_time'))} {one_line(r.get('merchant_name') or '', 40)}: "
                f"{one_line(r.get('title') or '', 80)} — {one_line(r.get('description') or '', 200)}"
            )
        _page_footer(lines, has_more=bool(data.get("hasMore")), offset=offset, count=len(items))
        return ToolResult(text=clip_text("\n".join(lines)), structured={"items": [compact_item(i) for i in items], "has_more": bool(data.get("hasMore"))})

    chat = await resolve_chat(context, arguments.get("chat"), account=account) if arguments.get("chat") else None
    filtering = bool(chat or since or until)
    fetch_limit = 500 if filtering else limit
    data = await context.api.get(
        "/api/general/payments",
        {
            "account": account,
            "q": arguments.get("query"),
            "kind": kind,
            "status": arguments.get("status") or "all",
            "limit": fetch_limit,
            "offset": 0 if filtering else offset,
        },
    )
    items = list(data.get("items") or [])
    if filtering:
        def keep(i: dict[str, Any]) -> bool:
            ts = int(i.get("messageCreateTime") or i.get("sortTime") or 0)
            if since is not None and ts < since:
                return False
            if until is not None and ts > until:
                return False
            return not chat or (i.get("sessionContact") or {}).get("username") == chat.username
        items = [i for i in items if keep(i)]
        has_more = len(items) > offset + limit or bool(data.get("hasMore"))
        items = items[offset : offset + limit]
    else:
        has_more = bool(data.get("hasMore"))
    stats = dict(data.get("stats") or {})
    lines = [f"Transfers: {stats.get('transferCount', '?')}, red packets: {stats.get('redPacketCount', '?')} in total; showing {len(items)}"]
    for i in items:
        when = i.get("messageCreateTimeText") or format_ts(i.get("sortTime"))
        payer, receiver = _name(i.get("payerContact")), _name(i.get("receiverContact"))
        flow = f"{payer or '?'} → {receiver or '?'}" if (payer or receiver) else ""
        memo = one_line(i.get("transferMemo") or "", 80)
        status = i.get("transferState") or i.get("transferStatus") or ""
        lines.append(
            f"- {when} [{i.get('kind')}] in {_name(i.get('sessionContact')) or i.get('sessionName') or '?'}: {flow} "
            f"{i.get('amountText') or i.get('amount') or ''} {status}{f' memo: {memo}' if memo else ''}".rstrip()
        )
    _page_footer(lines, has_more=has_more, offset=offset, count=len(items))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "stats": stats,
            "has_more": has_more,
            "items": [compact_item(i, drop={"initialMessage", "statusMessage", "nativeUrl", "payerContact", "receiverContact", "sessionContact"}) for i in items],
        },
    )


@tool(
    name="wechat_list_official_accounts",
    title="Official accounts (公众号/服务号)",
    description="Official and service accounts with stored messages, most recent first. Filter with `query`.",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_official_accounts(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = int_arg(arguments, "limit", 50, 1, 200)
    data = await context.api.get("/api/biz/list", {"account": account_arg(context, arguments)})
    items = sorted(list(data.get("data") or []), key=lambda x: -int(x.get("last_time") or 0))
    query = str(arguments.get("query") or "").strip().lower()
    if query:
        items = [i for i in items if query in str(i.get("name") or "").lower() or query in str(i.get("username") or "").lower()]
    items = items[:limit]
    lines = [f"- {one_line(i.get('name') or i.get('username'), 40)} (username={i.get('username')}) last {i.get('formatted_last_time') or ''}" for i in items]
    return ToolResult(text="\n".join(lines) or "No official accounts found.", structured={"accounts": [compact_item(i) for i in items]})


@tool(
    name="wechat_get_official_account_messages",
    title="Articles from an official account",
    description="Articles/messages pushed by one official or service account, newest first: time, titles, summaries and links.",
    input_schema={
        "type": "object",
        "properties": {
            "official_account": {"type": "string", "description": "Name or username (gh_...)."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
        "required": ["official_account"],
    },
)
async def get_official_account_messages(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 10, 1, 50)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    value = str(arguments.get("official_account") or "").strip()
    username = value
    if not value.startswith("gh_"):
        listing = (await context.api.get("/api/biz/list", {"account": account})).get("data") or []
        hits = [i for i in listing if value.lower() in str(i.get("name") or "").lower()]
        exact = [i for i in hits if str(i.get("name") or "").lower() == value.lower()]
        pick = exact or hits
        if not pick:
            raise ToolError(f"No official account matches {value!r}; see wechat_list_official_accounts.")
        if len(pick) > 1 and not exact:
            names = "\n".join(f"- {i.get('name')} (username={i.get('username')})" for i in pick[:8])
            raise ToolError(f"{value!r} is ambiguous:\n{names}")
        username = str(pick[0].get("username"))
    data = await context.api.get("/api/biz/messages", {"account": account, "username": username, "limit": limit, "offset": offset})
    items = list(data.get("data") or [])
    lines = [f"Official account {username}:"]
    for item in items:
        when = format_ts(item.get("create_time"))
        articles = list(item.get("content_list") or []) or [item]
        for a in articles[:8]:
            summary = one_line(a.get("summary") or a.get("des") or "", 200)
            lines.append(f"- {when} {one_line(a.get('title') or '', 160)}{' — ' + summary if summary else ''} <{str(a.get('url') or '')[:300]}>")
    # Advance by the rows the route consumed (`scanned`), not the articles shown: rows it cannot parse show nothing.
    _page_footer(lines, has_more=bool(data.get("hasMore")), offset=offset, count=int(data.get("scanned") or len(items)))
    return ToolResult(text=clip_text("\n".join(lines)), structured={"username": username, "items": [compact_item(i, drop={"cover"}) for i in items], "has_more": bool(data.get("hasMore"))})


_RECORD_KINDS = {
    "friend_requests": "/api/general/friend-verifications",
    "mini_programs": "/api/general/mini-programs",
    "channels": "/api/general/finder",
    "revoked": "/api/general/revokes",
    "search_history": "/api/general/search-records",
}


def _record_line(kind: str, i: dict[str, Any]) -> str:
    if kind == "friend_requests":
        direction = "sent to" if i.get("isSender") else "from"
        return f"- {i.get('timeText')} request {direction} {_name(i.get('contact')) or i.get('userName')}: {one_line(i.get('content') or '', 200)} [{i.get('verificationState') or ''}]"
    if kind == "mini_programs":
        titles = ", ".join(str(t) for t in (i.get("titles") or [])[:3])
        return f"- {titles or i.get('userName')} (appId={i.get('appId') or '?'}) last used {i.get('lastUpdateText') or ''}"
    if kind == "channels":
        info = dict(i.get("liveInfo") or {})
        return f"- [{i.get('kind')}] {_name(i.get('contact')) or info.get('nickname') or '?'}: {one_line(i.get('description') or info.get('desc') or '', 200)}"
    if kind == "revoked":
        msg = dict(i.get("message") or {})
        return (
            f"- {i.get('msgCreateTimeText') or ''} in {_name(i.get('sessionContact')) or i.get('sessionName')}: "
            f"[{i.get('recordTypeLabel') or i.get('recordType')}] {one_line(msg.get('content') or '', 300)}"
        )
    if kind == "search_history":
        return f"- {i.get('timeText')} searched {one_line(i.get('keyword') or '', 80)!r} → {_name(i.get('contact'))}"
    return f"- {one_line(str(i), 200)}"


@tool(
    name="wechat_list_records",
    title="Other WeChat records",
    description=(
        "Other records from WeChat's general database: `friend_requests` (friend verification messages), "
        "`mini_programs` (mini programs used), `channels` (Channels/live cache), `revoked` (recalled messages "
        "that were cached), `search_history` (searches typed in WeChat). Filter with `query`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": sorted(_RECORD_KINDS)},
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
        "required": ["kind"],
    },
)
async def list_records(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    kind = str(arguments.get("kind") or "")
    path = _RECORD_KINDS.get(kind)
    if not path:
        raise ToolError(f"Unknown kind {kind!r}. Use one of: {', '.join(sorted(_RECORD_KINDS))}.")
    limit = int_arg(arguments, "limit", 30, 1, 100)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    params: dict[str, Any] = {"account": account_arg(context, arguments), "limit": limit}
    if kind != "search_history":
        params.update({"q": arguments.get("query"), "offset": offset})
    data = await context.api.get(path, params)
    items = list(data.get("items") or [])
    if kind == "search_history" and arguments.get("query"):
        q = str(arguments["query"]).lower()
        items = [i for i in items if q in str(i.get("keyword") or "").lower()]
    lines = [f"{kind}: {data.get('total', len(items))} total, showing {len(items)}"] + [_record_line(kind, i) for i in items]
    _page_footer(lines, has_more=bool(data.get("hasMore")), offset=offset, count=len(items))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={"kind": kind, "items": [compact_item(i, drop={"ticket", "encryptUserName", "brandIconUrl", "liveInfo"}) for i in items], "has_more": bool(data.get("hasMore"))},
    )


@tool(
    name="wechat_annual_summary",
    title="Annual chat summary (年度总结)",
    description=(
        "Year-in-review statistics computed from all chats: total messages, active days, most active hour and "
        "weekday, top contact and group, busiest day, and the other summary cards. `year` defaults to the current year."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "year": {"type": "integer", "minimum": 2011, "maximum": 2100},
            "account": ACCOUNT_PROP,
        },
    },
)
async def annual_summary(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    year = arguments.get("year")
    meta = await context.api.get("/api/wrapped/annual/meta", {"account": account, "year": year})
    cards = list(meta.get("cards") or [])
    lines = [f"Annual summary {meta.get('year')} (years available: {', '.join(str(y) for y in meta.get('availableYears') or [])})"]
    structured_cards = []
    for card in cards[:12]:
        detail = await context.api.get(f"/api/wrapped/annual/cards/{int(card.get('id') or 0)}", {"account": account, "year": meta.get("year")})
        data = dict(detail.get("data") or {})
        scalars = {k: v for k, v in data.items() if isinstance(v, (int, float, str)) and k != "year" and len(str(v)) < 200}
        nested = {}
        for key in ("topContact", "topGroup", "peakDay", "topKind"):
            if isinstance(data.get(key), dict):
                nested[key] = {k: v for k, v in data[key].items() if k not in {"avatarUrl", "maskedName"} and not isinstance(v, (dict, list))}
        lines.append(f"## {detail.get('title') or card.get('title')}")
        if detail.get("narrative"):
            lines.append(one_line(detail.get("narrative"), 400))
        if scalars:
            lines.append(", ".join(f"{k}={v}" for k, v in scalars.items()))
        for key, value in nested.items():
            lines.append(f"{key}: " + ", ".join(f"{k}={v}" for k, v in value.items()))
        structured_cards.append({"id": card.get("id"), "title": detail.get("title"), "stats": scalars, **nested})
    return ToolResult(text=clip_text("\n".join(lines)), structured={"year": meta.get("year"), "cards": structured_cards})
