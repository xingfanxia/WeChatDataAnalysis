"""Query the published index: cosine top-k, filters, hybrid fusion, snippets."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np

from .embedder import Embedder
from .store import IndexStore, PublishedIndex, decode_msg_ids, load_published

_BLOCK_ROWS = 65536
RRF_K = 60


class SearchUnavailable(Exception):
    """Index or model not ready; `code` tells the caller what to do."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Candidate:
    chunk_id: int
    score: float = 0.0
    semantic_score: Optional[float] = None
    semantic_rank: Optional[int] = None
    keyword_rank: Optional[int] = None
    keyword_msg_ids: list[str] = field(default_factory=list)


def top_k(vectors: np.ndarray, query: np.ndarray, k: int, rows: Optional[np.ndarray] = None) -> tuple[np.ndarray, np.ndarray]:
    """Brute-force cosine (vectors are normalised) over all rows or a subset."""

    q = np.asarray(query, dtype=np.float32)
    total = vectors.shape[0] if rows is None else rows.shape[0]
    if total == 0 or k <= 0:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32)
    scores = np.empty(total, dtype=np.float32)
    for start in range(0, total, _BLOCK_ROWS):
        stop = min(total, start + _BLOCK_ROWS)
        block = vectors[start:stop] if rows is None else vectors[rows[start:stop]]
        scores[start:stop] = np.asarray(block, dtype=np.float32) @ q
    k = min(k, total)
    best = np.argpartition(-scores, k - 1)[:k]
    best = best[np.argsort(-scores[best], kind="stable")]
    picked = best if rows is None else rows[best]
    return picked.astype(np.int64), scores[best]


def filter_rows(
    index: PublishedIndex,
    conn: sqlite3.Connection,
    *,
    usernames: Optional[Sequence[str]] = None,
    start_time: Optional[int] = None,
    end_time: Optional[int] = None,
    sender: Optional[str] = None,
) -> Optional[np.ndarray]:
    """Rows passing the filters, or None when no filter is set."""

    mask: Optional[np.ndarray] = None

    def narrow(m: np.ndarray) -> None:
        nonlocal mask
        mask = m if mask is None else (mask & m)

    if usernames:
        positions = {name: i for i, name in enumerate(index.chats)}
        wanted = [positions[u] for u in usernames if u in positions]
        narrow(np.isin(index.chat, np.asarray(wanted, dtype=np.int32)))
    if start_time is not None:
        narrow(index.last >= int(start_time))
    if end_time is not None:
        narrow(index.first <= int(end_time))
    if sender:
        ids = [int(r[0]) for r in conn.execute("SELECT chunk_id FROM chunk_sender WHERE sender = ?", (sender,))]
        narrow(np.isin(index.ids, np.asarray(ids, dtype=np.int64)))
    return None if mask is None else np.flatnonzero(mask)


def rrf_fuse(semantic: Sequence[Candidate], keyword: Sequence[Candidate], *, k: int = RRF_K) -> list[Candidate]:
    """Reciprocal rank fusion of two ranked candidate lists (1-based ranks)."""

    merged: dict[int, Candidate] = {}
    for rank, cand in enumerate(semantic, start=1):
        item = merged.setdefault(cand.chunk_id, Candidate(cand.chunk_id))
        item.semantic_rank, item.semantic_score = rank, cand.semantic_score
        item.score += 1.0 / (k + rank)
    for rank, cand in enumerate(keyword, start=1):
        item = merged.setdefault(cand.chunk_id, Candidate(cand.chunk_id))
        item.keyword_rank = rank
        item.keyword_msg_ids = list(cand.keyword_msg_ids)
        item.score += 1.0 / (k + rank)
    return sorted(merged.values(), key=lambda c: (-c.score, c.semantic_rank or 10**9, c.keyword_rank or 10**9))


def open_index(store: IndexStore, embedder_key: str) -> tuple[sqlite3.Connection, PublishedIndex]:
    if not store.exists():
        raise SearchUnavailable("index_missing", "Semantic index has not been built for this account.")
    conn = store.connect_reader()
    try:
        index = load_published(store, conn)
    except Exception:
        conn.close()
        raise
    if index is None:
        conn.close()
        raise SearchUnavailable("index_missing", "Semantic index has no published data yet (first build still running?).")
    if index.model_key != embedder_key:
        conn.close()
        raise SearchUnavailable("index_model_mismatch", "Semantic index was built with another model; rebuild it.")
    return conn, index


def semantic_candidates(
    conn: sqlite3.Connection,
    index: PublishedIndex,
    embedder: Embedder,
    query: str,
    *,
    limit: int,
    usernames: Optional[Sequence[str]] = None,
    start_time: Optional[int] = None,
    end_time: Optional[int] = None,
    sender: Optional[str] = None,
) -> list[Candidate]:
    qvec = embedder.embed([query], is_query=True)[0]
    rows = filter_rows(index, conn, usernames=usernames, start_time=start_time, end_time=end_time, sender=sender)
    picked, scores = top_k(index.vectors, qvec, limit, rows)
    return [Candidate(int(index.ids[r]), semantic_score=float(s)) for r, s in zip(picked, scores)]


