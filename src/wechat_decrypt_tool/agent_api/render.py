"""Compact, model-friendly text for WeChat messages and other records.

One line per message: `<local time> <sender>: <content> [[msg:<session>|<id>]]`.
Non-text messages become short bracketed placeholders that keep the useful
fields (file name and size, link title and URL, amount and status, place, call
duration, voice transcript, what a quote replies to, ...).
"""

from __future__ import annotations

import html
import math
import re
from decimal import ROUND_HALF_UP, Decimal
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
    """Summarise a forwarded chat-history `recorditem` payload (structured parse; RecordError if unreadable)."""

    if not record_xml:
        return 0, []
    count, items = project_displayed_record(record_xml, limit)
    lines = []
    for r in items:
        who, text = r["shown"].get("sender", ""), one_line(shown_item_text(r["kind"], r["shown"]), 80)
        lines.append(f"{who}: {text}" if who else text)
    return count, lines


_SHOWN_MEDIA_LABELS = {"image": "picture", "emoji": "sticker", "video": "video", "voice": "voice"}


def shown_item_text(kind: str, shown: dict[str, str]) -> str:
    """One line for a forwarded item, built only from what the chat window shows (`window_presentation`)."""

    render = shown.get("renderType", "")
    if render == "file":  # the window's file card: the name and the size it prints
        size = f", {shown['size']}" if shown.get("size") else ""
        return f"[file: {one_line(shown.get('title', ''), 160)}{size}]"
    if kind == "file":  # a file the window shows another way (a link card): only that it is a file
        return "[file]"
    if render == "chatHistory":
        return f"[chat history: {one_line(shown.get('title', ''), 120)}]" + (f" {one_line(shown['text'], 300)}" if shown.get("text") else "")
    if render == "link":
        return f"[link: {one_line(shown.get('title', ''), 160)}]" + (f" {one_line(shown['text'], 300)}" if shown.get("text") else "")
    if render in _SHOWN_MEDIA_LABELS:
        extra = f" {shown['length']}" if shown.get("length") else f" {shown['seconds']}s" if shown.get("seconds") else ""
        return f"[{_SHOWN_MEDIA_LABELS[render]}{extra}]"
    return one_line(shown.get("text", ""), 500)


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


class RecordError(ValueError):
    """The forwarded-history payload is not a well-formed `recordinfo/datalist/dataitem` tree (or is over a limit)."""


RECORD_XML_MAX_CHARS = 4 * 1024 * 1024
RECORD_MAX_DEPTH = 64
RECORD_MAX_ELEMENTS = 200_000
# Fields read from an item: only from the item's own child elements, by these exact (case-sensitive) names,
# the names the chat window reads (frontend/lib/chat/chat-history.js).
_RECORD_FIELDS = {"sourcename", "sourcetime", "datadesc", "datatitle", "datafmt", "datasize", "duration",
                  "fullmd5", "thumbfullmd5", "md5", "emoticonmd5", "emojiMd5", "fromnewmsgid", "srcMsgCreateTime"}
# Fields that bind an item to a file: given twice in one item, they are ambiguous and left empty.
_RECORD_BINDING_FIELDS = {"fullmd5", "thumbfullmd5", "md5", "emoticonmd5", "emojiMd5", "emojiitem.md5", "datatitle", "datasize"}


# --------------------------------------------------------------------------- what the chat window lists
#
# A Python projection of frontend/lib/chat/chat-history.js `parseChatHistoryRecord` (the chat window's
# forwarded-history list), step for step: the same input normalisation, the same choice of list, the same
# item children, the same field lookups (a direct child first, else the first descendant of that name;
# its whole text content, trimmed like JavaScript's String.trim). Used to show items and to check that what
# the app lists is what the stored record says; never to choose a file. tests/fixtures/chat_history_projection.json
# runs through both this and the JavaScript parser (tests/test_agent_seventh_review.py,
# frontend/tests/chat-history-projection.test.js).

_JS_WHITESPACE = ("\t\n\x0b\x0c\r              "
                  "    　﻿")
