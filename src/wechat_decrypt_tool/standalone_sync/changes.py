"""What changed between two copies of an account's databases.

Message tables are append-mostly (`local_id INTEGER PRIMARY KEY AUTOINCREMENT`),
so "new messages" per conversation is a max(local_id) comparison per table.
SessionTable is small and changes on every message, read, revoke or draft, so
it is diffed row by row.  Both feed the event hub and the targeted refresh of
the app's `session_last_message` preview cache.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from ..chat_helpers import (
    _build_latest_message_preview,
    _decode_message_content,
    _decode_sqlite_text,
    _infer_last_message_brief,
    _is_mostly_printable_text,
    _iter_message_db_paths,
    _quote_ident,
    _should_keep_session,
)
from ..session_last_message import _TABLE_NAME as _PREVIEW_TABLE
from ..session_last_message import _normalize_preview

_MSG_TABLE_RE = re.compile(r"^msg_([0-9a-f]{32})$", re.IGNORECASE)
_NON_MESSAGE_DBS = {"session.db", "contact.db", "head_image.db", "message_resource.db", "message_fts.db"}


def is_message_db(name: str) -> bool:
    lower = str(name or "").lower()
    return lower.endswith(".db") and "message" in lower and lower not in _NON_MESSAGE_DBS


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def message_table_maxima(db_path: Path) -> dict[str, int]:
    """max(local_id) for every Msg_<md5> table of one message database."""

    if not Path(db_path).is_file():
        return {}
    conn = _ro(db_path)
    try:
        names = [
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if _MSG_TABLE_RE.match(str(row[0]))
        ]
        out: dict[str, int] = {}
        for name in names:
            value = conn.execute(f"SELECT max(local_id) FROM {_quote_ident(name)}").fetchone()[0]
            out[name] = int(value or 0)
        return out
    finally:
        conn.close()


def _name2id_usernames(conn: sqlite3.Connection) -> list[str]:
    try:
        return [str(row[0]) for row in conn.execute("SELECT user_name FROM Name2Id") if row[0]]
    except sqlite3.Error:
        return []


def message_events(
    *,
    account: str,
    db_name: str,
    db_path: Path,
    before: dict[str, int],
    after: dict[str, int],
    known_usernames: Iterable[str],
    catch_up: bool,
) -> list[dict[str, Any]]:
    grown = {t: v for t, v in after.items() if v > int(before.get(t) or 0)}
    if not grown:
        return []
    conn = _ro(db_path)
    try:
        by_md5 = {
            hashlib.md5(u.encode("utf-8")).hexdigest(): u
            for u in [*known_usernames, *_name2id_usernames(conn)]
            if u
        }
        now_ms = int(time.time() * 1000)
        events: list[dict[str, Any]] = []
        for table, to_id in sorted(grown.items()):
            from_id = int(before.get(table) or 0)
            count, latest = conn.execute(
                f"SELECT count(*), max(create_time) FROM {_quote_ident(table)} WHERE local_id > ?",
                (from_id,),
            ).fetchone()
            match = _MSG_TABLE_RE.match(table)
            events.append(
                {
                    "type": "messages",
                    "account": account,
                    "username": by_md5.get(match.group(1).lower(), "") if match else "",
                    "database": db_name,
                    "table": table,
                    "fromLocalId": from_id,
                    "toLocalId": int(to_id),
                    "count": int(count or 0),
                    "latestCreateTime": int(latest or 0),
                    "catchUp": bool(catch_up),
                    "ts": now_ms,
                }
            )
        return events
    finally:
        conn.close()


_SESSION_COLUMNS = (
    "username, unread_count, is_hidden, summary, draft, last_timestamp, "
    "sort_timestamp, last_msg_locald_id, last_msg_type, last_msg_sub_type"
)


def session_snapshot(session_db: Path) -> dict[str, tuple]:
    if not Path(session_db).is_file():
        return {}
    conn = _ro(session_db)
    try:
        try:
            rows = conn.execute(f"SELECT {_SESSION_COLUMNS} FROM SessionTable").fetchall()
        except sqlite3.OperationalError:
            rows = conn.execute("SELECT username, * FROM SessionTable").fetchall()
        return {str(row[0]): tuple(row[1:]) for row in rows if row and row[0]}
    finally:
        conn.close()


def changed_sessions(before: dict[str, tuple], after: dict[str, tuple]) -> list[str]:
    return sorted(u for u, row in after.items() if before.get(u) != row)


def refresh_session_last_message(account_dir: Path, usernames: Iterable[str]) -> int:
    """Recompute `session.db::session_last_message` rows for some conversations.

    Same selection and preview rules as `session_last_message.build_session_last_message_table`,
    restricted to the given usernames so a new message costs a few index
    lookups instead of a scan of every message database.
    """

    account_dir = Path(account_dir)
    session_db = account_dir / "session.db"
    targets = [u for u in dict.fromkeys(str(x or "").strip() for x in usernames) if u]
    targets = [u for u in targets if _should_keep_session(u, include_official=True)]
    if not targets or not session_db.is_file():
        return 0
    sconn = sqlite3.connect(str(session_db), timeout=5.0)
    sconn.row_factory = sqlite3.Row
    try:
        if not sconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_PREVIEW_TABLE,)
        ).fetchone():
            return 0  # the sessions endpoint builds the whole table on first use
        session_rows: dict[str, sqlite3.Row] = {}
        for i in range(0, len(targets), 500):
            chunk = targets[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for row in sconn.execute(
                "SELECT username, summary, draft, last_msg_type, last_msg_sub_type, sort_timestamp, last_timestamp "
                f"FROM SessionTable WHERE username IN ({marks})",
                chunk,
            ):
                session_rows[str(row["username"])] = row
        records = _latest_records(account_dir, targets, session_rows)
        built_at = int(time.time())
        sconn.executemany(
            f"INSERT OR REPLACE INTO {_PREVIEW_TABLE}(username, sort_seq, local_id, create_time, local_type, "
            "sender_username, preview, db_stem, table_name, built_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*rec, built_at) for rec in records],
        )
        sconn.commit()
        return len(records)
    finally:
        sconn.close()


_LATEST_FAST = ("m.sort_seq DESC, m.local_id DESC", "sort_seq DESC, local_id DESC")
_LATEST_BY_TIME = (
    "COALESCE(m.create_time, 0) DESC, COALESCE(m.sort_seq, 0) DESC, m.local_id DESC",
    "COALESCE(create_time, 0) DESC, COALESCE(sort_seq, 0) DESC, local_id DESC",
)


def _query_latest(conn: sqlite3.Connection, table: str, order: tuple[str, str]) -> Optional[sqlite3.Row]:
    quoted = _quote_ident(table)
    try:
        return conn.execute(
            "SELECT m.local_id, m.local_type, m.sort_seq, m.create_time, m.message_content, "
            "m.compress_content, n.user_name AS sender_username "
            f"FROM {quoted} m LEFT JOIN Name2Id n ON m.real_sender_id = n.rowid "
            f"ORDER BY {order[0]} LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        try:
            return conn.execute(
                "SELECT local_id, local_type, sort_seq, create_time, message_content, compress_content, "
                f"'' AS sender_username FROM {quoted} ORDER BY {order[1]} LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            return None


def _latest_row(conn: sqlite3.Connection, table: str, expected_ts: int) -> Optional[sqlite3.Row]:
    row = _query_latest(conn, table, _LATEST_FAST)
    # session.db knows a newer timestamp than the sort_seq order found.
    if row is not None and expected_ts > 0 and 0 < int(row["create_time"] or 0) < expected_ts:
        row = _query_latest(conn, table, _LATEST_BY_TIME) or row
    return row


def _preview_for(username: str, row: sqlite3.Row) -> tuple[str, str]:
    raw_text = _decode_message_content(row["compress_content"], row["message_content"]).strip()
    stripped = raw_text.lstrip()
    if raw_text and not stripped.startswith("<") and not stripped.startswith('"<'):
        if not _is_mostly_printable_text(raw_text):
            raw_text = ""
    sender = _decode_sqlite_text(row["sender_username"]).strip()
    is_group = username.endswith("@chatroom")
    local_type = int(row["local_type"] or 0)
    try:
        preview = _build_latest_message_preview(
            username=username, local_type=local_type, raw_text=raw_text, is_group=is_group, sender_username=sender
        )
        if preview and not _is_mostly_printable_text(preview):
            preview = _build_latest_message_preview(
                username=username, local_type=local_type, raw_text="", is_group=is_group, sender_username=sender
            )
    except Exception:
        preview = ""
    return _normalize_preview(preview), sender


def _latest_records(account_dir: Path, targets: list[str], session_rows: dict[str, Any]) -> list[tuple]:
    md5_of = {u: hashlib.md5(u.encode("utf-8")).hexdigest() for u in targets}
    best: dict[str, tuple[tuple[int, int, int], tuple]] = {}
    for db_path in _iter_message_db_paths(account_dir):
        try:
            conn = _ro(db_path)
        except sqlite3.Error:
            continue
        try:
            conn.row_factory = sqlite3.Row
            conn.text_factory = bytes
            lower = {}
            for (raw,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                name = _decode_sqlite_text(raw).strip()
                lower[name.lower()] = name
            for username, digest in md5_of.items():
                table = lower.get(f"msg_{digest}") or lower.get(f"chat_{digest}")
                if not table:
                    continue
                srow = session_rows.get(username)
                expected = 0
                if srow is not None:
                    expected = int(srow["sort_timestamp"] or 0)
                    if expected <= 0:
                        expected = int(srow["last_timestamp"] or 0)
                row = _latest_row(conn, table, expected)
                if row is None:
                    continue
                key = (int(row["create_time"] or 0), int(row["sort_seq"] or 0), int(row["local_id"] or 0))
                previous = best.get(username)
                if previous is not None and key <= previous[0]:
                    continue
                preview, sender = _preview_for(username, row)
                if not preview:
                    continue
                best[username] = (
                    key,
                    (username, key[1], key[2], key[0], int(row["local_type"] or 0), sender, preview,
                     db_path.stem, table),
                )
        except sqlite3.Error:
            continue
        finally:
            conn.close()

    records = [rec for _key, rec in best.values()]
    for username in targets:
        if username in best:
            continue
        srow = session_rows.get(username)
        if srow is None:
            continue
        draft = _normalize_preview(_decode_sqlite_text(srow["draft"]).strip())
        if draft:
            preview = f"[草稿] {draft}"
        else:
            preview = _normalize_preview(_decode_sqlite_text(srow["summary"]).strip()) or _infer_last_message_brief(
                srow["last_msg_type"], srow["last_msg_sub_type"]
            )
        records.append((username, 0, 0, 0, 0, "", _normalize_preview(preview), "", ""))
    return records
