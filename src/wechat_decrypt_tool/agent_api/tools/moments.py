"""Moments (朋友圈): posts, likes and comments, and a post's photos and video covers."""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import urlsplit

from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolImage, ToolResult, tool
from ..render import compact_item, one_line
from ..resolve import account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, bool_arg, clip_text, int_arg

SCAN_LIMIT = 3000
PAGE = 100
_POST_KIND = {1: "photos", 2: "text", 3: "link", 15: "video", 28: "channels video", 42: "music", 54: "video"}
_VIDEO_TYPES = {6, 15}


def _media_kind(m: dict[str, Any]) -> str:
    if int(m.get("type") or 0) in _VIDEO_TYPES:
        return "video"
    return "live photo" if isinstance(m.get("livePhoto"), dict) and m["livePhoto"].get("url") else "photo"


def _duration(value: Any) -> str:
    try:
        seconds = int(round(float(str(value or "").strip() or 0)))
    except (ValueError, OverflowError):
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds > 0 else ""


def _media_summary(post: dict[str, Any]) -> str:
    """Numbered media of a post; the numbers are what wechat_get_moment_image takes as `index`."""

    media = [m for m in (post.get("media") or []) if isinstance(m, dict)]
    if not media:
        return ""
    kinds = [_media_kind(m) for m in media]
    if all(k == "photo" for k in kinds):
        n = len(kinds)
        return f"[{n} photo{'s' if n > 1 else ''} #1{f'-#{n}' if n > 1 else ''}]"
    parts = []
    for number, (m, kind) in enumerate(zip(media, kinds), start=1):
        length = _duration(m.get("videoDuration")) if kind == "video" else ""
        parts.append(f"#{number} {kind}{' ' + length if length else ''}")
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
        text = " ".join(
            part
            for part in [str(c.get("content") or ""), "[表情]" * len(c.get("emojis") or []), "[image]" * len(c.get("images") or [])]
            if part
        )
        lines.append(f"    comment {one_line(c.get('nickname') or '?', 30)}{reply}: {one_line(text, 300)}")
    if len(comments) > max_comments:
        lines.append(f"    …{len(comments) - max_comments} more comments")
    return "\n".join(lines)


