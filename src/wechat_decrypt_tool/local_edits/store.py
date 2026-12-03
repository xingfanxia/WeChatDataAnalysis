"""The overlay store: `<output>/databases/<account>/local_edits.db` (fork-owned).

One row per operation. Each row binds its target to the state the target had
when the operation was made (shard, table, local_id, server_id, create_time,
local_type, a hash of the full row and a hash of its content columns) and
keeps the full before-image, so an operation can always be undone and an
operation whose target was later replaced or changed by WeChat is reported as
a conflict instead of being applied. Nothing here touches the mirrored message
databases or WeChat's files.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

FILE_NAME = "local_edits.db"
# Seconds a reader waits on a lock (SQLite busy timeout) before the store counts as unreadable: a local edit
# being saved holds its write lock for milliseconds, so readers wait it out; only a lock held longer than
# this (or a damaged file) makes reads fail, and then nothing is released (StoreUnreadable).
READ_BUSY_TIMEOUT = 10.0
LOCAL_STEM = "local"  # db_stem of locally added messages (ids are `local:<op id>`)
KINDS = ("edit", "hide", "note", "add")
UNDO_REASONS = ("undo", "restore", "reset_message", "reset_chat")
SCHEMA_VERSION = 1

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS local_edit_ops(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ({", ".join(repr(k) for k in KINDS)})),
    account TEXT NOT NULL,
    username TEXT NOT NULL CHECK (username <> ''),
    message_id TEXT NOT NULL,
    db_stem TEXT NOT NULL CHECK (db_stem <> ''),
    table_name TEXT NOT NULL,
    local_id INTEGER NOT NULL,
    server_id INTEGER NOT NULL DEFAULT 0,
    create_time INTEGER NOT NULL DEFAULT 0,
    local_type INTEGER NOT NULL DEFAULT 0,
    row_hash TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    before_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    undone_at INTEGER,
    undone_reason TEXT CHECK (undone_reason IS NULL OR undone_reason IN ({", ".join(repr(r) for r in UNDO_REASONS)})),
    CHECK ((undone_at IS NULL) = (undone_reason IS NULL)),
    CHECK (kind <> 'add' OR (db_stem = '{LOCAL_STEM}' AND table_name = ''))
);
CREATE INDEX IF NOT EXISTS local_edit_ops_chat ON local_edit_ops(username, undone_at);
CREATE INDEX IF NOT EXISTS local_edit_ops_target ON local_edit_ops(db_stem, table_name, local_id);
CREATE TABLE IF NOT EXISTS local_edit_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def store_path(account_dir: Path) -> Path:
    return Path(account_dir) / FILE_NAME


@contextmanager
def _connect(account_dir: Path, *, write: bool) -> Iterator[Optional[sqlite3.Connection]]:
    path = store_path(account_dir)
    if not write and not path.is_file():
        if not path.exists() and not path.is_symlink():
            yield None  # genuinely absent: nothing has been edited
            return
        raise StoreUnreadable()  # a directory, a dangling link, a device...: present but unusable
    if write:
        conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
    else:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=READ_BUSY_TIMEOUT)
    conn.row_factory = sqlite3.Row
    try:
        if write:
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO local_edit_meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )
        yield conn
    finally:
        conn.close()


def _op_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = {k: row[k] for k in row.keys()}
    out["payload"] = json.loads(out.pop("payload_json") or "{}")
    out["before"] = json.loads(out.pop("before_json") or "{}")
    return out


def target_key(op: dict[str, Any]) -> tuple[str, str, int]:
    return (str(op["db_stem"]), str(op["table_name"]).lower(), int(op["local_id"]))


class StoreUnreadable(RuntimeError):
    """The store exists but cannot be used (not a regular file, locked past the wait, damaged, I/O error):
    which messages are hidden is unknown.

    Deliberately not an HTTPException, so that no `except HTTPException` on the way out can swallow it; the
    app turns it into HTTP 503 (`routers.local_edits.install_store_error_handler`): a page or tool then gets
    no messages rather than possibly hidden ones."""

    detail = "The local edits store cannot be read, so which messages are hidden is unknown; try again."

    def __init__(self) -> None:
        super().__init__(self.detail)


def _no_table(exc: sqlite3.Error) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc).lower()


def active_ops(account_dir: Path, *, username: Optional[str] = None) -> list[dict[str, Any]]:
    """Active operations. No store file, or a store without its table yet, is "no operations"; a store that
    cannot be read raises StoreUnreadable (callers must not treat that as "nothing is hidden")."""

    try:
        with _connect(account_dir, write=False) as conn:
            if conn is None:
                return []
            if username is None:
                rows = conn.execute("SELECT * FROM local_edit_ops WHERE undone_at IS NULL ORDER BY id").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM local_edit_ops WHERE username = ? AND undone_at IS NULL ORDER BY id", (username,)
                ).fetchall()
            return [_op_dict(r) for r in rows]
    except sqlite3.Error as exc:
        if _no_table(exc):  # file exists but has no table yet
            return []
        raise StoreUnreadable() from exc


def all_ops(account_dir: Path, *, username: Optional[str] = None) -> list[dict[str, Any]]:
    try:
        with _connect(account_dir, write=False) as conn:
            if conn is None:
                return []
            if username is None:
                rows = conn.execute("SELECT * FROM local_edit_ops ORDER BY id").fetchall()
            else:
                rows = conn.execute("SELECT * FROM local_edit_ops WHERE username = ? ORDER BY id", (username,)).fetchall()
            return [_op_dict(r) for r in rows]
    except sqlite3.Error as exc:
        if _no_table(exc):
            return []
        raise StoreUnreadable() from exc


def get_op(account_dir: Path, op_id: int) -> Optional[dict[str, Any]]:
    try:
        with _connect(account_dir, write=False) as conn:
            if conn is None:
                return None
            row = conn.execute("SELECT * FROM local_edit_ops WHERE id = ?", (int(op_id),)).fetchone()
            return _op_dict(row) if row else None
    except sqlite3.Error as exc:
        if _no_table(exc):
            return None
        raise StoreUnreadable() from exc


def insert_op(
    account_dir: Path,
    *,
    kind: str,
    username: str,
    message_id: str,
    db_stem: str,
    table_name: str,
    local_id: int,
    server_id: int,
    create_time: int,
    local_type: int,
    row_hash: str,
    content_hash: str,
    before: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    now = int(time.time())
    with _connect(account_dir, write=True) as conn:
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(
                "INSERT INTO local_edit_ops(kind, account, username, message_id, db_stem, table_name, local_id, server_id, "
                "create_time, local_type, row_hash, content_hash, before_json, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    kind, Path(account_dir).name, username, message_id, db_stem, table_name, int(local_id),
                    int(server_id), int(create_time), int(local_type), row_hash, content_hash,
                    json.dumps(before, ensure_ascii=False, sort_keys=True), json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            op_id = int(cur.lastrowid)
            if kind == "add":  # an added message is its own target: `local:<op id>`
                conn.execute(
                    "UPDATE local_edit_ops SET local_id = ?, message_id = ? WHERE id = ?", (op_id, f"{LOCAL_STEM}:{op_id}", op_id)
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        row = conn.execute("SELECT * FROM local_edit_ops WHERE id = ?", (op_id,)).fetchone()
        return _op_dict(row)


def undo_ops(account_dir: Path, op_ids: list[int], reason: str) -> int:
    if reason not in UNDO_REASONS:
        raise ValueError(f"unknown undo reason {reason!r}")
    ids = sorted({int(i) for i in op_ids})
    if not ids or not store_path(account_dir).is_file():
        return 0
    now = int(time.time())
    with _connect(account_dir, write=True) as conn:
        assert conn is not None
        conn.execute("BEGIN IMMEDIATE")
        try:
            marks = ",".join("?" * len(ids))
            cur = conn.execute(
                f"UPDATE local_edit_ops SET undone_at = ?, undone_reason = ? WHERE undone_at IS NULL AND id IN ({marks})",
                [now, reason, *ids],
            )
            changed = int(cur.rowcount or 0)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return changed


__all__ = [
    "FILE_NAME", "KINDS", "LOCAL_STEM", "active_ops", "all_ops", "get_op", "insert_op", "store_path",
    "target_key", "undo_ops",
]