_FRONTEND_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F]")
_FRONTEND_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#[0-9]+;|#x[0-9a-fA-F]+;)")
_FRONTEND_CHAR_REF_RE = re.compile(r"&#(?:x([0-9a-fA-F]+)|([0-9]+));")


def _xml_char_ref(match: "re.Match[str]") -> str:
    """chat-history.js replaceInvalidCharRef: a character reference to a character XML does not allow
    (control characters other than tab, line feed and carriage return; surrogates; U+FFFE, U+FFFF; beyond
    U+10FFFF) becomes U+FFFD; any other is kept as it is. Over 8 significant digits is beyond U+10FFFF (not
    parsed further). One character that is not markup, quote or space, and no element name the window or the
    strict parse reads contains it, so this cannot make, join or rename an element."""

    hex_digits, dec_digits = match.group(1), match.group(2)
    digits = (hex_digits if hex_digits is not None else dec_digits).lstrip("0") or "0"
    if len(digits) > 8:
        return "\ufffd"
    code = int(digits, 16 if hex_digits is not None else 10)
    allowed = (code in (0x9, 0xA, 0xD) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD
               or 0x10000 <= code <= 0x10FFFF)
    return match.group(0) if allowed else "\ufffd"


def _js_trim(value: str) -> str:
    return str(value or "").strip(_JS_WHITESPACE)


class _Node:
    __slots__ = ("name", "attrs", "children", "parent")

    def __init__(self, name: str, attrs: dict[str, str], parent: Optional["_Node"]):
        self.name, self.attrs, self.children, self.parent = name, attrs, [], parent


def _dom(text: str) -> _Node:
    """A small element tree (text kept as str children) parsed by expat with DTDs refused and caps."""

    from .file_text import Refused, parse_xml

    top = _Node("", {}, None)
    stack = [top]
    count = {"elements": 0}

    def start(name: str, attrs: dict[str, str]) -> None:
        count["elements"] += 1
        if count["elements"] > RECORD_MAX_ELEMENTS or len(stack) > RECORD_MAX_DEPTH:
            raise RecordError("The forwarded chat history is too large or too deeply nested to read.")
        if name == "parsererror":  # chat-history.js lists nothing for a document holding one
            raise RecordError("The app cannot display this forwarded chat history (it holds a parsererror element).")
        node = _Node(name, attrs, stack[-1])
        stack[-1].children.append(node)
        stack.append(node)

    def end(_name: str) -> None:
        stack.pop()

    def chars(data: str) -> None:
        stack[-1].children.append(data)

    try:
        # Namespaces refused: the browser matches qualified tag names, expat would expand them.
        parse_xml(text.encode("utf-8"), start=start, end=end, chars=chars, encoding="UTF-8", refuse_namespaces=True)
    except Refused as exc:
        raise RecordError(f"The app cannot display this forwarded chat history ({_reason(exc)}).") from exc
    roots = [c for c in top.children if isinstance(c, _Node)]
    if len(roots) != 1:
        raise RecordError("The app cannot display this forwarded chat history.")
    return roots[0]


def _reason(exc: Exception) -> str:
    return "it declares an XML namespace" if "namespace" in str(exc) else "not well-formed XML"


def _elements(node: _Node):
    """Descendant elements of `node` in document order (not `node` itself)."""

    stack = [c for c in reversed(node.children) if isinstance(c, _Node)]
    while stack:
        el = stack.pop()
        yield el
        stack.extend(c for c in reversed(el.children) if isinstance(c, _Node))


def _text_content(node: _Node) -> str:
    parts: list[str] = []
    stack: list[Any] = list(reversed(node.children))
    while stack:
        c = stack.pop()
        if isinstance(c, str):
            parts.append(c)
        else:
            stack.extend(reversed(c.children))
    return "".join(parts)


def _get_text(node: _Node, tag: str) -> str:
    """chat-history.js getText: the direct child named `tag` if any, else the first such descendant."""

    first = None
    for el in _elements(node):
        if el.name == tag:
            if el.parent is node:
                return _js_trim(_text_content(el))
            if first is None:
                first = el
    return _js_trim(_text_content(first)) if first is not None else ""


