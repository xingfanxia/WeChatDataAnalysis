"""Small helpers shared by the built-in tools."""

from __future__ import annotations

import re
from typing import Any, Optional

from ..registry import MESSAGE_REF_RE, ToolError

ACCOUNT_PROP = {"type": "string", "description": "Account wxid; omit for the default account."}

# Hard cap on any single tool's text output; tools page well below this.
MAX_TEXT_CHARS = 60_000


def int_arg(arguments: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    raw = arguments.get(key)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ToolError(f"`{key}` must be an integer.")
    return max(lo, min(hi, value))


def bool_arg(arguments: dict[str, Any], key: str, default: bool = False) -> bool:
    raw = arguments.get(key)
    if raw in (None, ""):
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def parse_ref(value: Any) -> tuple[str, str]:
    """Accept `[[msg:<session>|<id>]]` or `<session>|<id>`; return (session, id)."""

    text = str(value or "").strip()
    match = MESSAGE_REF_RE.search(text)
    if match:
        return match.group(1), match.group(2)
    if "|" in text:
        session, _, message_id = text.partition("|")
        session = re.sub(r"^\[*(msg:)?", "", session.strip())
        message_id = message_id.strip().rstrip("]")
        if session and message_id:
            return session, message_id
    raise ToolError("Invalid message ref. Pass the [[msg:<session>|<id>]] tag exactly as another tool returned it.")


def clip_text(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n…(output truncated at {limit} characters; use a smaller limit or page)"


def paging_footer(*, has_more: bool, next_hint: Optional[str]) -> str:
    if not has_more:
        return "(no more results)"
    return f"(more available: {next_hint})" if next_hint else "(more available)"