@tool(
    name="wechat_list_moments",
    title="Read Moments posts",
    description=(
        "Read Moments (朋友圈) posts newest first: time, author, text, numbered photos/videos (#1, #2, ... with "
        "live photos and video lengths), shared link titles, likes and comments, and each post's id. Filter by "
        "`author` (name, remark or username; 'me' for your own), by `query` (text in the post), and by time "
        "range. Paging: `offset`. Look at a photo with wechat_get_moment_image."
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
    if any(p.get("media") for p in page):
        lines.append("(to look at a photo or a video's cover: wechat_get_moment_image with the post id and its #)")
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


# --------------------------------------------------------------------------- photos


MOMENT_DEFAULT_MAX_DIMENSION = 1280
_POST_ID_RE = re.compile(r"^[0-9]{1,20}\Z")  # ASCII digits only
_ASCII_NUMBER = re.compile(r"^[0-9]{1,12}\Z")
_MEDIA_ID_RE = re.compile(r"^[0-9A-Za-z_\-]{1,64}\Z")
_PARAM_MAX = 1024


def _first(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _clean_param(value: Any) -> Optional[str]:
    """A data value passed on as a query parameter: bounded and free of control characters."""

    text = str(value or "").strip()
    if not text or len(text) > _PARAM_MAX or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return None
    return text


def _hex32(value: Any) -> str:
    digits = re.sub(r"[^0-9a-fA-F]", "", str(value or "")).lower()
    return digits[:32] if len(digits) >= 32 else ""


def media_source(m: dict[str, Any], *, original: bool) -> dict[str, str]:
    """The picture the Moments page would load for a media item (see frontend/lib/sns-media-source.js).

    The grid loads the thumbnail; clicking a photo loads the original
    (`variant=full`). A video has only its cover (thumbnail).
    """

    is_video = int(m.get("type") or 0) in _VIDEO_TYPES
    url_attrs = m.get("urlAttrs") if isinstance(m.get("urlAttrs"), dict) else {}
    thumb_attrs = m.get("thumbAttrs") if isinstance(m.get("thumbAttrs"), dict) else {}
    origin = {
        "kind": "original",
        "url": _first(m.get("url"), m.get("originUrl"), m.get("originalUrl")),
        "token": _first(m.get("token"), m.get("urlToken"), url_attrs.get("token")),
        "key": _first(m.get("key"), url_attrs.get("key")),
    }
    thumb = {
        "kind": "thumbnail",
        "url": _first(m.get("thumb"), m.get("thumbUrl")),
        "token": _first(m.get("thumbToken"), m.get("thumbUrlToken"), thumb_attrs.get("token")),
        "key": _first(m.get("videoKey"), m.get("thumbKey"), thumb_attrs.get("key"))
        if is_video
        else _first(m.get("thumbKey"), thumb_attrs.get("key")),
    }
    if is_video:
        return {**thumb, "variant": ""} if thumb["url"] else {"kind": "none", "url": "", "token": "", "key": "", "variant": ""}
    if original and origin["url"]:
        return {**origin, "variant": "full"}
    if thumb["url"]:
        return {**thumb, "variant": ""}
    if origin["url"]:
        return {**origin, "variant": ""}
    return {"kind": "none", "url": "", "token": "", "key": "", "variant": ""}


def _size(m: dict[str, Any]) -> tuple[str, str, str]:
    size = m.get("size") if isinstance(m.get("size"), dict) else {}
    width = _first(size.get("width"), size.get("w"))
    height = _first(size.get("height"), size.get("h"))
    total = _first(size.get("totalSize"), size.get("total_size"), size.get("total"))
    return width, height, total


def _size_group_index(media: list[dict[str, Any]], index: int) -> int:
    """Position among earlier items of the same type and size (the cache heuristic's `idx`)."""

    def key(m: dict[str, Any]) -> str:
        return f"{m.get('type')}:" + ":".join(_size(m))

    target = key(media[index])
    return sum(1 for m in media[:index] if key(m) == target) if index > 0 else 0


def moment_media_params(post: dict[str, Any], index: int, *, original: bool, local_only: bool,
                        account: Optional[str]) -> tuple[dict[str, Any], dict[str, str]]:
    """Query parameters for `/api/sns/media`, built from the post as the server returned it.

    Mirrors the Moments page (`getSnsMediaUrl` in frontend/pages/sns.vue). The
    CDN URL comes from the stored post, never from the caller, and is passed
    only for Moments CDN hosts (`sns_media.is_allowed_sns_media_host`); the
    backend checks the host again on every hop. `local_only` leaves the URL,
    token and key out, so the backend can only look in WeChat's local cache.
    """

    from ...sns_media import is_allowed_sns_media_host

    media = [m for m in (post.get("media") or []) if isinstance(m, dict)]
    m = media[index]
    source = media_source(m, original=original)
    width, height, total = _size(m)
    url_attrs = m.get("urlAttrs") if isinstance(m.get("urlAttrs"), dict) else {}
    thumb_attrs = m.get("thumbAttrs") if isinstance(m.get("thumbAttrs"), dict) else {}
    md5 = _hex32(_first(url_attrs.get("md5"), thumb_attrs.get("md5"), url_attrs.get("MD5"), thumb_attrs.get("MD5")))
    url = source["url"]
    if url.lower().startswith("http://"):
        url = "https://" + url[7:]
    host = ""
    try:
        host = str(urlsplit(url).hostname or "").lower() if url.lower().startswith("https://") else ""
    except ValueError:
        host = ""
    video_host = host.endswith(".video.qq.com") or host == "snsvideo.c2c.wechat.com"
    remote_ok = bool(host) and is_allowed_sns_media_host(host) and (source["kind"] == "thumbnail" or not video_host)
    if not md5 and remote_ok:
        found = re.search(r"[?&]md5=([0-9a-fA-F]{16,32})", url)
        md5 = _hex32(found.group(1)) if found else ""
    post_id = str(post.get("id") or "")
    media_id = str(m.get("id") or "")
    params: dict[str, Any] = {
        "account": account,
        "create_time": int(post.get("createTime") or 0) or None,
        "width": width if _ASCII_NUMBER.match(width) else None,
        "height": height if _ASCII_NUMBER.match(height) else None,
        "total_size": total if _ASCII_NUMBER.match(total) else None,
        "idx": _size_group_index(media, index),
        "post_id": post_id if _POST_ID_RE.match(post_id) else None,
        "media_id": media_id if _MEDIA_ID_RE.match(media_id) else None,
        "post_type": int(post.get("type") or 1),
        "media_type": int(m.get("type") or 2),
        "md5": md5 or None,
        "use_cache": 1,
    }
    if remote_ok and not local_only:
        params.update(
            url=_clean_param(url),
            token=_clean_param(source["token"]),
            key=_clean_param(source["key"]),
            variant="full" if source["variant"] == "full" else None,
        )
    return {k: v for k, v in params.items() if v not in (None, "")}, {
        "kind": source["kind"],
        "remote": "yes" if (remote_ok and not local_only) else ("blocked" if source["url"] and not remote_ok else "no"),
    }


async def find_post(context: ToolContext, post_id: str, account: Optional[str]) -> dict[str, Any]:
    if not _POST_ID_RE.match(post_id):
        raise ToolError("Invalid post id; pass the id wechat_list_moments shows as (post id ...).")
    data = await context.api.get("/api/sns/timeline", {"account": account, "post_id": post_id, "limit": 5})
    for post in data.get("timeline") or []:
        if str(post.get("id") or "") == post_id:
            return post
    raise ToolError("No Moments post with that id is stored on this computer.")


_SOURCE_LABELS = {
    "local-cache": "found in WeChat's cache on this computer",
    "local-cover-cache": "found in WeChat's cache on this computer",
    "remote-cache": "from this app's earlier download",
    "remote": "downloaded from WeChat's Moments CDN",
}


@tool(
    name="wechat_get_moment_image",
    title="View a Moments photo",
    description=(
        "Return one photo of a Moments (朋友圈) post, or a video's cover, as image content the model can look at. "
        "Pass the post id and the photo's number (#) from wechat_list_moments. The server finds the post and "
        "the picture's address in its own stored data; it never takes a URL. Network: like the Moments page, it "
        "looks in WeChat's cache on this computer first and, when the picture is not there, downloads it from "
        "WeChat's Moments CDN (Tencent servers); pass `local_only`=true to never contact the CDN. `original`=true "
        "asks the CDN for the full-size photo first, as clicking a photo in the app does. Large pictures are "
        "downscaled to `max_dimension` pixels on the longest side. A live photo's motion clip and video bodies "
        "are not returned."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "post_id": {"type": "string", "description": "Post id from wechat_list_moments (the digits after 'post id')."},
            "index": {"type": "integer", "minimum": 1, "maximum": 50, "default": 1, "description": "Photo/video number (#) in the post, from 1."},
            "original": {"type": "boolean", "default": False, "description": "Ask the CDN for the full-size photo first (network)."},
            "local_only": {"type": "boolean", "default": False, "description": "Only use pictures already on this computer; never contact the CDN."},
            "max_dimension": {"type": "integer", "minimum": 128, "maximum": 2048, "default": MOMENT_DEFAULT_MAX_DIMENSION},
            "account": ACCOUNT_PROP,
        },
        "required": ["post_id"],
    },
    category="moments",
    open_world=True,
)
async def get_moment_image(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    from .media import fit_image

    account = account_arg(context, arguments)
    post_id = str(arguments.get("post_id") or "").strip()
    post = await find_post(context, post_id, account)
    media = [m for m in (post.get("media") or []) if isinstance(m, dict)]
    if not media:
        raise ToolError("That post has no photos or videos.")
    index = int_arg(arguments, "index", 1, 1, 50)
    if index > len(media):
        raise ToolError(f"That post has {len(media)} photo/video item(s).")
    original = bool_arg(arguments, "original", False)
    local_only = bool_arg(arguments, "local_only", False)
    if original and local_only:
        raise ToolError("`original` needs the CDN; it cannot be combined with `local_only`.")
    params, how = moment_media_params(post, index - 1, original=original, local_only=local_only, account=account)
    kind = _media_kind(media[index - 1])
    try:
        response = await context.api.request("GET", "/api/sns/media", params=params)
    except InternalApiError as exc:
        if exc.status_code == 404:
            if how["remote"] == "yes":
                raise ToolError("The picture is neither on this computer nor available from WeChat's CDN.") from exc
            raise ToolError("The picture is not cached on this computer" + (" (local_only)." if local_only else ".")) from exc
        raise
    data = response.content
    mime = str(response.headers.get("content-type") or "").split(";")[0].strip()
    if not mime.startswith("image/"):
        raise ToolError(f"The stored media is {mime or 'not an image'}, not an image.")
    max_dimension = int_arg(arguments, "max_dimension", MOMENT_DEFAULT_MAX_DIMENSION, 128, 2048)
    out, out_mime, size = fit_image(data, mime, max_dimension=max_dimension)
    source = str(response.headers.get("x-sns-source") or "").strip().lower()
    where = _SOURCE_LABELS.get(source, "downloaded from WeChat's Moments CDN" if source.startswith("remote") else "found on this computer")
    label = {"video": "Video cover", "live photo": "Live photo (still)", "photo": "Photo"}[kind]
    who = one_line(post.get("displayName") or post.get("username") or "?", 40)
    text = (
        f"{label} #{index} of {len(media)} in the post by {who} at {format_ts(post.get('createTime'))} "
        f"(post id {post_id}) — {size[0]}x{size[1]}, {len(out) // 1024} KB, {where}"
    )
    length = _duration(media[index - 1].get("videoDuration")) if kind == "video" else ""
    if length:
        text += f"; video length {length}"
    return ToolResult(
        text=text,
        structured={
            "post_id": post_id, "index": index, "count": len(media), "kind": kind, "source": source or None,
            "mime_type": out_mime, "width": size[0], "height": size[1], "bytes": len(out),
        },
        images=[ToolImage(data=out, mime_type=out_mime)],
    )
