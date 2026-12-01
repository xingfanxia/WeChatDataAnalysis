"""Contacts, groups and group members."""

from __future__ import annotations

from typing import Any

from ..registry import ToolContext, ToolResult, tool
from ..render import compact_item, one_line
from ..resolve import account_arg, find_chats, group_members, resolve_chat
from ._util import ACCOUNT_PROP, clip_text, int_arg

_GENDER = {1: "male", 2: "female"}


@tool(
    name="wechat_find_contacts",
    title="Find contacts and groups by name",
    description=(
        "Find people, group chats or official accounts whose remark, nickname, WeChat ID, username or "
        "group name matches `query` (pinyin initials like 'zs' also match). Returns candidates best-first "
        "with their `username`, which every other tool accepts. Use this when a name is ambiguous."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Name, remark, WeChat ID, username or pinyin."},
            "kind": {"type": "string", "enum": ["any", "direct", "group", "official"], "default": "any"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15},
            "account": ACCOUNT_PROP,
        },
        "required": ["query"],
    },
)
async def find_contacts(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = int_arg(arguments, "limit", 15, 1, 50)
    kind = str(arguments.get("kind") or "any")
    chats = await find_chats(
        context, str(arguments.get("query") or ""), account=account_arg(context, arguments), kind=kind, limit=limit
    )
    text = "\n".join(f"- {c.describe()}" for c in chats) if chats else "No matches."
    return ToolResult(text=text, structured={"candidates": [c.to_dict() for c in chats]})


@tool(
    name="wechat_get_contact",
    title="Contact or group profile",
    description=(
        "Profile of one contact or group: remark, nickname, WeChat ID, gender, region, signature, how and when "
        "they were added, groups in common; for a group, its announcement and member count. `chat` accepts a "
        "name, remark, WeChat ID or username."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chat": {"type": "string", "description": "Contact or group: name, remark, WeChat ID or username."},
            "account": ACCOUNT_PROP,
        },
        "required": ["chat"],
    },
)
async def get_contact(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    chat = await resolve_chat(context, arguments.get("chat"), account=account)
    data = await context.api.get("/api/chat/contacts/profile", {"account": account, "username": chat.username})
    contact = dict(data.get("contact") or {})
    lines = [f"{chat.describe()}"]
    fields = [
        ("Remark", contact.get("remark")),
        ("Nickname", contact.get("nickname")),
        ("WeChat ID", contact.get("alias")),
        ("Gender", _GENDER.get(int(contact.get("gender") or 0), "")),
        ("Region", contact.get("region")),
        ("Signature", contact.get("signature")),
        ("Added", " ".join(str(x) for x in (contact.get("addTimeText"), contact.get("source")) if x)),
        ("Type", contact.get("type")),
    ]
    for label, value in fields:
        if value:
            lines.append(f"{label}: {one_line(value, 300)}")
    common = list(contact.get("commonChatrooms") or [])
    if common:
        names = [str(g.get("displayName") or g.get("name") or g.get("username")) for g in common[:20] if isinstance(g, dict)]
        lines.append(f"Groups in common ({len(common)}): {', '.join(names)}")
    if chat.is_group:
        members = await group_members(context, chat.username, account=account, limit=2000)
        lines.append(f"Members: {len(members)}{'+' if len(members) >= 2000 else ''} (wechat_list_group_members lists them)")
        if contact.get("announcement"):
            lines.append(f"Announcement: {one_line(contact.get('announcement'), 800)}")
    if not data.get("found"):
        lines.append("(no stored profile; only the username is known)")
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={"chat": chat.to_dict(), "found": bool(data.get("found")), "contact": compact_item(contact, drop={"avatarLink"})},
    )


@tool(
    name="wechat_list_group_members",
    title="List group members",
    description=(
        "List members of a group chat with their display name (group nickname or remark) and username. "
        "Filter with `query`; page with `offset`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "group": {"type": "string", "description": "Group name or username (…@chatroom)."},
            "query": {"type": "string", "description": "Only members whose name contains this text."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "account": ACCOUNT_PROP,
        },
        "required": ["group"],
    },
)
async def list_group_members(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    group = await resolve_chat(context, arguments.get("group"), account=account, kind="group", arg_name="group")
    limit = int_arg(arguments, "limit", 100, 1, 500)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    members = await group_members(context, group.username, account=account, limit=5000)
    query = str(arguments.get("query") or "").strip().lower()
    if query:
        members = [m for m in members if query in str(m.get("displayName") or "").lower() or query in str(m.get("username") or "").lower()]
    page = members[offset : offset + limit]
    more = offset + limit < len(members)
    lines = [f"Group: {group.describe()} — {len(members)} members{' matching' if query else ''}"]
    lines += [f"- {one_line(m.get('displayName') or m.get('username'), 40)} (username={m.get('username')})" for m in page]
    if more:
        lines.append(f"(more: call again with offset={offset + limit})")
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "group": group.to_dict(),
            "total": len(members),
            "members": [{"username": m.get("username"), "displayName": m.get("displayName")} for m in page],
            "has_more": more,
            "next_offset": offset + limit if more else None,
        },
    )
