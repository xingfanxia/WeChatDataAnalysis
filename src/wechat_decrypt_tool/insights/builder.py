"""Build and refresh the activity index (`refresh_account`).

Incremental by each shard's `local_id`:

- Source rows older than the settle window (`SETTLE_SECONDS`, one day) are
  folded once into the `fresh = 0` aggregates and `shard.folded_max` moves
  forward; they are never read again.
- Rows inside the window (`local_id > folded_max`) are re-aggregated on every
  refresh into `fresh = 1` rows. WeChat rewrites a recent message in place when
  it is revoked; re-reading the tail keeps counts and revoke events correct.
- A shard whose row count no longer matches what was folded (messages deleted
  in WeChat) is rebuilt from scratch; a table that disappeared is dropped.

A refresh only reads `message_N.db`, `contact.db` and `session.db` (read-only)
and writes the index. Per-chat totals are materialised into `chat` at the end.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..logging_config import get_logger
from . import store
from .scan import RangeAgg, SourceDb, known_usernames, message_db_paths, table_username_map, username_for_table
from .snapshot import apply_snapshot, collect_state, contact_db_signature, self_username_for

logger = get_logger(__name__)

SETTLE_SECONDS = 24 * 3600
# First build: commit every N shards so progress survives a crash.
FIRST_BUILD_COMMIT_EVERY = 300

Progress = Callable[[str, int, int], None]

_MIN_TS_SQL = (
    "CASE WHEN {t}.first_ts IS NULL OR {t}.first_ts = 0 THEN excluded.first_ts "
    "WHEN excluded.first_ts IS NULL OR excluded.first_ts = 0 THEN {t}.first_ts "
    "ELSE min({t}.first_ts, excluded.first_ts) END"
)


def _store_range(conn: sqlite3.Connection, sid: int, agg: RangeAgg, *, fresh: int) -> None:
    conn.executemany(
        "INSERT INTO agg_day(sid, fresh, day, mine, n) VALUES(?, ?, ?, ?, ?) "
        "ON CONFLICT(sid, fresh, day, mine) DO UPDATE SET n = agg_day.n + excluded.n",
        [(sid, fresh, day, mine, n) for (day, mine), n in agg.days.items()],
    )
    conn.executemany(
        "INSERT INTO agg_type(sid, fresh, lt, cls, n) VALUES(?, ?, ?, ?, ?) "
        "ON CONFLICT(sid, fresh, lt, cls) DO UPDATE SET n = agg_type.n + excluded.n",
        [(sid, fresh, lt, cls, n) for (lt, cls), n in agg.types.items()],
    )
    for table, key, rows in (
        ("agg_span", "cls", [(cls, *v) for cls, v in agg.spans.items()]),
        ("agg_sender", "sender", [(sender, *v) for sender, v in agg.senders.items()]),
    ):
        conn.executemany(
            f"INSERT INTO {table}(sid, fresh, {key}, n, first_ts, last_ts) VALUES(?, ?, ?, ?, ?, ?) "
            f"ON CONFLICT(sid, fresh, {key}) DO UPDATE SET n = {table}.n + excluded.n, "
            f"first_ts = {_MIN_TS_SQL.format(t=table)}, last_ts = max({table}.last_ts, excluded.last_ts)",
            [(sid, fresh, *row) for row in rows],
        )
    conn.executemany(
        "INSERT OR REPLACE INTO call_event(sid, local_id, ts, outgoing, media, status, duration) VALUES(?, ?, ?, ?, ?, ?, ?)",
        [(sid, *c) for c in agg.calls],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO revoke_event(sid, local_id, ts, by_me, actor) VALUES(?, ?, ?, ?, ?)",
        [(sid, *r) for r in agg.revokes],
    )


def _scan_shard(
    conn: sqlite3.Connection,
    src: SourceDb,
    table: str,
    shard: dict[str, Any],
    head: tuple[int, int],
    cutoff_ts: int,
    is_group: bool,
) -> tuple[int, int, int]:
    """Bring one shard up to date. Returns (folded_max, folded_rows, fresh_rows)."""

    sid = shard["sid"]
    max_id, count = head
    folded_max, folded_rows = shard["folded_max"], shard["folded_rows"]
    for attempt in range(2):
        fold_to = src.fold_point(table, folded_max, max_id, cutoff_ts)
        settled = src.aggregate(table, folded_max, fold_to, is_group=is_group)
        fresh = src.aggregate(table, fold_to, max_id, is_group=is_group)
        if attempt == 0 and folded_rows + settled.rows + fresh.rows != count:
            # Rows were deleted below folded_max (or the table was replaced): start this shard over.
            store.clear_shard(conn, sid)
            folded_max, folded_rows = 0, 0
            continue
        store.clear_shard(conn, sid, fresh_only=True, above_local_id=folded_max)
        _store_range(conn, sid, settled, fresh=0)
        _store_range(conn, sid, fresh, fresh=1)
        return fold_to, folded_rows + settled.rows, fresh.rows
    raise AssertionError("unreachable")


def materialize_chats(conn: sqlite3.Connection, usernames: Optional[set[str]] = None) -> int:
    """Recompute `chat` rows (all, or only `usernames`) from the shard aggregates."""

    conn.execute("CREATE TEMP TABLE IF NOT EXISTS tmp_users(username TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM tmp_users")
    if usernames is None:
        conn.execute("DELETE FROM chat")
        conn.execute("INSERT INTO tmp_users SELECT DISTINCT username FROM shard")
    else:
        conn.executemany("INSERT OR IGNORE INTO tmp_users VALUES(?)", [(u,) for u in usernames])
        conn.execute("DELETE FROM chat WHERE username IN (SELECT username FROM tmp_users)")
    scope = "s.username IN (SELECT username FROM tmp_users)"
    conn.execute(
        f"""
        INSERT INTO chat(username, total, sent, received, system, first_ts, last_ts, last_sent_ts, last_recv_ts,
                         active_days, calls, revokes)
        SELECT s.username,
               COALESCE(SUM(CASE WHEN a.cls IN (0, 1) THEN a.n END), 0),
               COALESCE(SUM(CASE WHEN a.cls = 1 THEN a.n END), 0),
               COALESCE(SUM(CASE WHEN a.cls = 0 THEN a.n END), 0),
               COALESCE(SUM(CASE WHEN a.cls = 2 THEN a.n END), 0),
               MIN(CASE WHEN a.cls IN (0, 1) AND a.first_ts > 0 THEN a.first_ts END),
               MAX(CASE WHEN a.cls IN (0, 1) THEN a.last_ts END),
               MAX(CASE WHEN a.cls = 1 THEN a.last_ts END),
               MAX(CASE WHEN a.cls = 0 THEN a.last_ts END),
               0, 0, 0
        FROM shard s LEFT JOIN agg_span a ON a.sid = s.sid
        WHERE {scope}
        GROUP BY s.username
        """
    )
    for column, sql in (
        ("active_days", "SELECT s.username, COUNT(DISTINCT d.day) FROM agg_day d JOIN shard s ON s.sid = d.sid WHERE {scope} GROUP BY s.username"),
        ("calls", "SELECT s.username, COUNT(*) FROM call_event e JOIN shard s ON s.sid = e.sid WHERE {scope} GROUP BY s.username"),
        ("revokes", "SELECT s.username, COUNT(*) FROM revoke_event e JOIN shard s ON s.sid = e.sid WHERE {scope} GROUP BY s.username"),
    ):
        rows = conn.execute(sql.format(scope=scope)).fetchall()
        conn.executemany(f"UPDATE chat SET {column} = ? WHERE username = ?", [(int(n or 0), u) for u, n in rows])
    return int(conn.execute("SELECT count(*) FROM tmp_users").fetchone()[0])


def _self_candidates(account_dir: Path) -> list[str]:
    out = [self_username_for(account_dir)]
    try:
        from ..wcdb_realtime import resolve_account_native_wxid

        native = str(resolve_account_native_wxid(account_dir) or "").strip()
        if native and native not in out:
            out.append(native)
    except Exception:
        pass
    return out


def refresh_account(
    account_dir: Path,
    *,
    full: bool = False,
    snapshot: Optional[bool] = None,
    now: Optional[int] = None,
    settle_seconds: int = SETTLE_SECONDS,
    progress: Optional[Progress] = None,
) -> dict[str, Any]:
    """Create or update the index of one account. Returns refresh statistics.

    `snapshot`: True forces a contact snapshot, False skips it, None takes one
    when `contact.db` changed since the last snapshot.
    """

    account_dir = Path(account_dir)
    started = time.time()
    now = int(now or started)
    cutoff_ts = now - int(settle_seconds)
    report = progress or (lambda phase, done, total: None)
    conn = store.connect_writer(account_dir)
    sources: list[SourceDb] = []
    stats: dict[str, Any] = {
        "full": bool(full), "shards": 0, "scanned": 0, "rebuilt": 0, "dropped": 0, "unmapped_tables": 0,
        "failed_databases": 0, "chats_updated": 0, "snapshot": None,
    }
    try:
        meta = store.get_meta(conn)
        first_build = not meta.get("built_at")
        if full:
            store.reset_messages(conn)
        candidates = _self_candidates(account_dir)
        failed_dbs: set[str] = set()
        for path in message_db_paths(account_dir):
            try:
                sources.append(SourceDb(path, account_dir, self_candidates=candidates))
            except sqlite3.Error as exc:
                failed_dbs.add(path.stem)
                logger.warning("[insights] cannot open %s: %s", path.name, exc)
        stats["failed_databases"] = len(failed_dbs)
        names = known_usernames(account_dir)
        for src in sources:
            names.extend(src.name2id_usernames())
        md5_map = table_username_map(names)

        existing = {
            (r[1], r[2]): {"sid": r[0], "username": r[3], "folded_max": r[4], "folded_rows": r[5], "fresh_rows": r[6], "seen_max": r[7], "seen_rows": r[8]}
            for r in conn.execute("SELECT sid, db, tbl, username, folded_max, folded_rows, fresh_rows, seen_max, seen_rows FROM shard")
        }
        work = [(src, table) for src in sources for table in src.tables]
        stats["shards"] = len(work)
        seen: set[tuple[str, str]] = set()
        changed: set[str] = set()
        for index, (src, table) in enumerate(work):
            if index % 50 == 0:
                report("messages", index, len(work))
            username = username_for_table(table, md5_map)
            if not username:
                stats["unmapped_tables"] += 1
                continue
            key = (src.stem, table)
            seen.add(key)
            head = src.head(table)
            shard = existing.get(key)
            if shard is None:
                sid = conn.execute("INSERT INTO shard(db, tbl, username) VALUES(?, ?, ?)", (src.stem, table, username)).lastrowid
                shard = {"sid": sid, "username": username, "folded_max": 0, "folded_rows": 0, "fresh_rows": 0, "seen_max": 0, "seen_rows": 0}
            elif (head[0], head[1]) == (shard["seen_max"], shard["seen_rows"]) and not shard["fresh_rows"] and shard["folded_max"] == head[0]:
                continue
            before = shard["folded_rows"]
            folded_max, folded_rows, fresh_rows = _scan_shard(conn, src, table, shard, head, cutoff_ts, username.endswith("@chatroom"))
            if folded_rows < before:
                stats["rebuilt"] += 1
            conn.execute(
                "UPDATE shard SET username = ?, folded_max = ?, folded_rows = ?, fresh_rows = ?, seen_max = ?, seen_rows = ?, scanned_at = ? WHERE sid = ?",
                (username, folded_max, folded_rows, fresh_rows, head[0], head[1], now, shard["sid"]),
            )
            stats["scanned"] += 1
            changed.add(username)
            if first_build and stats["scanned"] % FIRST_BUILD_COMMIT_EVERY == 0:
                conn.commit()
        report("messages", len(work), len(work))

        for key, shard in existing.items():
            if key not in seen and key[0] not in failed_dbs:
                store.drop_shard(conn, shard["sid"])
                stats["dropped"] += 1
                changed.add(shard["username"])

        report("chats", 0, 1)
        stats["chats_updated"] = materialize_chats(conn, None if (full or first_build) else changed)

        signature = contact_db_signature(account_dir)
        take_snapshot = snapshot if snapshot is not None else (signature and signature != meta.get("contact_sig"))
        if take_snapshot:
            report("contacts", 0, 1)
            state, labels = collect_state(account_dir, self_username_for(account_dir))
            stats["snapshot"] = apply_snapshot(conn, state, labels, now=now)
            store.set_meta(conn, contact_sig=signature, snapshot_at=now)

        totals = conn.execute("SELECT count(*), COALESCE(SUM(total), 0), COALESCE(SUM(system), 0) FROM chat").fetchone()
        elapsed_ms = int((time.time() - started) * 1000)
        store.set_meta(
            conn,
            built_at=meta.get("built_at") if (meta.get("built_at") and not full) else now,
            last_refresh_at=now,
            last_refresh_ms=elapsed_ms,
            chats=int(totals[0]),
            messages=int(totals[1]),
            system_messages=int(totals[2]),
            settle_seconds=int(settle_seconds),
        )
        conn.commit()
        stats.update(elapsed_ms=elapsed_ms, chats=int(totals[0]), messages=int(totals[1]))
        report("done", 1, 1)
        return stats
    except Exception:
        conn.rollback()
        raise
    finally:
        for src in sources:
            src.close()
        conn.close()
