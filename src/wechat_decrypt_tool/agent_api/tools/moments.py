"""Moments (朋友圈): posts, likes and comments."""

from __future__ import annotations

from typing import Any

from ..registry import ToolContext, ToolResult, tool
from ..render import compact_item, one_line
from ..resolve import account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, clip_text, int_arg

SCAN_LIMIT = 3000
PAGE = 100
_POST_KIND = {1: "photos", 2: "text", 3: "link", 15: "video", 28: "channels video", 42: "music", 54: "video"}


def _media_summary(post: dict[str, Any]) -> str:
    media = list(post.get("media") or [])
    if not media:
        return ""
    videos = sum(1 for m in media if int(m.get("type") or 0) in {6, 15})
    photos = len(media) - videos
    parts = []
    if photos:
        parts.append(f"{photos} photo{'s' if photos > 1 else ''}")
    if videos:
        parts.append(f"{videos} video{'s' if videos > 1 else ''}")
    return f"[{', '.join(parts)}]"


def render_post(post: dict[str, Any], *, max_comments: int = 8) -> str:
    when = format_ts(post.get("createTime"))
    who = one_line(post.get("displayName") or post.get("username") or "?", 40)
    bits = [f"{when} {who}:"]
    text = one_line(post.get("contentDesc") or "", 800)
    if text:
        bits.append(text)
    media = _media_summary(post)
    if media:
        bits.append(media)
    title = one_line(post.get("title") or "", 160)
    if title and int(post.get("type") or 0) not in {1, 2}:
        bits.append(f"[{_POST_KIND.get(int(post.get('type') or 0), 'share')}: {title}]")
        if post.get("contentUrl"):
            bits.append(f"<{str(post['contentUrl'])[:300]}>")
    if post.get("location"):
        bits.append(f"[location: {one_line(post.get('location'), 80)}]")
    bits.append(f"(post id {post.get('id')})")
    lines = [" ".join(bits)]
    likes = [str(x) for x in (post.get("likes") or []) if x]
    if likes:
        lines.append(f"    likes ({len(likes)}): {one_line(', '.join(likes), 300)}")
    comments = list(post.get("comments") or [])
    for c in comments[:max_comments]:
        reply = f" → {c.get('refNickname')}" if c.get("refNickname") else ""
        text = " ".join(part for part in [str(c.get("content") or ""), "[表情]" * len(c.get("emojis") or [])] if part)
        lines.append(f"    comment {one_line(c.get('nickname') or '?', 30)}{reply}: {one_line(text, 300)}")
    if len(comments) > max_comments:
        lines.append(f"    …{len(comments) - max_comments} more comments")
    return "\n".join(lines)


@tool(
    name="wechat_list_moments",
    title="Read Moments posts",
    description=(
        "Read Moments (朋友圈) posts newest first: time, author, text, photo/video counts, shared link titles, "
        "likes and comments. Filter by `author` (name, remark or username; 'me' for your own), by `query` "
        "(text in the post), and by time range. Paging: `offset`."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "author": {"type": "string", "description": "Only posts by this person, or 'me'."},
            "query": {"type": "string", "description": "Only posts whose text contains this."},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "period": {"type": "string", "description": "Shortcut, e.g. this_month, last_week."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "Skip this many matching posts."},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_moments(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    limit = int_arg(arguments, "limit", 20, 1, 100)
    offset = int_arg(arguments, "offset", 0, 0, 100000)
    since, until = resolve_range(arguments)
    author_arg = str(arguments.get("author") or "").strip()
    author = None
    usernames = None
    if author_arg.lower() in {"me", "self", "我", "自己"}:
        info = await context.api.get("/api/sns/self_info", {"account": account})
        usernames = str(info.get("wxid") or info.get("username") or "")
        author_label = "me"
    elif author_arg:
        author = await resolve_chat(context, author_arg, account=account, kind="direct", arg_name="author")
        usernames = author.username
        author_label = author.name
    query = str(arguments.get("query") or "").strip() or None

    matched: list[dict[str, Any]] = []
    scanned = 0
    api_offset = 0
    more = True
    while len(matched) < offset + limit and scanned < SCAN_LIMIT:
        data = await context.api.get(
            "/api/sns/timeline",
            {"account": account, "limit": PAGE, "offset": api_offset, "usernames": usernames, "keyword": query},
        )
        posts = list(data.get("timeline") or [])
        api_offset += len(posts)
        stop = False
        for post in posts:
            scanned += 1
            ts = int(post.get("createTime") or 0)
            if until is not None and ts > until:
                continue
            if since is not None and ts < since:
                stop = True
                more = False
                break
            matched.append(post)
        if stop or not posts or not data.get("hasMore"):
            if not data.get("hasMore") or not posts:
                more = False
            break
    page = matched[offset : offset + limit]
    has_more = more or len(matched) > offset + limit
    scope = f" by {author_label}" if author_arg else ""
    header = f"Moments{scope}{f' matching {query!r}' if query else ''}: {len(page)} posts ({local_tz_label()})"
    lines = [header] + [render_post(p) for p in page]
    if not page:
        lines.append("(no posts)")
    if has_more:
        lines.append(f"(more: call again with offset={offset + len(page)})")
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "posts": [compact_item(p, drop={"media", "finderFeed", "finderLive"}) for p in page],
            "has_more": has_more,
            "next_offset": offset + len(page) if has_more else None,
        },
    )


@tool(
    name="wechat_list_moments_authors",
    title="Who posts on Moments",
    description="People whose Moments posts are stored, with post counts, most active first. Filter with `query`.",
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
            "account": ACCOUNT_PROP,
        },
    },
)
async def list_moments_authors(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    limit = int_arg(arguments, "limit", 30, 1, 200)
    data = await context.api.get(
        "/api/sns/users",
        {"account": account_arg(context, arguments), "keyword": arguments.get("query"), "limit": limit},
    )
    items = list(data.get("items") or [])[:limit]
    lines = [f"- {one_line(i.get('displayName') or i.get('username'), 40)} (username={i.get('username')}): {i.get('postCount')} posts" for i in items]
    return ToolResult(text="\n".join(lines) or "No Moments authors found.", structured={"authors": items, "total": data.get("count")})
