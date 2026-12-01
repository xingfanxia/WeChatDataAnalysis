"""Contact and group insights: triage, rankings, changes, calls, Moments interactions.

Backed by `/api/insights/*` (per-account activity index, see docs/fork/insights.md).
All tools only read local data. The first call on an account may wait while
the index is built (about half a minute).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolResult, tool
from ..render import one_line
from ..resolve import account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts
from ._util import ACCOUNT_PROP, clip_text, int_arg

_API = "/api/insights"
_WAIT_SECONDS = 40.0

_TYPE = {
    "friend": "friend", "enterprise_friend": "WeCom contact", "group": "group", "enterprise_group": "WeCom group",
    "former_friend": "former friend", "blocked": "blocked", "official": "official account",
}
_CHANGE = {
    "appeared": "appeared in contact list", "disappeared": "no longer in contact list (hint only: deleted, cancelled or trimmed)",
    "type": "type changed", "renamed": "renamed", "labels": "labels changed", "membership": "group membership changed",
}
_CALL_STATUS = ("answered", "answered_elsewhere", "cancelled", "declined", "missed", "busy", "other")
_PERIOD_HELP = "Shortcut such as last_30_days, this_month, last_month, this_year, 2025, 2026-11."
_PAGING = {
    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
    "offset": {"type": "integer", "minimum": 0, "default": 0},
}


async def _get(context: ToolContext, path: str, params: dict[str, Any]) -> dict[str, Any]:
    """GET an insights route; on first use wait (bounded) for the index build."""

    deadline = time.monotonic() + _WAIT_SECONDS
    while True:
        try:
            return await context.api.get(f"{_API}{path}", params)
        except InternalApiError as exc:
            if exc.status_code != 409:
                raise
        status = await context.api.get(f"{_API}/status", {"account": params.get("account"), "start": True})
        build = status.get("build") or {}
        if build.get("status") == "error":
            raise ToolError(f"Building the activity index failed: {build.get('error')}")
        if time.monotonic() >= deadline:
            done, total = build.get("done") or 0, build.get("total") or 0
            raise ToolError(
                f"The activity index is still being built ({build.get('phase') or 'starting'} {done}/{total}). Retry in a minute."
            )
        await asyncio.sleep(1.0)


def _day(ts: Any) -> str:
    return format_ts(ts)[:10]


def _ago(days: Any) -> str:
    if days is None:
        return "never"
    days = int(days)
    if days < 1:
        return "today"
    if days < 60:
        return f"{days}d ago"
    if days < 730:
        return f"{days // 30}mo ago"
    return f"{days / 365:.1f}y ago"


def _who(row: dict[str, Any]) -> str:
    extra = []
    if row.get("remark") and row.get("remark") != row.get("name"):
        extra.append(f"remark={one_line(row['remark'], 30)}")
    extra.append(f"username={row.get('username')}")
    return f"{one_line(row.get('name') or row.get('username'), 40)} ({', '.join(extra)})"


def _range_args(arguments: dict[str, Any]) -> dict[str, Any]:
    return {k: arguments.get(k) for k in ("since", "until", "period") if arguments.get(k) not in (None, "")}


def _footer(lines: list[str], *, total: int, offset: int, shown: int) -> None:
    if offset + shown < total:
        lines.append(f"(more: call again with offset={offset + shown}; {total} in total)")


def _compact(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: row.get(k) for k in keys if row.get(k) not in (None, "", [])}


def _plain(rows: Any) -> list[dict[str, Any]]:
    """Rows without presentation-only fields (avatar URLs)."""

    return [{k: v for k, v in dict(r).items() if k != "avatar"} for r in rows or []]


_PERSON_KEYS = ("username", "name", "remark", "type", "total", "sent", "received", "firstTs", "lastTs", "daysSinceLast", "commonGroups", "addTime", "source")


async def _label_id(context: ToolContext, account: Optional[str], value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    labels = (await _get(context, "/labels", {"account": account})).get("labels") or []
    hits = [l for l in labels if str(l.get("name") or "").lower() == text.lower()] or [l for l in labels if text.lower() in str(l.get("name") or "").lower()]
    if not hits:
        names = ", ".join(str(l.get("name")) for l in labels) or "none"
        raise ToolError(f"No label matches {text!r}. Labels: {names}.")
    return int(hits[0]["id"])


async def _source_scene(context: ToolContext, account: Optional[str], value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    sources = (await _get(context, "/labels", {"account": account})).get("sources") or []
    hits = [s for s in sources if s.get("scene") is not None and text in str(s.get("label") or "")]
    if not hits:
        names = ", ".join(f"{s.get('label')} (source={s.get('scene')})" for s in sources if s.get("scene") is not None)
        raise ToolError(f"No source matches {text!r}. Known sources: {names}.")
    return int(hits[0]["scene"])


@tool(
    name="wechat_filter_contacts",
    title="Filter and sort contacts by activity",
    description=(
        "List contacts that match activity and profile filters, from local data: not messaged for N days "
        "(`inactive_days`, includes never), never messaged (`never`), message count range, with or without a remark, "
        "by label or source of adding (e.g. '群聊', '名片', '扫一扫'), added-time range, groups in common. Sort by last "
        "message, message count, added time, groups in common or name. Each line: name, username, last message and how "
        "long ago, message counts (me/them), labels, added date and source. `kind`: friend (default), group, former "
        "(former friends), blocked, official, all. Use wechat_find_contacts to look up one person by name."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["friend", "group", "former", "blocked", "official", "all"], "default": "friend"},
            "query": {"type": "string", "description": "Only names/remarks/WeChat IDs containing this text."},
            "inactive_days": {"type": "integer", "minimum": 0, "description": "No message (either direction) in this many days, or never."},
            "active_within_days": {"type": "integer", "minimum": 0, "description": "Last message within this many days."},
            "never": {"type": "boolean", "description": "Only contacts with no messages at all."},
            "min_messages": {"type": "integer", "minimum": 0},
            "max_messages": {"type": "integer", "minimum": 0},
            "has_remark": {"type": "boolean", "description": "true: only with a remark; false: only without."},
            "label": {"type": "string", "description": "Label name or id (wechat_list_labels lists them)."},
            "no_label": {"type": "boolean", "description": "Only contacts without any label."},
            "source": {"type": "string", "description": "How they were added: source text (e.g. 群聊, 名片, 手机号, 扫一扫) or scene code."},
            "added_after": {"type": "string", "description": TIME_ARG_HELP},
            "added_before": {"type": "string", "description": TIME_ARG_HELP},
            "min_common_groups": {"type": "integer", "minimum": 0},
            "max_common_groups": {"type": "integer", "minimum": 0},
            "sort": {"type": "string", "enum": ["last", "messages", "sent", "received", "first", "added", "common", "days", "calls", "name"], "default": "last"},
            "order": {"type": "string", "enum": ["desc", "asc"], "default": "desc"},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def filter_contacts(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    params = {
        "account": account,
        "kind": arguments.get("kind") or "friend",
        "q": arguments.get("query"),
        "inactive_days": arguments.get("inactive_days"),
        "active_days": arguments.get("active_within_days"),
        "never": arguments.get("never"),
        "min_messages": arguments.get("min_messages"),
        "max_messages": arguments.get("max_messages"),
        "has_remark": arguments.get("has_remark"),
        "label": await _label_id(context, account, arguments.get("label")),
        "no_label": arguments.get("no_label"),
        "source": await _source_scene(context, account, arguments.get("source")),
        "added_after": arguments.get("added_after"),
        "added_before": arguments.get("added_before"),
        "min_common": arguments.get("min_common_groups"),
        "max_common": arguments.get("max_common_groups"),
        "sort": arguments.get("sort") or "last",
        "order": arguments.get("order") or "desc",
        "limit": limit,
        "offset": offset,
    }
    data = await _get(context, "/contacts", params)
    items = list(data.get("items") or [])
    total = int(data.get("total") or 0)
    lines = [f"{total} {params['kind']} contacts match; showing {offset + 1 if items else 0}-{offset + len(items)} (sort={params['sort']} {params['order']}). Counts exclude system notices."]
    for r in items:
        parts = [f"- {_who(r)}"]
        if r.get("type") not in ("friend", None) and params["kind"] in ("all", "former", "blocked"):
            parts.append(f"[{_TYPE.get(r['type'], r['type'])}]")
        parts.append(f"last msg {_day(r.get('lastTs')) or 'never'} ({_ago(r.get('daysSinceLast'))})")
        parts.append(f"{r.get('total', 0)} msgs (me {r.get('sent', 0)}/them {r.get('received', 0)})")
        if r.get("labels"):
            parts.append("labels: " + "/".join(str(l.get("name")) for l in r["labels"]))
        if r.get("addTime") or r.get("source"):
            source = str(r.get("source") or "").removeprefix("通过").removesuffix("添加")
            parts.append(f"added {_day(r.get('addTime')) or '?'}{' via ' + source if source else ''}")
        if r.get("commonGroups"):
            parts.append(f"{r['commonGroups']} common groups")
        lines.append("; ".join(parts))
    _footer(lines, total=total, offset=offset, shown=len(items))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={"total": total, "offset": offset, "items": [_compact(r, _PERSON_KEYS) for r in items]},
    )


@tool(
    name="wechat_rank_contacts",
    title="Most active contacts or groups in a period",
    description=(
        "Rank friends (or groups, or both) by number of messages exchanged in a period (default last 30 days), "
        "with the previous period of equal length for comparison: messages now vs before, rank change, and who "
        "dropped out of the top. Counts are per local day; system notices excluded."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["friend", "group", "all"], "default": "friend"},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def rank_contacts(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    data = await _get(
        context, "/ranking",
        {"account": account, "kind": arguments.get("kind") or "friend", **_range_args(arguments), "limit": limit, "offset": offset},
    )
    period, previous = data.get("period") or {}, data.get("previous") or {}
    lines = [
        f"Period {period.get('start')} → {period.get('end')} ({period.get('days')} days): {data.get('total')} active, "
        f"{data.get('periodMessages')} messages; previous {previous.get('start')} → {previous.get('end')}: {data.get('previousMessages')} messages."
    ]
    for r in data.get("items") or []:
        before = r.get("previousRank")
        move = "new" if before is None else ("=" if before == r["rank"] else f"{'↑' if before > r['rank'] else '↓'}{abs(before - r['rank'])} from #{before}")
        lines.append(
            f"#{r['rank']} {_who(r)}: {r['periodTotal']} msgs (me {r['periodSent']}/them {r['periodReceived']}), "
            f"before {r['previousTotal']} ({'+' if r['delta'] >= 0 else ''}{r['delta']}), {move}"
        )
    dropped = data.get("dropped") or []
    if dropped and offset == 0:
        lines.append(f"Dropped out of the top {max(limit, 10)} (previous rank → messages now): " + "; ".join(
            f"{one_line(d.get('name'), 30)} #{d.get('previousRank')} → {d.get('periodTotal')}" for d in dropped[:10]
        ))
    _footer(lines, total=int(data.get("total") or 0), offset=offset, shown=len(data.get("items") or []))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "period": period, "previous": previous, "total": data.get("total"),
            "items": [_compact(r, ("rank", "username", "name", "periodTotal", "periodSent", "previousTotal", "previousRank", "delta")) for r in data.get("items") or []],
            "dropped": [_compact(d, ("username", "name", "previousRank", "previousTotal", "periodTotal")) for d in dropped],
        },
    )


@tool(
    name="wechat_find_groups",
    title="Filter and sort group chats",
    description=(
        "List group chats with member count, total messages, my messages and share, last activity and when I last "
        "spoke. Filters: groups I never spoke in (`never_spoke`), I have been silent in for N days (`silent_days`), "
        "dead for N days (`dead_days`, no message from anyone), active within N days, member/message ranges, groups I "
        "own. Sort by last activity, members (biggest), messages, my messages or my share. Only groups I am still in "
        "unless `include_left` is true."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Only groups whose name contains this text."},
            "never_spoke": {"type": "boolean"},
            "silent_days": {"type": "integer", "minimum": 0, "description": "I have not spoken for this many days (or never)."},
            "dead_days": {"type": "integer", "minimum": 0, "description": "No message from anyone for this many days."},
            "active_within_days": {"type": "integer", "minimum": 0},
            "min_members": {"type": "integer", "minimum": 0},
            "max_members": {"type": "integer", "minimum": 0},
            "min_messages": {"type": "integer", "minimum": 0},
            "max_messages": {"type": "integer", "minimum": 0},
            "min_my_messages": {"type": "integer", "minimum": 0},
            "owner_only": {"type": "boolean", "description": "Only groups whose owner is me."},
            "include_left": {"type": "boolean", "default": False},
            "sort": {"type": "string", "enum": ["last", "members", "messages", "mine", "share", "last_mine", "first", "name"], "default": "last"},
            "order": {"type": "string", "enum": ["desc", "asc"], "default": "desc"},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def find_groups(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    params = {
        "account": account, "q": arguments.get("query"), "never_spoke": arguments.get("never_spoke"),
        "silent_days": arguments.get("silent_days"), "dead_days": arguments.get("dead_days"), "active_days": arguments.get("active_within_days"),
        "min_members": arguments.get("min_members"), "max_members": arguments.get("max_members"),
        "min_messages": arguments.get("min_messages"), "max_messages": arguments.get("max_messages"), "min_mine": arguments.get("min_my_messages"),
        "owner_only": arguments.get("owner_only"), "member_only": not bool(arguments.get("include_left")),
        "sort": arguments.get("sort") or "last", "order": arguments.get("order") or "desc", "limit": limit, "offset": offset,
    }
    data = await _get(context, "/groups", params)
    items = list(data.get("items") or [])
    total = int(data.get("total") or 0)
    lines = [f"{total} groups match; showing {offset + 1 if items else 0}-{offset + len(items)} (sort={params['sort']} {params['order']})."]
    for r in items:
        flags = [f for f, on in (("dead", r.get("dead")), ("I never spoke", r.get("neverSpoke")), ("owner", r.get("isOwner")), ("left", r.get("inGroup") is False)) if on]
        lines.append(
            f"- {_who(r)}: {r.get('memberCount') if r.get('memberCount') is not None else '?'} members; {r.get('total', 0)} msgs, "
            f"mine {r.get('sent', 0)} ({(r.get('myShare') or 0) * 100:.1f}%); last activity {_day(r.get('lastTs')) or 'never'} "
            f"({_ago(r.get('daysSinceLast'))}); I last spoke {_day(r.get('lastSentTs')) or 'never'}"
            + (f" [{', '.join(flags)}]" if flags else "")
        )
    _footer(lines, total=total, offset=offset, shown=len(items))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={"total": total, "items": [_compact(r, ("username", "name", "memberCount", "total", "sent", "myShare", "lastTs", "lastSentTs", "dead", "neverSpoke", "isOwner", "inGroup")) for r in items]},
    )


@tool(
    name="wechat_group_speakers",
    title="Who talks most in a group",
    description=(
        "Rank the members of one group chat by how many messages they sent, all time or in a period, with share and "
        "first/last message time. Also reports how many members never spoke (in the period); set `include_silent` to "
        "list them after the speakers."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "group": {"type": "string", "description": "Group name or username (…@chatroom)."},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "include_silent": {"type": "boolean", "default": False},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
        "required": ["group"],
    },
)
async def group_speakers(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    group = await resolve_chat(context, arguments.get("group"), account=account, kind="group", arg_name="group")
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    data = await _get(
        context, "/groups/speakers",
        {"account": account, "username": group.username, **_range_args(arguments), "include_silent": arguments.get("include_silent"), "limit": limit, "offset": offset},
    )
    scope = "in the period" if _range_args(arguments) else "all time"
    lines = [
        f"Group: {group.describe()} — {data.get('messages')} messages {scope} from {data.get('speakers')} senders; "
        f"{data.get('members')} current members, {data.get('silentMembers')} of them sent nothing {scope}."
    ]
    for r in data.get("items") or []:
        who = "Me" if r.get("isMe") else f"{one_line(r.get('name'), 40)} (username={r.get('username') or '?'})"
        left = " [not a member now]" if r.get("isMember") is False else ""
        lines.append(
            f"#{r['rank']} {who}{left}: {r['messages']} ({r['share'] * 100:.1f}%)"
            + (f", {_day(r.get('firstTs'))} → {_day(r.get('lastTs'))}" if r.get("lastTs") else "")
        )
    _footer(lines, total=int(data.get("total") or 0), offset=offset, shown=len(data.get("items") or []))
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={"group": group.to_dict(), **{k: data.get(k) for k in ("messages", "speakers", "members", "silentMembers", "total")},
                    "items": [_compact(r, ("rank", "username", "name", "messages", "share", "lastTs", "isMe", "isMember")) for r in data.get("items") or []]},
    )


@tool(
    name="wechat_contact_changes",
    title="Changes in the contact list",
    description=(
        "Changes between contact-list snapshots the app took after each sync: contacts or groups that appeared, "
        "disappeared, changed type (e.g. friend → former friend), were renamed (remark/nickname/WeChat ID), changed "
        "labels, or groups I am no longer a member of. 'Disappeared' only means the row is gone from the local "
        "contact list; it does not prove someone deleted you. History starts at the first snapshot."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "change": {"type": "string", "enum": ["", "appeared", "disappeared", "type", "renamed", "labels", "membership"], "default": ""},
            "kind": {"type": "string", "enum": ["", "friend", "group"], "default": ""},
            "query": {"type": "string"},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def contact_changes(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    data = await _get(
        context, "/changes",
        {"account": account, "change": arguments.get("change"), "kind": arguments.get("kind"), "q": arguments.get("query"), **_range_args(arguments), "limit": limit, "offset": offset},
    )
    runs = list(data.get("snapshots") or [])
    first = runs[-1] if runs else None
    total = int(data.get("total") or 0)
    lines = [f"{total} changes; {len(runs)} recent snapshots" + (f", oldest listed {format_ts(first.get('ts'))}" if first else "") + "."]
    for r in data.get("items") or []:
        what = _CHANGE.get(r.get("change"), r.get("change"))
        detail = f" {r.get('field')}: {one_line(r.get('old'), 40) or '∅'} → {one_line(r.get('new'), 40) or '∅'}" if r.get("change") in {"type", "renamed", "labels", "membership"} else ""
        lines.append(f"- {format_ts(r.get('ts'))} {one_line(r.get('name'), 40)} (username={r.get('username')}): {what}{detail}")
    if not total:
        lines.append("No changes recorded yet. Snapshots start when the index is first built; later syncs add to the log.")
    _footer(lines, total=total, offset=offset, shown=len(data.get("items") or []))
    return ToolResult(text=clip_text("\n".join(lines)), structured={"total": total, "items": _plain(data.get("items")), "snapshots": runs})


@tool(
    name="wechat_list_calls",
    title="Call history",
    description=(
        "Voice and video calls found in chats, newest first: time, contact, direction (in/out), voice or video, "
        "result (answered, answered_elsewhere, cancelled, declined, missed, busy) and duration. Also a summary: counts by "
        "result and type, total talk time, top contacts. Filter by `chat`, time range, result, type, direction."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat": {"type": "string", "description": "Only calls with this contact (name or username)."},
            "status": {"type": "string", "enum": ["", *_CALL_STATUS], "default": ""},
            "media": {"type": "string", "enum": ["", "voice", "video"], "default": ""},
            "direction": {"type": "string", "enum": ["", "in", "out"], "default": ""},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_calls(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    chat = await resolve_chat(context, arguments.get("chat"), account=account) if arguments.get("chat") else None
    data = await _get(
        context, "/calls",
        {"account": account, "usernames": chat.username if chat else None, "status": arguments.get("status"), "media": arguments.get("media"),
         "direction": arguments.get("direction"), **_range_args(arguments), "limit": limit, "offset": offset},
    )
    s = data.get("summary") or {}
    hours = int(s.get("durationSeconds") or 0) / 3600
    lines = [
        f"{s.get('calls', 0)} calls{' with ' + chat.name if chat else ''} (out {s.get('outgoing', 0)}, in {s.get('incoming', 0)}), "
        f"talk time {hours:.1f} h; by result: " + ", ".join(f"{k} {v}" for k, v in (s.get("byStatus") or {}).items())
        + "; by type: " + ", ".join(f"{k} {v}" for k, v in (s.get("byMedia") or {}).items())
    ]
    if not chat and s.get("topContacts") and offset == 0:
        lines.append("Top: " + "; ".join(f"{one_line(t.get('name'), 30)} {t.get('calls')} calls/{int(t.get('durationSeconds') or 0) // 60} min" for t in s["topContacts"][:5]))
    for r in data.get("items") or []:
        secs = int(r.get("durationSeconds") or 0)
        length = f" {secs // 60}:{secs % 60:02d}" if secs else ""
        lines.append(f"- {format_ts(r.get('ts'))} {one_line(r.get('name'), 40)} (username={r.get('username')}) {r.get('direction')} {r.get('media')} {r.get('status')}{length}")
    _footer(lines, total=int(data.get("total") or 0), offset=offset, shown=len(data.get("items") or []))
    return ToolResult(text=clip_text("\n".join(lines)), structured={"total": data.get("total"), "summary": {**s, **({"topContacts": _plain(s.get("topContacts"))} if "topContacts" in s else {})}, "items": _plain(data.get("items"))})


@tool(
    name="wechat_moments_interactions",
    title="Who likes and comments on my Moments",
    description=(
        "From Moments notifications: `mode=people` ranks who liked/commented on my posts (counts, posts involved, last "
        "time); `mode=recent` lists the notifications newest first with comment text. `scope`: mine (my posts, default), "
        "others (replies on other people's posts), all (also posts no longer cached locally). Filter by `kind` like/comment "
        "and time range."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["people", "recent"], "default": "people"},
            "kind": {"type": "string", "enum": ["all", "like", "comment"], "default": "all"},
            "scope": {"type": "string", "enum": ["mine", "others", "all"], "default": "mine"},
            "query": {"type": "string", "description": "Only people/comments containing this text."},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def moments_interactions(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    mode = arguments.get("mode") or "people"
    data = await _get(
        context, "/moments",
        {"account": account, "mode": mode, "kind": arguments.get("kind") or "all", "scope": arguments.get("scope") or "mine",
         "q": arguments.get("query"), **_range_args(arguments), "limit": limit, "offset": offset},
    )
    if not data.get("available", True):
        return ToolResult(text="No Moments database for this account.", structured={"available": False})
    s = data.get("summary") or {}
    lines = [f"{s.get('likes', 0)} likes and {s.get('comments', 0)} comments from {s.get('people', 0)} people (scope={arguments.get('scope') or 'mine'}; I have {s.get('myPosts', 0)} posts cached)."]
    for r in data.get("items") or []:
        if mode == "recent":
            text = f": {one_line(r.get('comment'), 200)}" if r.get("comment") else ""
            lines.append(f"- {format_ts(r.get('ts'))} {one_line(r.get('name'), 40)} (username={r.get('username')}) {r.get('kind')}{text}")
        else:
            lines.append(
                f"- {one_line(r.get('name'), 40)} (username={r.get('username')}): {r.get('likes')} likes, {r.get('comments')} comments "
                f"on {r.get('posts')} posts, last {_day(r.get('lastTs'))}"
            )
    _footer(lines, total=int(data.get("total") or 0), offset=offset, shown=len(data.get("items") or []))
    return ToolResult(text=clip_text("\n".join(lines)), structured={"total": data.get("total"), "summary": {**s, **({"topContacts": _plain(s.get("topContacts"))} if "topContacts" in s else {})}, "items": _plain(data.get("items"))})


@tool(
    name="wechat_list_labels",
    title="Contact labels and sources",
    description=(
        "Contact labels (标签) with how many friends carry each, and how friends were added (source: group chat, "
        "name card, phone number, QR code, …) with counts. Use the label name or source with wechat_filter_contacts "
        "to list the people."
    ),
    input_schema={"type": "object", "properties": {"account": ACCOUNT_PROP}},
)
async def list_labels(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    data = await _get(context, "/labels", {"account": account_arg(context, arguments)})
    labels, sources = list(data.get("labels") or []), list(data.get("sources") or [])
    lines = [f"Labels ({len(labels)}):"] + [f"- {l.get('name')} (id={l.get('id')}): {l.get('count')} friends" for l in labels]
    if not labels:
        lines.append("- none")
    lines.append("How friends were added:")
    lines += [f"- {s.get('label')}{' (source=' + str(s.get('scene')) + ')' if s.get('scene') is not None else ''}: {s.get('count')}" for s in sources]
    return ToolResult(text=clip_text("\n".join(lines)), structured={"labels": labels, "sources": sources})


@tool(
    name="wechat_list_revokes",
    title="Revoked messages (撤回)",
    description=(
        "Revoke notices found in chats ('X 撤回了一条消息'), newest first: time, chat, who revoked (me, the other "
        "person, or the group member's name). The revoked content itself is not stored by WeChat. Summary has counts "
        "by me/others and the chats with the most revokes. Filter by `chat`, `by` and time range."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat": {"type": "string", "description": "Only this contact or group."},
            "by": {"type": "string", "enum": ["all", "me", "others"], "default": "all"},
            "period": {"type": "string", "description": _PERIOD_HELP},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            **_PAGING,
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_revokes(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 30, 1, 200)
    offset = int_arg(arguments, "offset", 0, 0, 10**6)
    chat = await resolve_chat(context, arguments.get("chat"), account=account) if arguments.get("chat") else None
    data = await _get(
        context, "/revokes",
        {"account": account, "usernames": chat.username if chat else None, "by": arguments.get("by") or "all", **_range_args(arguments), "limit": limit, "offset": offset},
    )
    s = data.get("summary") or {}
    lines = [f"{s.get('revokes', 0)} revokes (by me {s.get('byMe', 0)}, by others {s.get('byOthers', 0)})."]
    if not chat and s.get("topChats") and offset == 0:
        lines.append("Most in: " + "; ".join(f"{one_line(t.get('name'), 30)} {t.get('revokes')}" for t in s["topChats"][:5]))
    for r in data.get("items") or []:
        who = "me" if r.get("byMe") else (one_line(r.get("actor"), 30) or "the other person")
        lines.append(f"- {format_ts(r.get('ts'))} in {one_line(r.get('name'), 40)} (username={r.get('username')}): revoked by {who}")
    _footer(lines, total=int(data.get("total") or 0), offset=offset, shown=len(data.get("items") or []))
    return ToolResult(text=clip_text("\n".join(lines)), structured={"total": data.get("total"), "summary": {**s, **({"topContacts": _plain(s.get("topContacts"))} if "topContacts" in s else {})}, "items": _plain(data.get("items"))})
