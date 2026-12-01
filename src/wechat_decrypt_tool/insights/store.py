"""The per-account activity index: location, schema, connections.

One sqlite file per account at `<account dir>/insights/index.sqlite`. It holds
only derived numbers (message counts per chat/day/type/sender, call and revoke
events) plus a snapshot of the contact list and its change log. It is written
by one worker thread (`builder.py`) and read by request threads; WAL mode lets
readers see the last committed state while a refresh runs.

Aggregates are stored per source table ("shard": one `Msg_<md5>` table in one
`message_N.db`) so a single table can be rebuilt without touching the others.
Rows with `fresh = 0` cover source rows up to `shard.folded_max` and only ever
grow; rows with `fresh = 1` cover the recent tail (`local_id > folded_max`) and
are recomputed on every refresh, because WeChat rewrites recent rows in place
(a revoke turns a message into a system notice). See `builder.py`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = "1"
INDEX_DIRNAME = "insights"
INDEX_FILENAME = "index.sqlite"

# Sender classes in aggregates.
CLS_OTHER = 0
CLS_ME = 1
CLS_SYSTEM = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS shard(
  sid INTEGER PRIMARY KEY,
  db TEXT NOT NULL,
  tbl TEXT NOT NULL,
  username TEXT NOT NULL,
  folded_max INTEGER NOT NULL DEFAULT 0,
  folded_rows INTEGER NOT NULL DEFAULT 0,
  fresh_rows INTEGER NOT NULL DEFAULT 0,
  seen_max INTEGER NOT NULL DEFAULT 0,
  seen_rows INTEGER NOT NULL DEFAULT 0,
  scanned_at INTEGER,
  UNIQUE(db, tbl)
);
CREATE INDEX IF NOT EXISTS shard_username ON shard(username);

CREATE TABLE IF NOT EXISTS agg_day(
  sid INTEGER NOT NULL, fresh INTEGER NOT NULL, day INTEGER NOT NULL, mine INTEGER NOT NULL, n INTEGER NOT NULL,
  PRIMARY KEY(sid, fresh, day, mine)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS agg_day_day ON agg_day(day);

CREATE TABLE IF NOT EXISTS agg_type(
  sid INTEGER NOT NULL, fresh INTEGER NOT NULL, lt INTEGER NOT NULL, cls INTEGER NOT NULL, n INTEGER NOT NULL,
  PRIMARY KEY(sid, fresh, lt, cls)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS agg_span(
  sid INTEGER NOT NULL, fresh INTEGER NOT NULL, cls INTEGER NOT NULL, n INTEGER NOT NULL,
  first_ts INTEGER, last_ts INTEGER,
  PRIMARY KEY(sid, fresh, cls)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS agg_sender(
  sid INTEGER NOT NULL, fresh INTEGER NOT NULL, sender TEXT NOT NULL, n INTEGER NOT NULL,
  first_ts INTEGER, last_ts INTEGER,
  PRIMARY KEY(sid, fresh, sender)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS call_event(
  sid INTEGER NOT NULL, local_id INTEGER NOT NULL, ts INTEGER NOT NULL, outgoing INTEGER NOT NULL,
  media TEXT NOT NULL, status TEXT NOT NULL, duration INTEGER NOT NULL,
  PRIMARY KEY(sid, local_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS call_event_ts ON call_event(ts);

CREATE TABLE IF NOT EXISTS revoke_event(
  sid INTEGER NOT NULL, local_id INTEGER NOT NULL, ts INTEGER NOT NULL, by_me INTEGER NOT NULL, actor TEXT NOT NULL,
  PRIMARY KEY(sid, local_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS revoke_event_ts ON revoke_event(ts);

CREATE TABLE IF NOT EXISTS chat(
  username TEXT PRIMARY KEY,
  total INTEGER NOT NULL, sent INTEGER NOT NULL, received INTEGER NOT NULL, system INTEGER NOT NULL,
  first_ts INTEGER, last_ts INTEGER, last_sent_ts INTEGER, last_recv_ts INTEGER,
  active_days INTEGER NOT NULL, calls INTEGER NOT NULL, revokes INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_state(
  username TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  display_name TEXT NOT NULL,
  remark TEXT NOT NULL DEFAULT '',
  nickname TEXT NOT NULL DEFAULT '',
  alias TEXT NOT NULL DEFAULT '',
  pinyin TEXT NOT NULL DEFAULT '',
  labels TEXT NOT NULL DEFAULT '',
  source_scene INTEGER,
  source TEXT NOT NULL DEFAULT '',
  add_time INTEGER,
  gender INTEGER NOT NULL DEFAULT 0,
  region TEXT NOT NULL DEFAULT '',
  common_groups INTEGER NOT NULL DEFAULT 0,
  member_count INTEGER,
  in_group INTEGER,
  is_owner INTEGER,
  present INTEGER NOT NULL DEFAULT 1,
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  missing_since INTEGER
);

CREATE TABLE IF NOT EXISTS contact_change(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL,
  ts INTEGER NOT NULL,
  username TEXT NOT NULL,
  change TEXT NOT NULL,
  field TEXT NOT NULL DEFAULT '',
  old TEXT NOT NULL DEFAULT '',
  new TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS contact_change_ts ON contact_change(ts);

CREATE TABLE IF NOT EXISTS snapshot_run(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  total INTEGER NOT NULL,
  appeared INTEGER NOT NULL,
  disappeared INTEGER NOT NULL,
  changed INTEGER NOT NULL,
  baseline INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS label(id INTEGER PRIMARY KEY, name TEXT NOT NULL, sort INTEGER NOT NULL DEFAULT 0);
"""

