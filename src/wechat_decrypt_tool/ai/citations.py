"""Citation bookkeeping: refs returned by tools vs refs used in the answer.

Tools tag messages as `[[msg:<session username>|<message id>]]`
(`agent_api.registry.MESSAGE_REF_RE`). The answer may only cite refs that a tool
actually returned; anything else is removed before the answer is shown or saved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from ..agent_api.registry import MESSAGE_REF_RE, message_ref

_SNIPPET_LIMIT = 140
_WHITESPACE = re.compile(r"\s+")
_ESCAPED_REF_RE = re.compile(r"\[\[msg:([^|\]\s\\]+)\\\|([^\]\s]+)\]\]")


@dataclass
class Ref:
    session: str
    message_id: str
    snippet: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.session, self.message_id)

    @property
    def tag(self) -> str:
        return message_ref(self.session, self.message_id)


def extract_refs(text: str) -> list[Ref]:
    """Refs in a tool result, each with its line (tag removed) as a snippet."""

    refs: list[Ref] = []
    previous = ""
    for line in str(text or "").splitlines():
        matches = list(MESSAGE_REF_RE.finditer(line))
        if not matches:
            if line.strip():
                previous = line
            continue
        snippet = _WHITESPACE.sub(" ", MESSAGE_REF_RE.sub("", line)).strip(" -|·\t")
        bare = snippet.rstrip(":：").strip()
        is_label = not bare or (snippet.endswith((":", "：")) and len(bare) <= 8 and " " not in bare)
        if is_label and previous:
            # A tag on its own line (e.g. "cite: [[msg:...]]") describes the line above.
            snippet = _WHITESPACE.sub(" ", previous).strip(" -|·\t")
        if len(snippet) > _SNIPPET_LIMIT:
            snippet = snippet[: _SNIPPET_LIMIT - 1] + "…"
        for match in matches:
            refs.append(Ref(match.group(1), match.group(2), snippet))
    return refs


class RefLedger:
    """Refs known in this turn (from tool results and earlier validated answers)."""

    def __init__(self, known: Optional[Iterable[Ref]] = None):
        self._refs: dict[tuple[str, str], Ref] = {}
        for ref in known or []:
            self.add(ref)

    def add(self, ref: Ref) -> None:
        current = self._refs.get(ref.key)
        if current is None or (not current.snippet and ref.snippet):
            self._refs[ref.key] = ref

    def add_text(self, text: str) -> int:
        refs = extract_refs(text)
        for ref in refs:
            self.add(ref)
        return len(refs)

    def get(self, session: str, message_id: str) -> Optional[Ref]:
        return self._refs.get((session, message_id))

    def __len__(self) -> int:
        return len(self._refs)


@dataclass
class ValidatedAnswer:
    text: str
    citations: list[dict[str, Any]]
    dropped: int


def validate_answer(text: str, ledger: RefLedger) -> ValidatedAnswer:
    """Keep only citations the ledger knows; number them in order of first use."""

    citations: list[dict[str, Any]] = []
    index_of: dict[tuple[str, str], int] = {}
    dropped = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal dropped
        ref = ledger.get(match.group(1), match.group(2))
        if ref is None:
            dropped += 1
            return ""
        if ref.key not in index_of:
            index_of[ref.key] = len(citations) + 1
            citations.append(
                {"index": index_of[ref.key], "session": ref.session, "id": ref.message_id, "snippet": ref.snippet}
            )
        return ref.tag

    # In a Markdown table models escape the tag's separator (`[[msg:a\|1]]`); read it as the tag it is.
    cleaned = MESSAGE_REF_RE.sub(replace, _ESCAPED_REF_RE.sub(r"[[msg:\1|\2]]", str(text or "")))
    if dropped:
        # Removing a tag can leave doubled spaces before punctuation.
        cleaned = re.sub(r"[ \t]+([，。；、,.;)）])", r"\1", cleaned)
    return ValidatedAnswer(cleaned.strip(), citations, dropped)