def _closest_by_tag(node: Optional[_Node], tag: str) -> Optional[_Node]:
    while node is not None:
        if node.name.lower() == tag:
            return node
        node = node.parent
    return None


_IMAGE_FMTS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif"}
_AUDIO_FMTS = {"silk", "amr", "aud", "mp3", "wav", "m4a", "aac", "ogg", "opus"}
_VIDEO_FMTS = {"mp4", "mov", "m4v", "avi", "mkv", "webm"}
_MD5_LIKE_RE = re.compile(r"[0-9a-fA-F]{32}")


def _window_item(node: _Node) -> dict[str, str]:
    """One item as parseChatHistoryRecord builds it (the fields it reads, its renderType, title and content)."""

    def text(tag: str) -> str:
        return _get_text(node, tag)

    datatype = _js_trim(node.attrs.get("datatype") or text("datatype"))
    datatitle, datadesc, datafmt = text("datatitle"), text("datadesc"), text("datafmt")
    fullmd5 = text("fullmd5")
    md5 = text("md5") or text("emoticonmd5") or text("emojiMd5")
    link = re.sub(r"\s+", "", text("link") or text("dataurl") or text("url"))
    content = datatitle or datadesc
    if not content:
        content = ("[视频]" if datatype == "4" else "[图片]" if datatype in {"2", "3"} else "[表情]" if datatype in {"47", "37"}
                   else f"[消息 {datatype}]" if datatype else "[消息]")
    fmt = _js_trim(datafmt).lower()
    fmt = fmt[1:] if fmt.startswith(".") else fmt
    if datatype == "17":
        render = "chatHistory"
    elif datatype == "5" or link:
        render = "link"
    elif datatype == "8":  # a file is a file card, whatever its format or checksum says
        render = "file"
    elif datatype == "4" or fmt in _VIDEO_FMTS:
        render = "video"
    elif datatype == "3" or fmt in _AUDIO_FMTS:
        render = "voice"
    elif datatype in {"47", "37"}:
        render = "emoji"
    elif datatype in {"2", "3"} or fmt in _IMAGE_FMTS or (datatype != "1" and _MD5_LIKE_RE.fullmatch(fullmd5)):
        render = "image"
    elif _MD5_LIKE_RE.fullmatch(md5) and "表情" in content:
        render = "emoji"
    else:
        render = "text"
    title = url = ""
    if render == "chatHistory":
        title, content = datatitle or content or "聊天记录", datadesc or ""
    elif render == "link":
        url = link or re.sub(r"\s+", "", text("externurl"))
        title = datatitle or content or ""
        clean_desc = _js_trim(re.sub("[\u3164\u2800]", "", datadesc))
        clean_title = _js_trim(re.sub("[\u3164\u2800]", "", title))
        content = "" if not clean_desc or (clean_title and clean_desc == clean_title) else _js_trim(datadesc)
    elif render == "file":
        title = datatitle
    return {
        "datatype": datatype, "sourcename": text("sourcename"), "sourcetime": text("sourcetime"), "datafmt": datafmt,
        "duration": text("duration"), "datasize": text("datasize"), "fullmd5": fullmd5, "thumbfullmd5": text("thumbfullmd5"),
        "md5": md5, "fromnewmsgid": text("fromnewmsgid"), "srcMsgCreateTime": text("srcMsgCreateTime"),
        "renderType": render, "title": title, "content": content, "url": url,
        # read by the window but not in its output object; kept for the comparison with the stored record
        "datatitle": datatitle, "datadesc": datadesc,
    }


def window_items(record_xml: str, limit: int = 200) -> tuple[int, list[dict[str, str]]]:
    """(number of listed items, the first `limit`) exactly as the chat window lists a forwarded history."""

    count, items, _is_chat_room = window_record(record_xml, limit)
    return count, items