_AGG_TABLES = ("agg_day", "agg_type", "agg_span", "agg_sender")
_EVENT_TABLES = ("call_event", "revoke_event")


def index_dir(account_dir: Path) -> Path:
    return Path(account_dir) / INDEX_DIRNAME


def index_path(account_dir: Path) -> Path:
    return index_dir(account_dir) / INDEX_FILENAME


def index_exists(account_dir: Path) -> bool:
    return index_path(account_dir).is_file()


def disk_bytes(account_dir: Path) -> int:
    total = 0
    base = index_path(account_dir)
    for suffix in ("", "-wal", "-shm"):
        try:
            total += Path(str(base) + suffix).stat().st_size
        except OSError:
            pass
    return total


def connect_writer(account_dir: Path) -> sqlite3.Connection:
    directory = index_dir(account_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(index_path(account_dir)), timeout=30.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=OFF")
    current = _schema_version(conn)
    if current not in (None, SCHEMA_VERSION):
        _drop_all(conn)
    conn.executescript(_SCHEMA)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


def connect_reader(account_dir: Path) -> Optional[sqlite3.Connection]:
    path = index_path(account_dir)
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if _schema_version(conn) != SCHEMA_VERSION:
        conn.close()
        return None
    return conn


def _schema_version(conn: sqlite3.Connection) -> Optional[str]:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


def _drop_all(conn: sqlite3.Connection) -> None:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    for name in names:
        conn.execute(f'DROP TABLE IF EXISTS "{name}"')
    conn.commit()


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        return {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta")}
    except sqlite3.Error:
        return {}


def get_meta_value(account_dir: Path, key: str) -> str:
    conn = connect_reader(account_dir)
    if conn is None:
        return ""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row and row[0] is not None else ""
    except sqlite3.Error:
        return ""
    finally:
        conn.close()


def set_meta(conn: sqlite3.Connection, **values: Any) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
        [(key, "" if value is None else str(value)) for key, value in values.items()],
    )


def clear_shard(conn: sqlite3.Connection, sid: int, *, fresh_only: bool = False, above_local_id: Optional[int] = None) -> None:
    """Delete a shard's aggregates (all, or only the fresh tail) and its events."""

    for table in _AGG_TABLES:
        if fresh_only:
            conn.execute(f"DELETE FROM {table} WHERE sid = ? AND fresh = 1", (sid,))
        else:
            conn.execute(f"DELETE FROM {table} WHERE sid = ?", (sid,))
    for table in _EVENT_TABLES:
        if above_local_id is not None:
            conn.execute(f"DELETE FROM {table} WHERE sid = ? AND local_id > ?", (sid, above_local_id))
        else:
            conn.execute(f"DELETE FROM {table} WHERE sid = ?", (sid,))


def drop_shard(conn: sqlite3.Connection, sid: int) -> None:
    clear_shard(conn, sid)
    conn.execute("DELETE FROM shard WHERE sid = ?", (sid,))


def reset_messages(conn: sqlite3.Connection) -> None:
    for table in (*_AGG_TABLES, *_EVENT_TABLES, "chat", "shard"):
        conn.execute(f"DELETE FROM {table}")
