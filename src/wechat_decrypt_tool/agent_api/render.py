"""Compact, model-friendly text for WeChat messages and other records.

One line per message: `<local time> <sender>: <content> [[msg:<session>|<id>]]`.
Non-text messages become short bracketed placeholders that keep the useful
fields (file name and size, link title and URL, amount and status, place, call
duration, voice transcript, what a quote replies to, ...).
"""

from __future__ import annotations

import html
import re
from typing import Any, Iterable, Optional

from .registry import message_ref
from .timeparse import format_ts

MAX_CONTENT_CHARS = 1200
MAX_QUOTE_CHARS = 160
SELF_LABEL = "Me"

# Fields that are presentation-only (avatars, thumbnails, CDN ids) and only
# bloat structured output.
_STRUCTURED_DROP = {
    "senderAvatar", "conversationAvatar", "avatar", "thumbUrl", "imageUrl", "emojiUrl", "emojiRemoteUrl",
    "videoUrl", "videoThumbUrl", "voiceUrl", "quoteThumbUrl", "coverUrl", "imageFileId", "videoFileId",
    "videoThumbFileId", "recordItem", "_rawText",
    # Raw message/record XML and packed blobs, wherever they are nested (e.g. a Favorite's originalMessage).
    "rawXml", "raw_xml", "recordXml", "record_xml", "contentXml", "content_xml", "packed_info_data", "packedInfoData",
}
_MAX_NESTING = 12


def one_line(text: Any, limit: int = MAX_CONTENT_CHARS) -> str:
    value = html.unescape(str(text or ""))
    value = re.sub(r"\s*\n\s*", " ⏎ ", value.strip())
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    if len(value) > limit:
        value = value[:limit].rstrip() + f"…(+{len(value) - limit} chars)"
    return value


def human_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _voice_seconds(value: Any) -> int:
    try:
        ms = float(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(1, round(ms / 1000)) if ms > 0 else 0


_QUOTE_TYPE_LABELS = {"3": "[image]", "47": "[sticker]", "43": "[video]", "62": "[video]", "34": "[voice]"}
# `datatype` of items inside a forwarded chat history (recorditem).
_RECORD_TYPE_LABELS = {
    "2": "[image]", "3": "[voice]", "4": "[video]", "5": "[link]", "6": "[location]", "8": "[file]",
    "17": "[chat history]", "19": "[mini program]", "22": "[channels video]", "23": "[channels video]",
}


def _record_items(record_xml: str, limit: int = 4) -> tuple[int, list[str]]:
    """Summarise a forwarded chat-history `recorditem` payload."""

    if not record_xml:
        return 0, []
    text = html.unescape(record_xml)
    items = re.findall(r"<dataitem\b.*?</dataitem>", text, flags=re.IGNORECASE | re.DOTALL)
    lines = []
    for item in items[:limit]:
        name = re.search(r"<sourcename>(.*?)</sourcename>", item, flags=re.IGNORECASE | re.DOTALL)
        desc = re.search(r"<datadesc>(.*?)</datadesc>", item, flags=re.IGNORECASE | re.DOTALL)
        title = re.search(r"<datatitle>(.*?)</datatitle>", item, flags=re.IGNORECASE | re.DOTALL)
        kind = re.search(r'datatype="(\d+)"', item)
        label = _RECORD_TYPE_LABELS.get(kind.group(1) if kind else "", "[media]")
        body = (desc.group(1) if desc else "") or (title.group(1) if title else "") or label
        body = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", body, flags=re.DOTALL)
        who = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", name.group(1) if name else "").strip()
        lines.append(f"{who}: {one_line(body, 80)}" if who else one_line(body, 80))
    return len(items), lines


_RECORD_IMAGE_FORMATS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif"}
_RECORD_VIDEO_FORMATS = {"mp4", "mov", "m4v", "avi", "mkv", "webm"}


def record_item_kind(data_type: str, data_format: str) -> str:
    """image | video | file | voice | sticker | link | chatHistory | location | other, for a forwarded item."""

    fmt = str(data_format or "").strip().lower().lstrip(".")
    by_type = {"2": "image", "4": "video", "8": "file", "3": "voice", "47": "sticker", "37": "sticker",
               "5": "link", "17": "chatHistory", "6": "location"}
    if data_type in by_type:
        return by_type[data_type]
    if fmt in _RECORD_IMAGE_FORMATS:
        return "image"
    if fmt in _RECORD_VIDEO_FORMATS:
        return "video"
    return "other"


def record_items_full(record_xml: str, limit: int = 200) -> list[dict[str, str]]:
    """All items of a forwarded chat-history payload (for the single-message and media tools).

    Items are numbered by their position here (1-based in tool output); the
    media tools take that number as `item`.
    """

    if not record_xml:
        return []
    text = html.unescape(record_xml)
    out = []
    for item in re.findall(r"<dataitem\b.*?</dataitem>", text, flags=re.IGNORECASE | re.DOTALL)[:limit]:
        def tag(name: str) -> str:
            match = re.search(rf"<{name}>(.*?)</{name}>", item, flags=re.IGNORECASE | re.DOTALL)
            raw = match.group(1) if match else ""
            return re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.DOTALL).strip()

        kind = re.search(r'datatype="(\d+)"', item)
        data_type = kind.group(1) if kind else ""
        data_format = tag("datafmt")
        text = tag("datadesc") or tag("datatitle")
        out.append(
            {
                "sender": tag("sourcename"),
                "time": tag("sourcetime"),
                "text": text or _RECORD_TYPE_LABELS.get(data_type, "[media]"),
                "dataType": data_type,
                "kind": record_item_kind(data_type, data_format),
                "title": tag("datatitle"),
                "format": data_format,
                "size": tag("datasize"),
                "duration": tag("duration"),
                "fullmd5": tag("fullmd5").lower(),
                "thumbfullmd5": tag("thumbfullmd5").lower(),
                "md5": tag("md5").lower(),
                "fromnewmsgid": tag("fromnewmsgid"),
                "srcMsgCreateTime": tag("srcMsgCreateTime"),
            }
        )
    return out


