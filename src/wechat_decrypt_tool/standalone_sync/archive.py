"""Archive retention for chat messages.

The fork is an archive: when the owner deletes messages or a whole
conversation, or WeChat drops rows, the fork keeps them. Published message
databases stay exact clones of WeChat's live databases; what WeChat removed
goes to a fork-owned sibling file `<db stem>_fork_archive.db`:

- the same `Msg_<md5>` table (same schema) with the rows WeChat no longer
  has, and whole tables WeChat dropped;
- a copy of that database's `Name2Id`, so sender lookups keep working;
- `fork_message_history`: the previous version of a row WeChat changed in
  place (a revoke turns a message into a system notice with the same
  `local_id`). The chat shows WeChat's current row; the old one is kept here.

Readers need no change: `_iter_message_db_paths` lists every file whose name
contains "message", so a conversation's archived rows appear in the same chat,
and message ids (`<db stem>:<table>:<local_id>`) never collide with live ones.

Detection is cheap: per chat table `(count, max(local_id))` before and after;
only tables whose numbers changed are diffed. In-place edits come from the
mirror's page diff (`DatabaseMirror.update(track_rows=True)`).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .btree import MSG_TABLE_RE

ARCHIVE_SUFFIX = "_fork_archive"
HISTORY_TABLE = "fork_message_history"
# Every column of a WeChat 4.x chat table except local_id, so a retained old
# version can be rendered like the row it was (compression flags and media
# identifiers included). Columns a table lacks are stored as NULL.
_HISTORY_COLUMNS = (
    "server_id", "local_type", "sort_seq", "real_sender_id", "create_time", "status",
    "message_content", "compress_content", "packed_info_data",
    "upload_status", "download_status", "server_seq", "origin_source", "source",
    "WCDB_CT_message_content", "WCDB_CT_source",
)
_CHUNK = 500


def retention_enabled() -> bool:
    return str(os.environ.get("WECHAT_TOOL_STANDALONE_RETAIN", "1") or "").strip().lower() not in {"0", "false", "off", "no"}


def archive_name(db_name: str) -> str:
    stem = db_name[:-3] if db_name.endswith(".db") else db_name
    return f"{stem}{ARCHIVE_SUFFIX}.db"


def is_archive_name(name: str) -> bool:
    return str(name).endswith(f"{ARCHIVE_SUFFIX}.db")


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _ro_uri(path: Path) -> str:
    return Path(path).resolve().as_uri() + "?mode=ro"


def table_stats(db_path: Path) -> dict[str, tuple[int, int]]:
    """`(count, max(local_id))` for each chat table of a message database."""

    if not Path(db_path).is_file():
        return {}
    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    try:
        names = [str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        out: dict[str, tuple[int, int]] = {}
        for name in names:
            if MSG_TABLE_RE.match(name):
                count, top = conn.execute(f"SELECT count(*), max(local_id) FROM {_q(name)}").fetchone()
                out[name] = (int(count or 0), int(top or 0))
        return out
    finally:
        conn.close()


@dataclass
class ArchiveResult:
    archive: str = ""  # archive file name, "" when nothing was written
    dropped_tables: list[str] = field(default_factory=list)
    archived_rows: dict[str, list[int]] = field(default_factory=dict)  # table -> local_ids moved to the archive
    history_rows: dict[str, list[int]] = field(default_factory=dict)  # table -> local_ids with a recorded old version


def _chunks(values: list[int]) -> Iterable[list[int]]:
    for i in range(0, len(values), _CHUNK):
        yield values[i : i + _CHUNK]


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA {schema}.table_info({_q(table)})")]


def _ensure_table(conn: sqlite3.Connection, table: str) -> list[str]:
    """Create `main.<table>` like `old.<table>` (with its indexes); return the shared columns."""

    if not conn.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        rows = conn.execute(
            "SELECT type, sql FROM old.sqlite_master WHERE tbl_name=? AND sql IS NOT NULL "
            "ORDER BY type='index'", (table,)
        ).fetchall()
        for _kind, sql in rows:
            conn.execute(sql)
    old_cols = set(_columns(conn, "old", table))
    return [c for c in _columns(conn, "main", table) if c in old_cols]


def _ensure_side_tables(conn: sqlite3.Connection) -> None:
    if not conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='Name2Id'").fetchone():
        sql = conn.execute("SELECT sql FROM old.sqlite_master WHERE type='table' AND name='Name2Id'").fetchone()
        if sql:
            conn.execute(sql[0])
    if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='Name2Id'").fetchone():
        cols = ", ".join(_q(c) for c in _columns(conn, "main", "Name2Id") if c in set(_columns(conn, "old", "Name2Id")))
        if cols:
            conn.execute(f"INSERT OR IGNORE INTO main.Name2Id(rowid, {cols}) SELECT rowid, {cols} FROM old.Name2Id")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS fork_archive_log(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, "
        "table_name TEXT NOT NULL, rows INTEGER NOT NULL, archived_at INTEGER NOT NULL)"
    )


def _ensure_history_table(conn: sqlite3.Connection) -> None:
    """Create `fork_message_history`, or add columns an older archive file lacks."""

    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {HISTORY_TABLE}(id INTEGER PRIMARY KEY, table_name TEXT NOT NULL, "
        "local_id INTEGER NOT NULL, " + ", ".join(_q(c) for c in _HISTORY_COLUMNS) + ", changed_at INTEGER NOT NULL)"
    )
    have = {c.lower() for c in _columns(conn, "main", HISTORY_TABLE)}
    for column in _HISTORY_COLUMNS:
        if column.lower() not in have:
            conn.execute(f"ALTER TABLE {HISTORY_TABLE} ADD COLUMN {_q(column)}")
    conn.execute(f"CREATE INDEX IF NOT EXISTS fork_message_history_row ON {HISTORY_TABLE}(table_name, local_id)")


def _shrunk(conn: sqlite3.Connection, table: str, before: tuple[int, int], after: tuple[int, int]) -> bool:
    """Did rows that existed before disappear? (local_id is AUTOINCREMENT, never reused)."""

    count_before, max_before = before
    count_after, _max_after = after
    newer = conn.execute(f"SELECT count(*) FROM live.{_q(table)} WHERE local_id > ?", (max_before,)).fetchone()[0]
    return count_after - int(newer or 0) < count_before


def _changed_rows(conn: sqlite3.Connection, table: str, ids: list[int]) -> list[int]:
    out: list[int] = []
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        query = f"SELECT local_id, local_type, message_content, compress_content FROM {{}}.{_q(table)} WHERE local_id IN ({marks})"
        before = {r[0]: r[1:] for r in conn.execute(query.format("old"), chunk)}
        after = {r[0]: r[1:] for r in conn.execute(query.format("live"), chunk)}
        out.extend(i for i in chunk if i in before and i in after and before[i] != after[i])
    return out


def archive_changes(
    *,
    account_dir: Path,
    db_name: str,
    mirror_path: Path,
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
    touched: Optional[dict[str, list[int]]],
) -> ArchiveResult:
    """Move what WeChat removed or rewrote since the published copy into the archive file.

    `before`: table stats of the currently published copy (= WeChat's state at
    the last publish); `after`: stats of the new mirror.
    """

    result = ArchiveResult()
    old_path = Path(account_dir) / db_name
    if not old_path.is_file():
        return result
    dropped = [t for t, (count, _top) in before.items() if t not in after and count > 0]
    candidates = [t for t, stats in before.items() if t in after and after[t] != stats]
    edits = {t: ids for t, ids in (touched or {}).items() if t in before and t in after and ids}
    if not (dropped or candidates or edits):
        return result

    probe = sqlite3.connect(":memory:")
    try:
        probe.execute("ATTACH DATABASE ? AS old", (_ro_uri(old_path),))
        probe.execute("ATTACH DATABASE ? AS live", (_ro_uri(mirror_path),))
        shrunk = [t for t in candidates if _shrunk(probe, t, before[t], after[t])]
        edited = {t: rows for t, ids in edits.items() if (rows := _changed_rows(probe, t, ids))}
    finally:
        probe.close()
    if not (dropped or shrunk or edited):
        return result

    archive_path = Path(account_dir) / archive_name(db_name)
    conn = sqlite3.connect(str(archive_path), timeout=10.0)
    try:
        conn.execute("ATTACH DATABASE ? AS old", (_ro_uri(old_path),))
        conn.execute("ATTACH DATABASE ? AS live", (_ro_uri(mirror_path),))
        now = int(time.time())
        _ensure_side_tables(conn)
        for table in dropped:
            cols = ", ".join(_q(c) for c in _ensure_table(conn, table))
            ids = [r[0] for r in conn.execute(f"SELECT local_id FROM old.{_q(table)}")]
            conn.execute(f"INSERT OR IGNORE INTO main.{_q(table)}({cols}) SELECT {cols} FROM old.{_q(table)}")
            conn.execute("INSERT INTO fork_archive_log(kind, table_name, rows, archived_at) VALUES ('table', ?, ?, ?)",
                         (table, len(ids), now))
            result.dropped_tables.append(table)
            result.archived_rows[table] = ids
        for table in shrunk:
            cols = ", ".join(_q(c) for c in _ensure_table(conn, table))
            ids = [r[0] for r in conn.execute(
                f"SELECT local_id FROM old.{_q(table)} WHERE local_id NOT IN (SELECT local_id FROM live.{_q(table)})"
            )]
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                conn.execute(
                    f"INSERT OR IGNORE INTO main.{_q(table)}({cols}) SELECT {cols} FROM old.{_q(table)} "
                    f"WHERE local_id IN ({marks})", chunk,
                )
            if ids:
                conn.execute("INSERT INTO fork_archive_log(kind, table_name, rows, archived_at) VALUES ('rows', ?, ?, ?)",
                             (table, len(ids), now))
                result.archived_rows[table] = ids
        if edited:
            _ensure_history_table(conn)
        for table, ids in edited.items():
            have = {c.lower(): c for c in _columns(conn, "old", table)}
            picks = ", ".join(f"o.{_q(have[c.lower()])}" if c.lower() in have else "NULL" for c in _HISTORY_COLUMNS)
            for chunk in _chunks(ids):
                marks = ",".join("?" * len(chunk))
                # A retried publish must not record the same old version twice.
                conn.execute(
                    f"INSERT INTO fork_message_history(table_name, local_id, {', '.join(_q(c) for c in _HISTORY_COLUMNS)}, changed_at) "
                    f"SELECT ?, o.local_id, {picks}, ? FROM old.{_q(table)} o WHERE o.local_id IN ({marks}) "
                    "AND NOT EXISTS (SELECT 1 FROM fork_message_history h WHERE h.table_name = ? AND h.local_id = o.local_id "
                    "AND h.local_type IS o.local_type AND h.message_content IS o.message_content "
                    "AND h.compress_content IS o.compress_content)",
                    [table, now, *chunk, table],
                )
            conn.execute("INSERT INTO fork_archive_log(kind, table_name, rows, archived_at) VALUES ('edit', ?, ?, ?)",
                         (table, len(ids), now))
            result.history_rows[table] = ids
        conn.commit()
        result.archive = archive_path.name
        return result
    finally:
        conn.close()


def archive_totals(account_dir: Path) -> dict[str, int]:
    """Counts across every archive file of an account (for the sync status)."""

    totals = {"archivedRows": 0, "archivedTables": 0, "droppedTables": 0, "historyRows": 0, "archiveFiles": 0}
    for path in sorted(Path(account_dir).glob(f"*{ARCHIVE_SUFFIX}.db")):
        conn = sqlite3.connect(_ro_uri(path), uri=True)
        try:
            totals["archiveFiles"] += 1
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                name = str(name)
                if MSG_TABLE_RE.match(name):
                    totals["archivedTables"] += 1
                    totals["archivedRows"] += int(conn.execute(f"SELECT count(*) FROM {_q(name)}").fetchone()[0] or 0)
                elif name == "fork_message_history":
                    totals["historyRows"] += int(conn.execute("SELECT count(*) FROM fork_message_history").fetchone()[0] or 0)
                elif name == "fork_archive_log":
                    totals["droppedTables"] += int(conn.execute(
                        "SELECT count(DISTINCT table_name) FROM fork_archive_log WHERE kind='table'"
                    ).fetchone()[0] or 0)
        finally:
            conn.close()
    return totals


def chat_has_rows(username: str, message_dbs: Iterable[Path]) -> bool:
    table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
    for db in message_dbs:
        try:
            conn = sqlite3.connect(_ro_uri(db), uri=True)
        except sqlite3.Error:
            continue
        try:
            names = {str(r[0]).lower(): str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            actual = names.get(table.lower())
            if actual and conn.execute(f"SELECT 1 FROM {_q(actual)} LIMIT 1").fetchone():
                return True
        except sqlite3.Error:
            continue
        finally:
            conn.close()
    return False


__all__ = [
    "ARCHIVE_SUFFIX", "HISTORY_TABLE", "ArchiveResult", "archive_changes", "archive_name", "archive_totals",
    "chat_has_rows", "is_archive_name", "retention_enabled", "table_stats",
]