def window_record(record_xml: str, limit: int = 200) -> tuple[int, list[dict[str, str]], bool]:
    """(number of listed items, the first `limit`, its `isChatRoom` flag) for a forwarded history.

    Follows parseChatHistoryRecord: trimmed input; `&#x20;` -> space; control characters removed; a
    character reference to a character XML does not allow -> U+FFFD (`_xml_char_ref`); an `&` that starts
    none of `&amp; &lt; &gt; &quot; &apos; &#N; &#xN;` becomes `&amp;` (inside CDATA too); parsed as XML (a
    parse error lists nothing: RecordError here). Each step is one regular-expression pass. (Removing a raw
    control character is upstream's and could join two halves of a broken tag; the strict parse refuses such
    text, so nothing it shows can be confirmed or opened.) The list is the first `<datalist>` in
    document order (one whose nearest `recorditem` ancestor is the root, if the root is a `recorditem`); its
    direct `dataitem` children (tag compared case-insensitively) are the items; with no list, the root's
    direct `dataitem`s. Each field is the direct child of that name, else the first descendant of that
    name, as text content trimmed like String.trim.
    """

    xml = _js_trim(record_xml)
    if len(xml) > RECORD_XML_MAX_CHARS:
        raise RecordError("The forwarded chat history is too large to read.")
    if not xml:
        return 0, [], False
    normalized = _FRONTEND_CONTROL_RE.sub("", xml.replace("&#x20;", " "))
    normalized = _FRONTEND_AMP_RE.sub("&amp;", _FRONTEND_CHAR_REF_RE.sub(_xml_char_ref, normalized))
    root = _dom(normalized)
    lists = [el for el in _elements(root) if el.name == "datalist"]
    chosen = next((el for el in lists if _closest_by_tag(el, "recorditem") is root), None) or (lists[0] if lists else None)
    _window_list_check(root, chosen)
    holder = chosen if chosen is not None else root
    nodes = [c for c in holder.children if isinstance(c, _Node) and c.name.lower() == "dataitem"]
    is_chat_room = _get_text(root, "isChatRoom") == "1"
    return len(nodes), [_window_item(node) for node in nodes[:limit]], is_chat_room


def _window_list_check(root: _Node, chosen: Optional[_Node]) -> None:
    """Refuse shapes where the list the window shows is ambiguous (it would show the first one anyway)."""

    if sum(1 for c in root.children if isinstance(c, _Node) and c.name == "datalist") > 1:
        raise RecordError("The forwarded chat history has more than one item list; the app shows only one.")
    if chosen is not None and chosen.parent is not root:
        raise RecordError("The forwarded chat history's listed items are not its own top-level list.")


_MEDIA_PLACEHOLDERS = {"video": "[视频]", "voice": "[语音]", "emoji": "[表情]", "image": "[图片]"}
# ASCII digits only: JavaScript's \d, Number() and parseInt() do not accept other decimal digits.
_JS_DECIMAL_RE = re.compile(r"[+-]?(?:(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|Infinity)")
_JS_NON_DECIMAL_RE = re.compile(r"0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[bB][01]+")
_JS_LEADING_INT_RE = re.compile(r"[+-]?[0-9]+")
_MAX_SHOWN_SECONDS = 10**9  # longer values are not returned (the window would print them; nothing real is this long)


def _js_number(text: str) -> float:
    """JavaScript's Number(string): JS-trimmed; "" is 0; decimal, exponent, Infinity, 0x/0o/0b; else NaN."""

    s = _js_trim(text)
    if not s:
        return 0.0
    if len(s) > 64:
        return float("nan")
    if _JS_NON_DECIMAL_RE.fullmatch(s):
        return float(int(s[2:], {"x": 16, "o": 8, "b": 2}[s[1].lower()]))
    if _JS_DECIMAL_RE.fullmatch(s):
        return float(s.replace("Infinity", "inf"))
    return float("nan")


