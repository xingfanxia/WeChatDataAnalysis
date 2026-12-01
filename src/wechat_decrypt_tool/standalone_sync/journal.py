"""On-disk log of "new messages" events, shared by every backend on a data dir.

The syncing backend appends one row per conversation that received rows in a
publish. Any backend (also a follower without in-process events) reads it, so
waiting for new messages works wherever the request lands. A cursor is
`<epoch>:<seq>:<local id>`; the epoch changes if the journal is recreated.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from ..app_paths import get_output_dir

_KEEP_EVENTS = 200_000


def journal_path(account: str) -> Path:
    return get_output_dir() / "standalone_sync" / account / "journal.db"


def _connect(path: Path, *, write: bool) -> sqlite3.Connection:
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, "
            "username TEXT NOT NULL, db TEXT NOT NULL, tbl TEXT NOT NULL, from_id INTEGER NOT NULL, "
            "to_id INTEGER NOT NULL, count INTEGER NOT NULL, catch_up INTEGER NOT NULL)"
        )
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('epoch', ?)", (uuid.uuid4().hex[:12],))
        conn.commit()
        return conn
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)


def append(account: str, events: list[dict[str, Any]]) -> None:
    rows = [
        (int(e.get("ts") or time.time() * 1000), str(e.get("username") or ""), str(e.get("database") or ""),
         str(e.get("table") or ""), int(e.get("fromLocalId") or 0), int(e.get("toLocalId") or 0),
         int(e.get("count") or 0), 1 if e.get("catchUp") else 0)
        for e in events
        if e.get("type") == "messages"
    ]
    if not rows:
        return
    conn = _connect(journal_path(account), write=True)
    try:
        conn.executemany(
            "INSERT INTO events(ts, username, db, tbl, from_id, to_id, count, catch_up) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("DELETE FROM events WHERE seq <= (SELECT max(seq) FROM events) - ?", (_KEEP_EVENTS,))
        conn.commit()
    finally:
        conn.close()


def head(account: str) -> tuple[str, int]:
    """(epoch, last seq); ("", 0) when nothing was ever journaled."""

    path = journal_path(account)
    if not path.is_file():
        return "", 0
    conn = _connect(path, write=False)
    try:
        epoch = conn.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()
        top = conn.execute("SELECT max(seq) FROM events").fetchone()
        return (str(epoch[0]) if epoch else ""), int((top or [0])[0] or 0)
    except sqlite3.Error:
        return "", 0
    finally:
        conn.close()


def read_from(account: str, seq: int, limit: int = 2000) -> list[dict[str, Any]]:
    """Events with seq >= `seq`, oldest first."""

    path = journal_path(account)
    if not path.is_file():
        return []
    conn = _connect(path, write=False)
    try:
        rows = conn.execute(
            "SELECT seq, ts, username, db, tbl, from_id, to_id, count, catch_up FROM events "
            "WHERE seq >= ? ORDER BY seq LIMIT ?", (int(seq), int(limit)),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [
        {"seq": r[0], "ts": r[1], "username": r[2], "database": r[3], "table": r[4], "fromLocalId": r[5],
         "toLocalId": r[6], "count": r[7], "catchUp": bool(r[8])}
        for r in rows
    ]


def mtime_ns(account: str) -> int:
    best = 0
    for suffix in ("", "-wal"):
        try:
            best = max(best, journal_path(account).with_name("journal.db" + suffix).stat().st_mtime_ns)
        except FileNotFoundError:
            continue
    return best


def parse_cursor(value: Optional[str]) -> Optional[tuple[str, int, int]]:
    parts = str(value or "").strip().split(":")
    if len(parts) != 3:
        return None
    try:
        return parts[0], int(parts[1]), int(parts[2])
    except ValueError:
        return None


def format_cursor(epoch: str, seq: int, local_id: int) -> str:
    return f"{epoch}:{int(seq)}:{int(local_id)}"