def keyword_candidates(conn: sqlite3.Connection, index: PublishedIndex, hits: Iterable[dict[str, Any]]) -> list[Candidate]:
    """Map keyword-search message hits onto published chunks, ranked by first hit."""

    ordered: dict[int, Candidate] = {}
    for hit in hits:
        username = str(hit.get("username") or "")
        msg_id = str(hit.get("id") or "")
        when = int(hit.get("createTime") or 0)
        if not username or not msg_id:
            continue
        # Index seek to the chunks starting just before the message; the one
        # holding it is among them (a few extra cover overlap/superseded rows).
        rows = [
            (cid, raw)
            for cid, raw, last in conn.execute(
                "SELECT id, msg_ids, last_time FROM chunk WHERE username = ? AND first_time <= ? "
                "ORDER BY first_time DESC LIMIT 8",
                (username, when),
            )
            if int(last) >= when
        ]
        ids = [int(r[0]) for r in rows]
        present = set(int(i) for i in index.ids[index.rows_for_ids(ids)]) if ids else set()
        chosen = None
        for chunk_id, raw in rows:
            if int(chunk_id) in present and msg_id in decode_msg_ids(raw):
                chosen = int(chunk_id)
                break
        if chosen is None:
            continue
        cand = ordered.setdefault(chosen, Candidate(chosen))
        cand.keyword_msg_ids.append(msg_id)
    return list(ordered.values())


def _bigrams(text: str) -> set[str]:
    t = "".join(str(text or "").lower().split())
    return {t[i : i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


def pick_line(lines: Sequence[str], msg_ids: Sequence[str], query: str, keyword_msg_ids: Sequence[str] = ()) -> int:
    """Index of the line to cite: a keyword hit, else best bigram overlap, else 0."""

    for msg_id in keyword_msg_ids:
        if msg_id in msg_ids:
            return list(msg_ids).index(msg_id)
    q = _bigrams(query)
    best, best_score = 0, 0
    for i, line in enumerate(lines):
        body = line.split(": ", 1)[-1]
        score = len(q & _bigrams(body))
        if score > best_score:
            best, best_score = i, score
    return best


def snippet_window(n_lines: int, center: int, max_lines: int) -> tuple[int, int]:
    if n_lines <= max_lines:
        return 0, n_lines
    start = max(0, min(center - max_lines // 2, n_lines - max_lines))
    return start, start + max_lines


def load_chunks(conn: sqlite3.Connection, chunk_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    if not chunk_ids:
        return {}
    marks = ",".join("?" for _ in chunk_ids)
    rows = conn.execute(
        f"SELECT id, username, first_time, last_time, msg_count, text, msg_ids FROM chunk WHERE id IN ({marks})",
        [int(i) for i in chunk_ids],
    ).fetchall()
    return {
        int(r[0]): {
            "username": str(r[1]),
            "firstTime": int(r[2]),
            "lastTime": int(r[3]),
            "messageCount": int(r[4]),
            "lines": str(r[5]).split("\n"),
            "msgIds": decode_msg_ids(r[6]),
        }
        for r in rows
    }


def render_results(
    conn: sqlite3.Connection,
    candidates: Sequence[Candidate],
    query: str,
    *,
    max_lines: int = 8,
    line_chars: int = 160,
    chunk_filter: Optional[Callable[[str, list[str], list[str]], tuple[list[str], list[str]]]] = None,
) -> list[dict[str, Any]]:
    """`chunk_filter(username, msg_ids, lines)` may drop or rewrite lines (local edits); a chunk
    left with no lines is not returned."""

    chunks = load_chunks(conn, [c.chunk_id for c in candidates])
    out: list[dict[str, Any]] = []
    for cand in candidates:
        chunk = chunks.get(cand.chunk_id)
        if chunk is None:  # superseded between ranking and rendering
            continue
        lines, msg_ids = chunk["lines"], chunk["msgIds"]
        if chunk_filter is not None:
            msg_ids, lines = chunk_filter(chunk["username"], list(msg_ids), list(lines))
            if not lines:
                continue
        cite = pick_line(lines, msg_ids, query, cand.keyword_msg_ids)
        lo, hi = snippet_window(len(lines), cite, max_lines)
        matched = [m for m, r in (("semantic", cand.semantic_rank), ("keyword", cand.keyword_rank)) if r is not None]
        out.append(
            {
                "chunkId": cand.chunk_id,
                "username": chunk["username"],
                "isGroup": chunk["username"].endswith("@chatroom"),
                "firstTime": chunk["firstTime"],
                "lastTime": chunk["lastTime"],
                "messageCount": len(lines) if chunk_filter is not None else chunk["messageCount"],
                "firstMessageId": msg_ids[0] if msg_ids else "",
                "lastMessageId": msg_ids[-1] if msg_ids else "",
                "citationMessageId": msg_ids[cite] if msg_ids else "",
                "citationLine": cite - lo,  # index of the cited line within `snippet`
                "score": round(cand.score, 6),
                "semanticScore": None if cand.semantic_score is None else round(cand.semantic_score, 4),
                "semanticRank": cand.semantic_rank,
                "keywordRank": cand.keyword_rank,
                "matchedBy": matched,
                "snippet": [ln if len(ln) <= line_chars else ln[: line_chars - 1] + "…" for ln in lines[lo:hi]],
                "snippetTruncated": lo > 0 or hi < len(lines),
            }
        )
    return out