def render_content(m: dict[str, Any]) -> str:
    """Render a message's content by type (no time, sender or citation), with fork overlay markers."""

    return _render_body(m) + _overlay_markers(m)


def _overlay_markers(m: dict[str, Any]) -> str:
    """Markers for fork-only state (docs/fork/local-edits.md), so an agent never takes it for WeChat's text."""

    out = ""
    original = m.get("revokedOriginal")
    if isinstance(original, dict):
        out += f" [revoked; original: {one_line(_render_body(original), 600)}]"
    if m.get("localOnly"):
        out += " [locally added]"
    elif isinstance(m.get("localEdit"), dict):
        out += " [locally edited]"
    if isinstance(m.get("localHidden"), dict):
        out += " [hidden locally]"
    note = m.get("localNote")
    if isinstance(note, dict) and str(note.get("text") or "").strip():
        out += f" [local note: {one_line(note.get('text'), 300)}]"
    return out


def _render_body(m: dict[str, Any]) -> str:
    rt = str(m.get("renderType") or "text")
    content = str(m.get("content") or "")
    title = str(m.get("title") or "")
    url = str(m.get("url") or "")

    if rt == "text":
        return one_line(content)
    if rt == "quote":
        quoted_who = one_line(m.get("quoteTitle") or "", 40) or "a message"
        quoted = str(m.get("quoteContent") or "")
        quoted = _QUOTE_TYPE_LABELS.get(str(m.get("quoteType") or ""), "") or one_line(quoted, MAX_QUOTE_CHARS)
        return f"{one_line(content)} (replying to {quoted_who}: \"{quoted}\")"
    if rt == "image":
        return "[image]"
    if rt == "emoji":
        return "[sticker]"
    if rt == "video":
        return "[video]"
    if rt == "voice":
        seconds = _voice_seconds(m.get("voiceLength"))
        label = f"[voice {seconds}s]" if seconds else "[voice]"
        transcript = str(m.get("voiceTranscript") or "").strip()
        if transcript:
            return f"{label} transcript: \"{one_line(transcript, 600)}\""
        return f"{label} (no transcript yet)"
    if rt == "file":
        name = title or re.sub(r"^\[文件\]\s*", "", content)
        size = human_size(m.get("fileSize") or m.get("size"))
        return f"[file: {one_line(name, 160)}{', ' + size if size else ''}]"
    if rt == "link":
        kind = str(m.get("linkType") or "")
        source = one_line(m.get("from") or "", 40)
        label = "mini program" if kind == "mini_program" else ("channels video" if "finder" in kind else "link")
        desc = one_line(content, 200) if content and content != title else ""
        parts = [f"[{label}: {one_line(title or content, 200)}"]
        if source:
            parts.append(f" — {source}")
        parts.append("]")
        if desc:
            parts.append(f" {desc}")
        if url:
            parts.append(f" <{url[:300]}>")
        return "".join(parts)
    if rt == "chatHistory":
        count, preview = _record_items(str(m.get("recordItem") or ""))
        head = f"[forwarded chat history: {one_line(title or content or 'chat record', 120)}"
        head += f", {count} messages]" if count else "]"
        return head + (" " + " | ".join(preview) if preview else "")
    if rt == "transfer":
        amount = str(m.get("amount") or "").strip()
        status = str(m.get("transferStatus") or "").strip()
        memo = one_line(content, 120) if content and content not in {amount, status} else ""
        bits = [b for b in (amount, status, f"memo: {memo}" if memo else "") if b]
        return f"[transfer {', '.join(bits)}]" if bits else "[transfer]"
    if rt == "redPacket":
        wish = one_line(content or title, 120)
        return f"[red packet: {wish}]" if wish else "[red packet]"
    if rt == "location":
        place = one_line(m.get("locationPoiname") or "", 120)
        label = one_line(m.get("locationLabel") or "", 200)
        lat, lng = m.get("locationLat"), m.get("locationLng")
        coords = f" ({lat}, {lng})" if lat not in (None, "") and lng not in (None, "") else ""
        text = ", ".join(p for p in (place, label) if p) or one_line(content, 200)
        return f"[location: {text}{coords}]"
    if rt == "voip":
        kind = "video call" if str(m.get("voipType") or "") == "video" else "voice call"
        return f"[{kind}: {one_line(content or 'call', 80)}]"
    if rt == "system":
        return f"[system] {one_line(content, 400)}"
    return one_line(content) or f"[{rt}]"


