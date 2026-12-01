"""Activity statistics and a data overview."""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Any

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolResult, tool
from ..resolve import account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts, resolve_range
from ._util import ACCOUNT_PROP, clip_text
from .messages import _first_message_ts, _month_counts, _month_seq

MAX_STATS_DAYS = 3 * 366


@tool(
    name="wechat_chat_stats",
    title="Chat activity by day",
    description=(
        "Message counts per day for one conversation over a time range (default: the last 30 days): total, "
        "active days, busiest days, and a per-day (≤62 days) or per-month listing. Also reports when the "
        "conversation's first stored message was sent. Useful to decide which days to read."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat": {"type": "string", "description": "Contact or group: name, remark, WeChat ID or username."},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "period": {"type": "string", "description": "Shortcut, e.g. this_month, last_month, 2026, last_30_days."},
            "account": ACCOUNT_PROP,
        },
        "required": ["chat"],
    },
)
async def chat_stats(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    chat = await resolve_chat(context, arguments.get("chat"), account=account)
    since, until = resolve_range(arguments)
    now = int(time.time())
    until = until if until is not None else now
    since = since if since is not None else until - 30 * 86400
    start_day, end_day = date.fromtimestamp(max(0, since)), date.fromtimestamp(max(0, until))
    if (end_day - start_day).days > MAX_STATS_DAYS:
        start_day = end_day - timedelta(days=MAX_STATS_DAYS)
    lo, hi = start_day.isoformat(), end_day.isoformat()
    counts: dict[str, int] = {}
    for year, month in _month_seq(start_day, end_day, forward=True):
        for day, count in (await _month_counts(context, chat.username, account, year, month)).items():
            if lo <= day <= hi and count:
                counts[day] = count
    total = sum(counts.values())
    first_ts = await _first_message_ts(context, chat.username, account)
    span_days = (end_day - start_day).days + 1
    lines = [
        f"Chat: {chat.describe()}",
        f"Range: {lo} → {hi} ({span_days} days): {total} messages on {len(counts)} active days"
        + (f", avg {total / max(1, len(counts)):.0f} per active day" if counts else ""),
    ]
    if first_ts:
        lines.append(f"First stored message: {format_ts(first_ts)}")
    if counts:
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        lines.append("Busiest days: " + ", ".join(f"{d} ({c})" for d, c in top))
        if span_days <= 62:
            lines.append("Per day: " + ", ".join(f"{d[5:]}={c}" for d, c in sorted(counts.items())))
        else:
            months: dict[str, int] = {}
            for d, c in counts.items():
                months[d[:7]] = months.get(d[:7], 0) + c
            lines.append("Per month: " + ", ".join(f"{m}={c}" for m, c in sorted(months.items())))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "chat": chat.to_dict(),
            "since": lo,
            "until": hi,
            "total": total,
            "active_days": len(counts),
            "daily_counts": dict(sorted(counts.items())),
            "first_message": format_ts(first_ts, seconds=True) if first_ts else None,
        },
    )


async def _optional(context: ToolContext, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    try:
        return await context.api.get(path, params or {})
    except InternalApiError:
        return None


@tool(
    name="wechat_overview",
    title="Data overview",
    description=(
        "Overview of what this WeChat archive holds: accounts, number of conversations and contacts by kind, "
        "search index state, moments authors, favorites, transfers/red packets, and data freshness (sync "
        "status). Call it first when you need to know what is available."
    ),
    input_schema={"type": "object", "properties": {"account": ACCOUNT_PROP}},
)
async def overview(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    lines: list[str] = []
    structured: dict[str, Any] = {}

    accounts = await _optional(context, "/api/chat/accounts") or {}
    infos = list(accounts.get("accountInfos") or [])
    structured["accounts"] = [
        {"account": i.get("account"), "keysReady": i.get("keysReady"), "databases": i.get("database_count")} for i in infos
    ]
    default_account = account or accounts.get("default_account")
    lines.append(f"Accounts: {len(infos)} (default: {accounts.get('default_account') or '?'})")

    sessions = await _optional(context, "/api/chat/sessions", {"account": account, "limit": 5000, "preview": "none", "include_official": True}) or {}
    items = list(sessions.get("sessions") or [])
    groups = sum(1 for s in items if s.get("isGroup"))
    total = max(len(items), int(sessions.get("total") or 0))
    lines.append(f"Conversations: {total} ({groups} groups among the {len(items)} most recent)")
    structured["conversations"] = {"total": total, "groups_in_recent": groups, "recent_listed": len(items)}

    contacts = await _optional(context, "/api/chat/contacts", {"account": account}) or {}
    counts = dict(contacts.get("counts") or {})
    if counts:
        lines.append(
            f"Contacts: {counts.get('friends', 0)} friends, {counts.get('groups', 0)} groups, "
            f"{counts.get('officials', 0)} official accounts"
        )
        structured["contacts"] = {k: counts.get(k) for k in ("friends", "groups", "officials", "formerFriends", "blocked")}

    index = await _optional(context, "/api/chat/search-index/status", {"account": account}) or {}
    idx = dict(index.get("index") or {})
    meta = dict(idx.get("meta") or {})
    state = "ready" if idx.get("ready") else ("building" if (idx.get("build") or {}).get("status") == "building" else "not built")
    lines.append(
        f"Search index: {state}, {meta.get('message_count') or 0} messages, built {format_ts(meta.get('built_at')) or 'never'}"
        + ("" if idx.get("upToDate", True) else " (older than the newest messages)")
    )
    structured["search_index"] = {"state": state, "messages": meta.get("message_count"), "up_to_date": idx.get("upToDate")}

    sns = await _optional(context, "/api/sns/users", {"account": account, "limit": 5000}) or {}
    authors = list(sns.get("items") or [])
    posts = sum(int(a.get("postCount") or 0) for a in authors)
    lines.append(f"Moments: {posts} posts by {len(authors)} people")
    structured["moments"] = {"posts": posts, "authors": len(authors)}

    fav = await _optional(context, "/api/favorites", {"account": account, "limit": 1, "source": "decrypted"}) or {}
    if fav:
        lines.append(f"Favorites: {fav.get('databaseTotal') or fav.get('total') or 0}")
        structured["favorites"] = fav.get("databaseTotal") or fav.get("total")

    pay = await _optional(context, "/api/general/payments", {"account": account, "limit": 1}) or {}
    stats = dict(pay.get("stats") or {})
    if stats:
        lines.append(f"Transfers: {stats.get('transferCount', 0)}, red packets: {stats.get('redPacketCount', 0)}")
        structured["payments"] = stats

    sync = await _optional(context, "/api/standalone-sync/status", {"account": account})
    if sync:
        last = sync.get("lastSyncAt") or sync.get("lastRunAt") or sync.get("last_sync_at")
        lines.append(f"Sync: {sync.get('state') or sync.get('status') or 'unknown'}" + (f", last {format_ts(last)}" if last else ""))
        structured["sync"] = {k: v for k, v in sync.items() if isinstance(v, (str, int, float, bool)) or v is None}
    structured["account"] = default_account
    return ToolResult(text=clip_text("\n".join(lines)), structured=structured)
