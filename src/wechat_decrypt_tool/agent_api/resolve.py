"""Resolve people and chats by display name, remark, alias or username.

Tools take a `chat` / `person` argument that may be a `username` (wxid_...,
...@chatroom, gh_...) or anything a human would type: remark, nickname,
WeChat ID (alias), group name, or pinyin initials. Ambiguous names raise a
ToolError listing the candidates with their usernames, so the model can retry
with an exact one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .registry import ToolContext, ToolError

MAX_CANDIDATES = 8


@dataclass
class Chat:
    username: str
    name: str
    kind: str  # "group" | "direct" | "official"
    remark: str = ""
    nickname: str = ""
    alias: str = ""

    @property
    def is_group(self) -> bool:
        return self.kind == "group"

    def describe(self) -> str:
        extra = []
        if self.remark and self.remark != self.name:
            extra.append(f"remark={self.remark}")
        if self.nickname and self.nickname not in {self.name, self.remark}:
            extra.append(f"nickname={self.nickname}")
        if self.alias:
            extra.append(f"wechat_id={self.alias}")
        tail = f", {', '.join(extra)}" if extra else ""
        return f"{self.name} ({self.kind}, username={self.username}{tail})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "name": self.name,
            "kind": self.kind,
            "remark": self.remark,
            "nickname": self.nickname,
            "alias": self.alias,
        }


def account_arg(context: ToolContext, arguments: dict[str, Any]) -> Optional[str]:
    return arguments.get("account") or context.account


def kind_of(username: str, contact: Optional[dict[str, Any]] = None) -> str:
    if username.endswith("@chatroom"):
        return "group"
    if username.startswith("gh_") or (contact or {}).get("officialAccountKind"):
        return "official"
    return "direct"


def looks_like_username(value: str) -> bool:
    v = value.strip()
    return (
        v.endswith("@chatroom")
        or v.startswith("wxid_")
        or v.startswith("gh_")
        or v.endswith("@openim")
        or v in {"filehelper", "weixin", "fmessage", "medianote", "floatbottle", "newsapp"}
    )


def _from_contact(item: dict[str, Any]) -> Chat:
    username = str(item.get("username") or "")
    name = str(item.get("displayName") or item.get("remark") or item.get("nickname") or username)
    return Chat(
        username=username,
        name=name,
        kind=kind_of(username, item),
        remark=str(item.get("remark") or ""),
        nickname=str(item.get("nickname") or ""),
        alias=str(item.get("alias") or ""),
    )


async def search_contacts(
    context: ToolContext, query: str, *, account: Optional[str], include_officials: bool = True
) -> list[dict[str, Any]]:
    data = await context.api.get(
        "/api/chat/contacts",
        {
            "account": account,
            "keyword": query,
            "include_friends": True,
            "include_groups": True,
            "include_officials": include_officials,
            "include_former_friends": True,
        },
    )
    return list(data.get("contacts") or [])


async def recent_sessions(context: ToolContext, *, account: Optional[str], limit: int = 400) -> list[dict[str, Any]]:
    data = await context.api.get(
        "/api/chat/sessions",
        {"account": account, "limit": limit, "include_official": True, "preview": "none"},
    )
    return list(data.get("sessions") or [])


def _score(chat: Chat, query: str) -> int:
    q = query.strip().lower()
    fields = [chat.remark, chat.name, chat.nickname, chat.alias, chat.username]
    lowered = [f.lower() for f in fields if f]
    if q in lowered:
        return 100
    if any(f.startswith(q) for f in lowered):
        return 60
    if any(q in f for f in lowered):
        return 40
    return 10  # pinyin / region match from the backend filter


async def find_chats(
    context: ToolContext,
    query: str,
    *,
    account: Optional[str],
    kind: Optional[str] = None,
    limit: int = 20,
) -> list[Chat]:
    """Rank contacts and recent conversations matching `query`."""

    query = str(query or "").strip()
    if not query:
        raise ToolError("Empty name.")
    found: dict[str, Chat] = {}
    for item in await search_contacts(context, query, account=account):
        chat = _from_contact(item)
        if chat.username:
            found[chat.username] = chat
    sessions = await recent_sessions(context, account=account)
    recency = {str(s.get("username") or ""): index for index, s in enumerate(sessions)}
    q = query.lower()
    for s in sessions:
        username = str(s.get("username") or "")
        name = str(s.get("name") or "")
        if username and username not in found and (q in name.lower() or q == username.lower()):
            found[username] = Chat(username=username, name=name or username, kind=kind_of(username))
    chats = [c for c in found.values() if kind in (None, "", "any", c.kind)]
    chats.sort(key=lambda c: (-_score(c, query), recency.get(c.username, 10**6), c.name))
    return chats[:limit]


async def resolve_chat(
    context: ToolContext,
    value: Any,
    *,
    account: Optional[str],
    kind: Optional[str] = None,
    arg_name: str = "chat",
) -> Chat:
    """One chat for `value`, or a ToolError listing candidates."""

    query = str(value or "").strip()
    if not query:
        raise ToolError(f"Missing `{arg_name}`: a contact/group name, remark, WeChat ID or username.")
    if looks_like_username(query):
        profile = await _profile(context, query, account=account)
        if profile is not None:
            return profile
        return Chat(username=query, name=query, kind=kind_of(query))

    chats = await find_chats(context, query, account=account, kind=kind, limit=MAX_CANDIDATES + 1)
    if not chats:
        what = {"group": "group chat", "direct": "contact", "official": "official account"}.get(kind or "", "contact or group")
        raise ToolError(
            f"No {what} matches {query!r}. Try another spelling, the remark you gave them, "
            "or wechat_find_contacts / wechat_list_sessions to browse."
        )
    exact = [c for c in chats if _score(c, query) == 100]
    if len(exact) == 1:
        return exact[0]
    if len(chats) == 1:
        return chats[0]
    if not exact and _score(chats[0], query) > _score(chats[1], query):
        return chats[0]
    shown = (exact or chats)[:MAX_CANDIDATES]
    lines = "\n".join(f"- {c.describe()}" for c in shown)
    raise ToolError(
        f"{query!r} is ambiguous; {len(exact or chats)} matches. Call again with one `username`:\n{lines}"
    )


async def chat_for_username(context: ToolContext, username: str, *, account: Optional[str]) -> Chat:
    """Display info for a known username (falls back to the bare username)."""

    profile = await _profile(context, username, account=account)
    return profile or Chat(username=username, name=username, kind=kind_of(username))


async def _profile(context: ToolContext, username: str, *, account: Optional[str]) -> Optional[Chat]:
    try:
        data = await context.api.get("/api/chat/contacts/profile", {"account": account, "username": username})
    except Exception:
        return None
    if not data.get("found"):
        return None
    contact = dict(data.get("contact") or {})
    contact.setdefault("username", username)
    return _from_contact(contact)


async def resolve_member(
    context: ToolContext,
    value: Any,
    *,
    account: Optional[str],
    group: Optional[Chat] = None,
) -> Chat:
    """Resolve a person, preferring members of `group` when given."""

    query = str(value or "").strip()
    if group is not None and group.is_group and not looks_like_username(query):
        members = await group_members(context, group.username, account=account, limit=2000)
        q = query.lower()
        hits = [m for m in members if q in str(m.get("displayName") or "").lower()]
        exact = [m for m in hits if str(m.get("displayName") or "").lower() == q]
        pick = exact if len(exact) == 1 else hits if len(hits) == 1 else []
        if pick:
            m = pick[0]
            return Chat(username=str(m["username"]), name=str(m.get("displayName") or m["username"]), kind="direct")
    return await resolve_chat(context, query, account=account, kind="direct", arg_name="sender")


async def group_members(
    context: ToolContext, group_username: str, *, account: Optional[str], limit: int = 500
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    while len(out) < limit:
        page = min(200, limit - len(out))
        data = await context.api.get(
            "/api/chat/contacts/group_members",
            {"account": account, "username": group_username, "limit": page, "offset": offset},
        )
        members = list(data.get("members") or [])
        out.extend(members)
        if not data.get("hasMore") or not members:
            break
        offset = int(data.get("nextOffset") or offset + len(members))
    return out