def sender_label(m: dict[str, Any], *, chat_name: str = "") -> str:
    if m.get("isSent"):
        return SELF_LABEL
    if str(m.get("renderType") or "") == "system":
        return "system"
    name = str(m.get("senderDisplayName") or "").strip()
    if name:
        return one_line(name, 40)
    if chat_name and not str(m.get("username") or "").endswith("@chatroom"):
        return one_line(chat_name, 40)
    return str(m.get("senderUsername") or "?")


def message_line(
    m: dict[str, Any],
    session_username: str,
    *,
    chat_name: str = "",
    show_chat: bool = False,
    show_date: bool = True,
) -> str:
    when = format_ts(m.get("createTime"))
    if not show_date and when:
        when = when[11:]
    prefix = f"[{one_line(chat_name, 40)}] " if show_chat and chat_name else ""
    who = sender_label(m, chat_name=chat_name)
    ref = message_ref(session_username, str(m.get("id") or ""))
    if str(m.get("renderType") or "") == "system":
        return f"{prefix}{when} {render_content(m)} {ref}"
    return f"{prefix}{when} {who}: {render_content(m)} {ref}"


def render_messages(
    messages: Iterable[dict[str, Any]],
    session_username: str,
    *,
    chat_name: str = "",
) -> str:
    """Lines grouped under day headers, which keeps each line short."""

    lines: list[str] = []
    current_day: Optional[str] = None
    for m in messages:
        stamp = format_ts(m.get("createTime"))
        day = stamp[:10]
        if day and day != current_day:
            lines.append(f"--- {day} ---")
            current_day = day
        lines.append(message_line(m, session_username, chat_name=chat_name, show_date=False))
    return "\n".join(lines)


def _compact_value(key: str, value: Any, depth: int) -> Any:
    if isinstance(value, dict):
        if depth >= _MAX_NESTING:
            return "…(nested data omitted)"
        if key == "localEdit":  # tools see the overlaid text, not what it replaced
            value = {k: v for k, v in value.items() if k != "originalContent"}
        out = {}
        for k, v in value.items():
            if k in _STRUCTURED_DROP:
                continue
            v = _compact_value(str(k), v, depth + 1)
            if v not in (None, "", [], {}):
                out[k] = v
        return out
    if isinstance(value, (list, tuple)):
        if depth >= _MAX_NESTING:
            return "…(nested data omitted)"
        return [_compact_value(key, v, depth + 1) for v in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "…"
    return value


def compact_item(item: dict[str, Any], *, drop: Iterable[str] = ()) -> dict[str, Any]:
    """Drop empty, presentation-only and raw (XML) fields from a raw API item, at every nesting level.

    `drop` names extra fields to leave out of the item itself (top level).
    """

    skip = _STRUCTURED_DROP | set(drop)
    out: dict[str, Any] = {}
    for key, value in item.items():
        if key in skip:
            continue
        value = _compact_value(str(key), value, 1)
        if value in (None, "", [], {}):
            continue
        out[key] = value
    return out


def scrub_structured(value: Any) -> Any:
    """Structured tool output with raw and presentation-only fields removed at every depth (MCP boundary)."""

    return _compact_value("", value, 0)
