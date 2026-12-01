"""Turn one chat's messages into conversation chunks (pure, no IO).

A chunk is a run of consecutive messages of one chat, split where the
conversation pauses (time gap) and capped in size, rendered as
``sender: text`` lines. Chunking is deterministic from the start of a chat, so
appending messages only changes the last chunk(s); unchanged chunks keep the
same text and their embeddings can be reused.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# Placeholder bodies such as "[图片]", "[语音 3秒]", "[Location]" carry no meaning.
_PLACEHOLDER_RE = re.compile(r"^\[[^\[\]]{1,16}\]$")
_WS_RE = re.compile(r"\s+")

# Render types whose content is media, money or system noise.
_SKIP_RENDER_TYPES = frozenset({"system", "image", "video", "emoji", "voip", "transfer", "redPacket"})

# local_type values never indexed; filtering them in SQL avoids parsing ~600k rows.
SKIP_LOCAL_TYPES = (3, 43, 47, 50, 62, 10000, 10002, 266287972401)


@dataclass(frozen=True)
class ChunkingConfig:
    gap_seconds: int = 1800
    max_chars: int = 360
    max_messages: int = 30
    # Messages repeated at the start of the next chunk after a size split.
    overlap_messages: int = 2
    # Chunks whose message bodies total fewer characters are dropped ("ok", "嗯").
    min_content_chars: int = 4
    max_line_chars: int = 300
    max_label_chars: int = 12


@dataclass(frozen=True)
class ChatMessage:
    msg_id: str
    create_time: int
    sort_seq: int
    sender: str
    label: str
    text: str


@dataclass
class Chunk:
    lines: list[str] = field(default_factory=list)
    messages: list[ChatMessage] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def text_hash(self) -> str:
        return hashlib.sha1(self.text.encode("utf-8")).hexdigest()

    @property
    def senders(self) -> list[str]:
        return list(dict.fromkeys(m.sender for m in self.messages if m.sender))

    @property
    def msg_ids(self) -> list[str]:
        return [m.msg_id for m in self.messages]

    @property
    def first_time(self) -> int:
        return self.messages[0].create_time

    @property
    def last_time(self) -> int:
        return self.messages[-1].create_time


def normalize_text(value: Any, *, max_chars: int) -> str:
    text = _WS_RE.sub(" ", str(value or "")).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _meaningful(value: Any) -> str:
    text = _WS_RE.sub(" ", str(value or "")).strip()
    if not text or _PLACEHOLDER_RE.match(text):
        return ""
    return text


def message_text(hit: dict[str, Any], *, voice_transcript: str = "", max_chars: int = 300) -> Optional[str]:
    """Searchable body of one parsed message (`chat_helpers._row_to_search_hit` output).

    Returns None for messages that carry no searchable text.
    """

    render_type = str(hit.get("renderType") or "text")
    if render_type == "voice":
        transcript = _meaningful(voice_transcript)
        return normalize_text(f"[语音] {transcript}", max_chars=max_chars) if transcript else None
    if render_type in _SKIP_RENDER_TYPES:
        return None

    content = _meaningful(hit.get("content"))
    title = _meaningful(hit.get("title"))
    body = ""
    if render_type == "quote":
        quoted = _meaningful(hit.get("quoteContent"))
        if content and quoted:
            who = _meaningful(hit.get("quoteTitle"))
            body = f"{content} 〔引用{(' ' + who) if who else ''}: {quoted}〕"
        else:
            body = content
    elif render_type == "link":
        body = f"[链接] {title}" if title else ""
        if content and content != title:
            body = f"{body} — {content}" if body else f"[链接] {content}"
    elif render_type == "file":
        body = f"[文件] {title}" if title else ""
    elif render_type == "chatHistory":
        body = f"[聊天记录] {title}: {content}" if content else ""
    elif render_type == "location":
        place = _meaningful(hit.get("locationPoiname")) or _meaningful(hit.get("locationLabel")) or content
        body = f"[位置] {place}" if place else ""
    else:
        body = content or title
    body = normalize_text(body, max_chars=max_chars)
    return body or None


def _label(value: str, config: ChunkingConfig) -> str:
    label = normalize_text(value, max_chars=config.max_label_chars + 1)
    return label[: config.max_label_chars] or "?"


def chunk_messages(messages: Iterable[ChatMessage], config: Optional[ChunkingConfig] = None) -> list[Chunk]:
    """Split messages (already in chat order) into chunks."""

    cfg = config or ChunkingConfig()
    chunks: list[Chunk] = []
    current: list[ChatMessage] = []
    current_chars = 0
    fresh = 0  # messages in `current` not carried over from the previous chunk

    def line_of(m: ChatMessage) -> str:
        return f"{_label(m.label, cfg)}: {m.text}"

    def emit(items: list[ChatMessage]) -> None:
        if sum(len(m.text) for m in items) < cfg.min_content_chars:
            return
        chunks.append(Chunk(lines=[line_of(m) for m in items], messages=list(items)))

    for msg in messages:
        line_len = len(line_of(msg)) + 1
        if current and msg.create_time - current[-1].create_time > cfg.gap_seconds:
            if fresh:
                emit(current)
            current, current_chars, fresh = [], 0, 0
        elif current and (current_chars + line_len > cfg.max_chars or len(current) >= cfg.max_messages):
            if fresh:
                emit(current)
            carry = current[-cfg.overlap_messages :] if cfg.overlap_messages > 0 else []
            carry_chars = sum(len(line_of(m)) + 1 for m in carry)
            if carry and carry_chars + line_len > cfg.max_chars:
                carry, carry_chars = [], 0
            current, current_chars, fresh = list(carry), carry_chars, 0
        current.append(msg)
        current_chars += line_len
        fresh += 1
    if current and fresh:
        emit(current)
    return chunks
