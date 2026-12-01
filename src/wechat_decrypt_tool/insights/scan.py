"""Read-only aggregation over the decrypted message databases.

Each `Msg_<md5(username)>` table in each `message_N.db` is a shard. For a
`local_id` range of a shard, `SourceDb.aggregate` returns message counts per
(local day, sender class), per (type, sender class), first/last times per
sender class, per-sender counts for groups, and the call and revoke events in
the range. Everything is computed with SQL GROUP BY inside sqlite; message
text is decoded only for calls (type 50) and system notices (type 10000).

Sender class: system notices (types 10000/10002) are `CLS_SYSTEM`; otherwise
`CLS_ME` when `real_sender_id` is the account's own row in that database's
`Name2Id`, else `CLS_OTHER`. "Messages" in the insights views always means
non-system rows.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..account_identity import resolve_account_self_rowid
from ..chat_helpers import _decode_message_content, _decode_sqlite_text, _quote_ident
from .store import CLS_ME, CLS_OTHER, CLS_SYSTEM

SYSTEM_TYPES = (10000, 10002)
CALL_TYPE = 50
REVOKE_TYPE = 10000
_MESSAGE_DB_RE = re.compile(r"^message(_\d+)?\.db$", re.IGNORECASE)
_TABLE_RE = re.compile(r"^(msg|chat)_([0-9a-f]{32})$", re.IGNORECASE)

# Epoch seconds even when a row stores milliseconds.
TS_EXPR = "CASE WHEN create_time > 1000000000000 THEN create_time / 1000 ELSE create_time END"


def connect_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15.0, check_same_thread=False)
    conn.text_factory = bytes
    return conn


def message_db_paths(account_dir: Path) -> list[Path]:
    """`message.db` / `message_N.db` only (no biz, fts, resource or media databases)."""

    out = [p for p in Path(account_dir).glob("*.db") if _MESSAGE_DB_RE.match(p.name) and p.is_file()]
    return sorted(out, key=lambda p: (len(p.stem), p.stem))


# --------------------------------------------------------------------------- event parsing (pure)

_DURATION_RE = re.compile(r"(\d{1,3}):(\d{2})(?::(\d{2}))?")
_ANSWERED_WORDS = ("通话时长", "通話時長", "通话中断", "通話中斷", "duration", "interrupted")
_ELSEWHERE_WORDS = ("其他设备", "其它设备", "其他裝置", "其它裝置", "其他設備", "其它設備", "another device", "other device")
_DECLINED_WORDS = ("拒绝", "拒絕", "declined", "rejected")
_CANCELLED_WORDS = ("取消", "canceled", "cancelled")
_MISSED_WORDS = ("无应答", "無應答", "无回应", "無回應", "未应答", "未應答", "未接", "no answer", "missed", "unanswered")
_BUSY_WORDS = ("忙", "busy")

CALL_STATUSES = ("answered", "answered_elsewhere", "cancelled", "declined", "missed", "busy", "other")


def _xml_text(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", text, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", match.group(1), flags=re.DOTALL).strip()


def classify_call(xml: str) -> tuple[str, str, int]:
    """(media, status, duration seconds) from a type-50 VoIP bubble payload."""

    room_type = _xml_text(xml, "room_type")
    media = {"0": "video", "1": "voice"}.get(room_type, "unknown")
    label = _xml_text(xml, "msg")
    lowered = label.lower()
    duration = 0
    match = _DURATION_RE.search(label)
    if match:
        a, b, c = int(match.group(1)), int(match.group(2)), match.group(3)
        duration = a * 3600 + b * 60 + int(c) if c is not None else a * 60 + b
    if any(w in lowered for w in _ANSWERED_WORDS) or (match and not any(w in lowered for w in _CANCELLED_WORDS)):
        return media, "answered", duration
    if any(w in lowered for w in _ELSEWHERE_WORDS):
        return media, ("declined" if any(w in lowered for w in _DECLINED_WORDS) else "answered_elsewhere"), 0
    if any(w in lowered for w in _CANCELLED_WORDS):
        return media, "cancelled", 0
    if any(w in lowered for w in _DECLINED_WORDS):
        return media, "declined", 0
    if any(w in lowered for w in _MISSED_WORDS):
        return media, "missed", 0
    if any(w in lowered for w in _BUSY_WORDS):
        return media, "busy", 0
    return media, "other", 0


_QUOTED_RE = re.compile(r"^[\"“「](.+?)[\"”」]")


def parse_revoke(text: str) -> Optional[tuple[bool, str]]:
    """(revoked by me, actor display name or '') for a revoke notice, else None."""

    if "revokemsg" not in text:
        return None
    body = _xml_text(text, "content") or _xml_text(text, "replacemsg")
    lowered = body.lower()
    if body.startswith("你") or lowered.startswith("you "):
        return True, ""
    match = _QUOTED_RE.match(body)
    return False, (match.group(1).strip()[:64] if match else "")


# --------------------------------------------------------------------------- aggregation


@dataclass
class RangeAgg:
    rows: int = 0
    days: dict[tuple[int, int], int] = field(default_factory=dict)  # (yyyymmdd, mine) -> n (non-system)
    types: dict[tuple[int, int], int] = field(default_factory=dict)  # (type, cls) -> n
    spans: dict[int, list[int]] = field(default_factory=dict)  # cls -> [n, first_ts, last_ts]
    senders: dict[str, list[int]] = field(default_factory=dict)  # username -> [n, first_ts, last_ts]
    calls: list[tuple[int, int, int, str, str, int]] = field(default_factory=list)  # local_id, ts, outgoing, media, status, duration
    revokes: list[tuple[int, int, int, str]] = field(default_factory=list)  # local_id, ts, by_me, actor


def _merge_span(target: dict[Any, list[int]], key: Any, n: int, first: Optional[int], last: Optional[int]) -> None:
    cur = target.get(key)
    first = int(first or 0)
    last = int(last or 0)
    if cur is None:
        target[key] = [n, first, last]
        return
    cur[0] += n
    cur[1] = min(cur[1], first) if cur[1] and first else (cur[1] or first)
    cur[2] = max(cur[2], last)


class SourceDb:
    """One `message_N.db`, opened read-only for the duration of a refresh."""

    def __init__(self, path: Path, account_dir: Path, *, self_candidates: Iterable[str] = ()):
        self.path = path
        self.stem = path.stem
        self.conn = connect_readonly(path)
        names = [_decode_sqlite_text(r[0]).strip() for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        self.tables = [n for n in names if _TABLE_RE.match(n)]
        my_rowid, _ = resolve_account_self_rowid(self.conn, account_dir)
        if my_rowid is None and self_candidates:
            my_rowid, _ = resolve_account_self_rowid(self.conn, account_dir, candidates=tuple(self_candidates))
        self.my_rowid = my_rowid
        self._names: Optional[dict[int, str]] = None

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def name2id_usernames(self) -> list[str]:
        try:
            rows = self.conn.execute("SELECT user_name FROM Name2Id").fetchall()
        except sqlite3.Error:
            return []
        return [_decode_sqlite_text(r[0]).strip() for r in rows if r and r[0]]

    def _sender_names(self) -> dict[int, str]:
        if self._names is None:
            try:
                rows = self.conn.execute("SELECT rowid, user_name FROM Name2Id").fetchall()
            except sqlite3.Error:
                rows = []
            self._names = {int(r[0]): _decode_sqlite_text(r[1]).strip() for r in rows if r and r[0] is not None}
        return self._names

    def head(self, table: str) -> tuple[int, int]:
        """(max local_id, row count)."""

        q = _quote_ident(table)
        row = self.conn.execute(f"SELECT max(local_id), count(*) FROM {q}").fetchone()
        return int(row[0] or 0), int(row[1] or 0)

    def count_upto(self, table: str, local_id: int) -> int:
        q = _quote_ident(table)
        return int(self.conn.execute(f"SELECT count(*) FROM {q} WHERE local_id <= ?", (local_id,)).fetchone()[0] or 0)

    def fold_point(self, table: str, after: int, upto: int, cutoff_ts: int) -> int:
        """Largest local_id L in [after, upto] such that every row in (after, L] is older than the cutoff."""

        q = _quote_ident(table)
        row = self.conn.execute(
            f"SELECT min(local_id) FROM {q} WHERE local_id > ? AND local_id <= ? AND ({TS_EXPR}) >= ?",
            (after, upto, cutoff_ts),
        ).fetchone()
        first_fresh = row[0] if row else None
        return upto if first_fresh is None else max(after, int(first_fresh) - 1)

    def aggregate(self, table: str, lo: int, hi: int, *, is_group: bool) -> RangeAgg:
        """Aggregate rows with lo < local_id <= hi."""

        agg = RangeAgg()
        if hi <= lo:
            return agg
        q = _quote_ident(table)
        me = self.my_rowid if self.my_rowid is not None else -1
        system = ",".join(str(t) for t in SYSTEM_TYPES)
        sql = (
            "SELECT CAST(strftime('%Y%m%d', ts, 'unixepoch', 'localtime') AS INTEGER) AS d, lt, cls, "
            "COUNT(*), MIN(ts), MAX(ts) FROM ("
            f"SELECT {TS_EXPR} AS ts, local_type & 65535 AS lt, "
            f"CASE WHEN (local_type & 65535) IN ({system}) THEN {CLS_SYSTEM} "
            f"WHEN real_sender_id = ? THEN {CLS_ME} ELSE {CLS_OTHER} END AS cls "
            f"FROM {q} WHERE local_id > ? AND local_id <= ?) GROUP BY d, lt, cls"
        )
        for day, lt, cls, n, first, last in self.conn.execute(sql, (me, lo, hi)):
            n = int(n or 0)
            cls = int(cls)
            agg.rows += n
            key_t = (int(lt or 0), cls)
            agg.types[key_t] = agg.types.get(key_t, 0) + n
            _merge_span(agg.spans, cls, n, first, last)
            if cls != CLS_SYSTEM and day:
                key_d = (int(day), 1 if cls == CLS_ME else 0)
                agg.days[key_d] = agg.days.get(key_d, 0) + n

        if is_group:
            names = self._sender_names()
            sender_sql = (
                f"SELECT real_sender_id, COUNT(*), MIN(ts), MAX(ts) FROM (SELECT real_sender_id, {TS_EXPR} AS ts "
                f"FROM {q} WHERE local_id > ? AND local_id <= ? AND (local_type & 65535) NOT IN ({system})) "
                "GROUP BY real_sender_id"
            )
            for rowid, n, first, last in self.conn.execute(sender_sql, (lo, hi)):
                sender = names.get(int(rowid or 0), "")
                _merge_span(agg.senders, sender, int(n or 0), first, last)

        call_sql = (
            f"SELECT local_id, {TS_EXPR}, real_sender_id, message_content, compress_content FROM {q} "
            "WHERE local_type = ? AND local_id > ? AND local_id <= ?"
        )
        for local_id, ts, sender, content, compressed in self.conn.execute(call_sql, (CALL_TYPE, lo, hi)):
            media, status, duration = classify_call(_decode_message_content(compressed, content))
            outgoing = 1 if self.my_rowid is not None and int(sender or 0) == self.my_rowid else 0
            agg.calls.append((int(local_id), int(ts or 0), outgoing, media, status, duration))

        revoke_sql = (
            f"SELECT local_id, {TS_EXPR}, message_content, compress_content FROM {q} "
            "WHERE local_type = ? AND local_id > ? AND local_id <= ?"
        )
        for local_id, ts, content, compressed in self.conn.execute(revoke_sql, (REVOKE_TYPE, lo, hi)):
            parsed = parse_revoke(_decode_message_content(compressed, content))
            if parsed is not None:
                agg.revokes.append((int(local_id), int(ts or 0), 1 if parsed[0] else 0, parsed[1]))
        return agg

    def senders_in_range(self, table: str, since: Optional[int], until: Optional[int]) -> dict[str, list[int]]:
        """Per-sender message counts of one group table within a time range (direct scan)."""

        q = _quote_ident(table)
        system = ",".join(str(t) for t in SYSTEM_TYPES)
        where = [f"(local_type & 65535) NOT IN ({system})"]
        params: list[Any] = []
        if since is not None:
            where.append("ts >= ?")
            params.append(int(since))
        if until is not None:
            where.append("ts <= ?")
            params.append(int(until))
        sql = (
            f"SELECT real_sender_id, COUNT(*), MIN(ts), MAX(ts) FROM (SELECT real_sender_id, local_type, {TS_EXPR} AS ts FROM {q}) "
            f"WHERE {' AND '.join(where)} GROUP BY real_sender_id"
        )
        names = self._sender_names()
        out: dict[str, list[int]] = {}
        for rowid, n, first, last in self.conn.execute(sql, params):
            _merge_span(out, names.get(int(rowid or 0), ""), int(n or 0), first, last)
        return out


def table_username_map(usernames: Iterable[str]) -> dict[str, str]:
    """md5 hex -> username."""

    out: dict[str, str] = {}
    for username in usernames:
        u = str(username or "").strip()
        if u:
            out.setdefault(hashlib.md5(u.encode("utf-8")).hexdigest().lower(), u)
    return out


def username_for_table(table: str, md5_map: dict[str, str]) -> str:
    match = _TABLE_RE.match(table)
    return md5_map.get(match.group(2).lower(), "") if match else ""


def known_usernames(account_dir: Path) -> list[str]:
    """Usernames from session.db and contact.db (for mapping table names back to chats)."""

    out: list[str] = []
    for name, queries in (
        ("session.db", ("SELECT username FROM SessionTable",)),
        ("contact.db", ("SELECT username FROM contact", "SELECT username FROM stranger", "SELECT username FROM chat_room")),
    ):
        path = Path(account_dir) / name
        if not path.is_file():
            continue
        try:
            conn = connect_readonly(path)
        except sqlite3.Error:
            continue
        try:
            for sql in queries:
                try:
                    out.extend(_decode_sqlite_text(r[0]).strip() for r in conn.execute(sql) if r and r[0])
                except sqlite3.Error:
                    continue
        finally:
            conn.close()
    return out
