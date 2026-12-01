"""Publish a mirror into `output/databases/<account>/` without losing app data.

A published database is a fresh clone of the mirror (WeChat's current state)
plus whatever the app added to the previous output copy:

- schema objects WeChat does not have (for example `session.db`'s
  `session_last_message` cache table, `sns.db`'s `idx_sns_timeline_user_tid`),
  copied with their rows;
- Moments rows WeChat has evicted from its cache: `SnsTimeLine` is an
  append-only archive in this app (see `routers/sns.py::sync_sns_realtime_timeline_latest`).

The swap is an atomic rename, so readers see either the old or the new file.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..logging_config import get_logger
from .mirror import clone_file

logger = get_logger(__name__)

# table -> key column of rows that must survive WeChat-side deletion.
_ARCHIVE_TABLES = {"sns.db": {"SnsTimeLine": "tid"}}
_SIDECARS = ("-journal", "-wal")


class OutputBusyError(RuntimeError):
    """The output database has an open write transaction or a hot journal."""


@dataclass(frozen=True)
class PublishResult:
    name: str
    carried_objects: int
    archived_rows: int


def _quote(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _settle_sidecars(output: Path) -> None:
    """Replay or checkpoint a leftover journal so the old copy is complete."""

    if not any(Path(str(output) + s).exists() for s in _SIDECARS):
        return
    try:
        conn = sqlite3.connect(str(output), timeout=2.0)
        try:
            conn.execute("PRAGMA schema_version").fetchone()  # rolls back a hot journal
            if Path(str(output) + "-wal").exists():
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise OutputBusyError(f"{output.name} is busy: {exc}") from exc
    if any(Path(str(output) + s).exists() for s in _SIDECARS):
        raise OutputBusyError(f"{output.name} has an active writer")


def _objects(conn: sqlite3.Connection, schema: str) -> dict[tuple[str, str], tuple[str, str]]:
    rows = conn.execute(
        f"SELECT type, name, tbl_name, sql FROM {schema}.sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
    ).fetchall()
    return {(str(t), str(n)): (str(tbl), str(sql)) for t, n, tbl, sql in rows}


def _carry_over(new_path: Path, old_path: Path, name: str) -> tuple[int, int]:
    conn = sqlite3.connect(str(new_path), uri=True)
    try:
        conn.execute("ATTACH DATABASE ? AS old", (Path(old_path).resolve().as_uri() + "?mode=ro",))
        new_objects = _objects(conn, "main")
        old_objects = _objects(conn, "old")
        extra = [(key, value) for key, value in old_objects.items() if key not in new_objects]
        new_tables = {n for (t, n) in new_objects if t == "table"}
        carried = 0
        # Tables first so indexes/triggers/views can reference them.
        for (kind, obj_name), (tbl_name, sql) in sorted(extra, key=lambda item: item[0][0] != "table"):
            if kind != "table" and tbl_name not in new_tables:
                continue
            try:
                conn.execute(sql)
                if kind == "table":
                    conn.execute(f"INSERT INTO main.{_quote(obj_name)} SELECT * FROM old.{_quote(obj_name)}")
                    new_tables.add(obj_name)
            except sqlite3.Error as exc:
                # A name clash with a new WeChat object must not block syncing.
                logger.warning("[standalone-sync] cannot carry %s %s into %s: %s", kind, obj_name, name, exc)
                continue
            carried += 1
        archived = 0
        for table, key in _ARCHIVE_TABLES.get(name, {}).items():
            if ("table", table) not in old_objects or table not in new_tables:
                continue
            new_cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({_quote(table)})")]
            old_cols = {r[1] for r in conn.execute(f"PRAGMA old.table_info({_quote(table)})")}
            cols = ", ".join(_quote(c) for c in new_cols if c in old_cols)
            if key not in old_cols or not cols:
                continue
            cursor = conn.execute(
                f"INSERT INTO main.{_quote(table)} ({cols}) SELECT {cols} FROM old.{_quote(table)} "
                f"WHERE {_quote(key)} NOT IN (SELECT {_quote(key)} FROM main.{_quote(table)})"
            )
            archived += max(0, int(cursor.rowcount or 0))
        conn.commit()
        return carried, archived
    finally:
        conn.close()


def publish_mirror(mirror: Path, output: Path) -> PublishResult:
    """Replace `output` with a copy of `mirror` that keeps the app's additions."""

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f".{output.name}.standalone-sync")
    for leftover in (tmp, Path(str(tmp) + "-journal")):
        try:
            leftover.unlink()
        except FileNotFoundError:
            pass
    if not clone_file(mirror, tmp):
        shutil.copyfile(mirror, tmp)
    carried = archived = 0
    lock_conn = None
    try:
        if output.exists():
            _settle_sidecars(output)
            # Hold the write lock on the old copy so no app writer commits into
            # it between the carry-over read and the swap.
            lock_conn = sqlite3.connect(str(output), timeout=2.0, isolation_level=None)
            try:
                lock_conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise OutputBusyError(f"{output.name} is locked by another writer") from exc
            carried, archived = _carry_over(tmp, output, output.name)
        os.replace(tmp, output)
    finally:
        if lock_conn is not None:
            try:
                lock_conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            lock_conn.close()
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return PublishResult(name=output.name, carried_objects=carried, archived_rows=archived)