def _window_voice_seconds(duration: str) -> int:
    """formatters.js getVoiceDurationInSeconds(voiceDuration), the number MessageContent.vue shows: the
    duration in milliseconds (Number()), not finite or <= 0 -> 0, else max(1, Math.round(ms / 1000)).
    0 (the window would print 0") and anything over _MAX_SHOWN_SECONDS are not returned."""

    value = _js_number(duration)
    if not math.isfinite(value) or value <= 0:
        return 0
    seconds = max(1, math.floor(value / 1000 + 0.5))  # Math.round: halves round up
    return seconds if seconds <= _MAX_SHOWN_SECONDS else 0


def _video_length(duration: str) -> str:
    """chat-history.js formatChatHistoryVideoDuration(videoDuration), shown by ChatHistoryFloatingWindows.vue
    when videoDuration is not empty: seconds = max(0, parseInt(trimmed, 10) || 0) -> "m:ss". A length of 0
    (the window would print 0:00) or over _MAX_SHOWN_SECONDS is not returned."""

    text = _js_trim(duration)
    match = _JS_LEADING_INT_RE.match(text[:64]) if text else None
    total = max(0, int(match.group(0))) if match else 0
    if total <= 0 or total > _MAX_SHOWN_SECONDS:
        return ""
    return f"{total // 60}:{total % 60:02d}"


def _js_to_fixed_2(value: float) -> str:
    """Number.prototype.toFixed(2) for a finite non-negative value below 1e21: the exact binary value
    rounded to 2 places, a tie going to the larger (Python's own formatting would round a tie to even)."""

    return str(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


_WINDOW_FILE_SIZE_RE = re.compile(r"[0-9]{1,15}")


def _window_file_size(datasize: str) -> str:
    """The size the window prints on a file card: the record normaliser keeps `datasize` only when it is 1 to
    15 ASCII digits and above 0 (`fileSize`), and formatters.js formatFileSize prints it: under 1024 "N B",
    under 1 MiB "N.NN KB", else "N.NN MB". Anything else prints nothing."""

    if not _WINDOW_FILE_SIZE_RE.fullmatch(datasize) or int(datasize) <= 0:
        return ""
    value = int(datasize)
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{_js_to_fixed_2(value / 1024)} KB"
    return f"{_js_to_fixed_2(value / 1024 / 1024)} MB"


def window_presentation(w: dict[str, str]) -> dict[str, str]:
    """What the chat window shows for one item (ChatHistoryFloatingWindows.vue after the record normaliser).

    - every row: the time and the sender's name (as WeChat's own history view does, group or not);
    - nested history: its title (else "聊天记录") and up to four non-empty lines of its description;
    - link: its title (else its content, its url, "链接") and its content;
    - file: the file card's name (its title, else its content, else "文件") and the size it prints
      (`size`, `_window_file_size`);
    - picture, sticker, video, voice: the media, so only the placeholder here ([图片] [表情] [视频] [语音]),
      plus a video's length as the window prints it (`length`, "m:ss") and a voice message's whole seconds
      (`seconds`), computed by ports of the window's formatters, never the stored text;
    - anything else (text, locations, cards...): its content (the title, else the description).
    Nothing else is returned to an agent; the raw fields stay private for binding and comparison.
    """

    render, content = w["renderType"], w["content"]
    shown: dict[str, str] = {"renderType": render, "time": w["sourcetime"]}
    if w["sourcename"]:
        shown["sender"] = w["sourcename"]
    placeholder = _MEDIA_PLACEHOLDERS.get(render)
    if render == "file":
        shown["title"] = w["title"] or content or "文件"
        if _window_file_size(w["datasize"]):
            shown["size"] = _window_file_size(w["datasize"])
    elif render == "chatHistory":
        shown["title"] = w["title"] or "聊天记录"
        shown["text"] = "\n".join([line for line in (_js_trim(x) for x in re.split(r"\r?\n", _js_trim(content))) if line][:4])
    elif render == "link":
        shown["title"] = w["title"] or content or w["url"] or "链接"
        shown["text"] = content
    elif placeholder:
        shown["text"] = placeholder
        # A length only as the window formats it: never the stored text.
        if render == "voice" and _window_voice_seconds(w["duration"]):
            shown["seconds"] = _window_voice_seconds(w["duration"])
        elif render == "video" and _video_length(w["duration"]):
            shown["length"] = _video_length(w["duration"])
    else:
        shown["text"] = content
    return shown


def project_displayed_record(record_xml: str, limit: int = 200) -> tuple[int, list[dict[str, Any]]]:
    """The window's items in the tools' item shape (`_record_item`, compared with the stored record) plus
    `shown`: what the window shows for it (`window_presentation`), the only thing returned to an agent.
    RecordError when the window would list nothing or is ambiguous."""

    count, listed, _is_chat_room = window_record(record_xml, limit)
    items = []
    for w in listed:
        item: dict[str, Any] = _record_item({
            "datatype": w["datatype"], "sourcename": w["sourcename"], "sourcetime": w["sourcetime"], "datatitle": w["datatitle"],
            "datadesc": w["datadesc"], "datafmt": w["datafmt"], "duration": w["duration"], "datasize": w["datasize"],
            "fullmd5": w["fullmd5"], "thumbfullmd5": w["thumbfullmd5"], "md5": w["md5"], "fromnewmsgid": w["fromnewmsgid"],
            "srcMsgCreateTime": w["srcMsgCreateTime"],
        })
        item["shown"] = window_presentation(w)
        items.append(item)
    return count, items


def parse_record(record_xml: str, limit: int = 200) -> tuple[int, list[dict[str, str]]]:
    """Display path: the forwarded-history items the chat window lists (`project_displayed_record`)."""

    return project_displayed_record(record_xml, limit)


def _parse_record_bytes(data: bytes, limit: int) -> tuple[int, list[dict[str, str]]]:
    """Items of a record document: top-level `recordinfo/datalist/dataitem` elements and their direct fields."""

    from .file_text import Refused, parse_xml

    path: list[str] = []
    items: list[dict[str, str]] = []
    state: dict[str, Any] = {"count": 0, "elements": 0, "item": None, "field": None, "buf": [], "seen": set(), "dup": set(),
                             "lists": 0, "field_depth": 0}

    def start(name: str, attrs: dict[str, str]) -> None:
        state["elements"] += 1
        if state["elements"] > RECORD_MAX_ELEMENTS or len(path) >= RECORD_MAX_DEPTH:
            raise RecordError("The forwarded chat history is too large or too deeply nested to read.")
        lname = name.lower()
        if not path and lname != "recordinfo":
            raise RecordError("This is not a forwarded chat history.")
        if name == "parsererror":  # the chat window lists nothing for a document holding one
            raise RecordError("The forwarded chat history holds a parsererror element.")
        if name == "datalist":
            # One list, a child of the root, and the first <datalist> in the document (the one the app lists).
            if len(path) == 1:
                state["lists"] += 1
                if state["lists"] > 1:
                    raise RecordError("The forwarded chat history has more than one item list; the app shows only one.")
            elif state["lists"] == 0:
                raise RecordError("The forwarded chat history has an item list before its own.")
        path.append(lname)
        if len(path) == 3 and path[1] == "datalist" and lname == "dataitem":
            state["count"] += 1
            kind = next((v for k, v in attrs.items() if k.lower() == "datatype"), "")
            state["item"] = {"datatype": _js_trim(str(kind))} if state["count"] <= limit else None
            state["seen"], state["dup"] = set(), set()
        elif len(path) == 4 and state["item"] is not None and path[2] == "dataitem" and name in _RECORD_FIELDS:
            state["field"], state["buf"], state["field_depth"] = name, [], 4
        elif (len(path) == 5 and state["item"] is not None and path[2] == "dataitem" and path[3] == "emojiitem"
              and name == "md5"):
            # A sticker keeps its md5 in the item's own <emojiitem> (dataitem/emojiitem/md5).
            state["field"], state["buf"], state["field_depth"] = "emojiitem.md5", [], 5

    def end(_name: str) -> None:
        lname = path.pop()
        if state["field"] is not None and len(path) + 1 == state["field_depth"]:
            field = state["field"]
            state["field"] = None
            if field in state["seen"]:
                state["dup"].add(field)
            else:
                state["seen"].add(field)
                state["item"][field] = _js_trim("".join(state["buf"]))
        elif len(path) == 2 and lname == "dataitem" and state["item"] is not None:
            item = state["item"]
            for field in state["dup"] & _RECORD_BINDING_FIELDS:
                item[field] = ""
            items.append(_record_item(item))
            state["item"] = None

    def chars(text: str) -> None:
        if state["field"] is not None and len(path) == state["field_depth"]:  # text directly inside the field element
            state["buf"].append(text)

    try:
        # Namespaces refused, as for the window's list (`_dom`): the browser matches qualified names.
        parse_xml(data, start=start, end=end, chars=chars, encoding="UTF-8", refuse_namespaces=True)
    except Refused as exc:
        detail = "declares an XML namespace" if "namespace" in str(exc) else "is not well-formed XML"
        raise RecordError(f"The forwarded chat history {detail}.") from exc
    return state["count"], items


def parse_record_document(document: str, limit: int = 200) -> tuple[int, list[dict[str, str]]]:
    """Binding path: a record document exactly as stored, parsed strictly (no repairs, no unescaping).

    The document must be `<recordinfo>` with `<datalist>` children holding `<dataitem>` elements (DTDs and
    entity declarations refused; size, depth and element count capped). An item's number is its position
    among those top-level `dataitem`s; its type is the `datatype` attribute; every field is the text directly
    inside that item's own child element of that name. Anything deeper (a nested forwarded record, markup in
    a description) and anything that is text (CDATA, escaped tags) is never a field; a binding field given
    twice in one item counts as missing. Raises RecordError when the document is not exactly that.
    """

    if len(document) > RECORD_XML_MAX_CHARS:
        raise RecordError("The forwarded chat history is too large to read.")
    return _parse_record_bytes(document.strip().encode("utf-8"), limit)


_SENDER_PREFIX_RE = re.compile(r"[A-Za-z0-9_@.\-]{1,128}:\n")


def record_from_message(message_xml: str) -> str:
    """Binding path: the record document inside a stored chat-history message, as WeChat stored it.

    The stored text (a group message starts with `<sender>:` and a newline) must be one well-formed `<msg>`
    with exactly one `<appmsg>` element in the whole message, a direct child of `<msg>`, and exactly one
    `<recorditem>` element in the whole message, a direct child of that `<appmsg>`; that `<appmsg>` must also
    have exactly one direct `<type>` child, 19. The `<recorditem>` must hold only text: a CDATA section or
    escaped text. That text, as the XML parser hands it over (decoded exactly once), is the record document.
    Anything else, or anything not well-formed, raises RecordError. (That the app displays this same record
    is checked separately, by comparing items: `tools/messages.stored_forwarded_items`.)
    """

    from .file_text import Refused, parse_xml

    text = str(message_xml or "")
    if len(text) > RECORD_XML_MAX_CHARS:
        raise RecordError("The forwarded chat history is too large to read.")
    text = text.lstrip("﻿")
    prefix = _SENDER_PREFIX_RE.match(text)
    if prefix:
        text = text[prefix.end():]
    data = text.encode("utf-8")
    path: list[str] = []
    record: list[str] = []
    kind: list[str] = []
    seen = {"recorditem": 0, "type": 0, "appmsg": 0, "elements": 0}

    def start(name: str, _attrs: dict[str, str]) -> None:
        seen["elements"] += 1
        if seen["elements"] > RECORD_MAX_ELEMENTS or len(path) >= RECORD_MAX_DEPTH:
            raise RecordError("The stored message is too large or too deeply nested to read.")
        if not path and name != "msg":
            raise RecordError("The stored message is not a chat-history message.")
        if path == ["msg", "appmsg", "recorditem"]:
            raise RecordError("The stored forwarded record mixes text and markup.")
        if name == "appmsg":
            seen["appmsg"] += 1
            if path != ["msg"]:
                raise RecordError("The stored message's <appmsg> is not directly under <msg>.")
        elif name == "recorditem":
            seen["recorditem"] += 1
            if path != ["msg", "appmsg"]:
                raise RecordError("The stored message's <recorditem> is not directly under its <appmsg>.")
        path.append(name)
        if path == ["msg", "appmsg", "type"]:
            seen["type"] += 1

    def end(_name: str) -> None:
        path.pop()

    def chars(data: str) -> None:
        if path == ["msg", "appmsg", "recorditem"]:
            record.append(data)
        elif path == ["msg", "appmsg", "type"]:
            kind.append(data)

    try:
        parse_xml(data, start=start, end=end, chars=chars, encoding="UTF-8")
    except Refused as exc:
        raise RecordError("The stored message is not well-formed XML.") from exc
    if seen["appmsg"] != 1 or seen["type"] != 1 or "".join(kind).strip() != "19":
        raise RecordError("The stored message is not a chat-history message.")
    if seen["recorditem"] != 1:
        raise RecordError("The stored message does not hold exactly one forwarded record.")
    document = "".join(record).strip()
    if not document:
        raise RecordError("The stored forwarded record is empty.")
    return document


def stored_record_items(message_xml: str, limit: int = 200) -> list[dict[str, str]]:
    """Binding path: the items of a stored chat-history message (`record_from_message` + `parse_record_document`)."""

    return parse_record_document(record_from_message(message_xml), limit)[1]


def _record_item(f: dict[str, str]) -> dict[str, str]:
    data_type = f.get("datatype", "")
    data_format = f.get("datafmt", "")
    return {
        "sender": f.get("sourcename", ""),
        "time": f.get("sourcetime", ""),
        "text": f.get("datadesc") or f.get("datatitle") or _RECORD_TYPE_LABELS.get(data_type, "[media]"),
        "dataType": data_type,
        "kind": record_item_kind(data_type, data_format),
        "title": f.get("datatitle", ""),
        "desc": f.get("datadesc", ""),
        "format": data_format,
        "size": f.get("datasize", ""),
        "duration": f.get("duration", ""),
        "fullmd5": f.get("fullmd5", "").lower(),
        "thumbfullmd5": f.get("thumbfullmd5", "").lower(),
        # a sticker's: `md5`, else `emoticonmd5`, else `emojiMd5` (as the chat window reads them), else the md5 in
        # the item's own <emojiitem> (which the window reaches as the first `md5` below the item)
        "md5": (f.get("md5") or f.get("emoticonmd5") or f.get("emojiMd5") or f.get("emojiitem.md5") or "").lower(),
        "fromnewmsgid": f.get("fromnewmsgid", ""),
        "srcMsgCreateTime": f.get("srcMsgCreateTime", ""),
    }


def record_items_full(record_xml: str, limit: int = 200) -> list[dict[str, str]]:
    """Display path: all items of the payload the app's message parser kept (`parse_record`).

    For showing a forwarded history only. Which file or picture an item is, and which checksum it must
    match, comes from the stored message (`stored_record_items`), never from this.
    """

    if not record_xml:
        return []
    return parse_record(record_xml, limit)[1]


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
        head = f"[forwarded chat history: {one_line(title or content or 'chat record', 120)}"
        try:
            count, preview = _record_items(str(m.get("recordItem") or ""))
        except RecordError:
            return head + "; its items could not be read]"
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


_SCRUB_MAX_DEPTH = 64


def scrub_structured(value: Any, _depth: int = 0) -> Any:
    """Structured tool output with raw and presentation-only fields removed at every depth (MCP boundary).

    Only the fields named in `_STRUCTURED_DROP` (and a local edit's replaced text) are taken out; every
    other value is kept exactly: empty lists and objects, nulls, long strings.
    """

    if _depth >= _SCRUB_MAX_DEPTH and isinstance(value, (dict, list, tuple)):
        return "…(nested data omitted)"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _STRUCTURED_DROP:
                continue
            if k == "localEdit" and isinstance(v, dict):
                v = {kk: vv for kk, vv in v.items() if kk != "originalContent"}
            out[k] = scrub_structured(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [scrub_structured(v, _depth + 1) for v in value]
    return value
