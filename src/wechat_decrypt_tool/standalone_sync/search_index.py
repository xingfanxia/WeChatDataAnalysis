"""Keep `chat_search_index.db` following standalone sync.

After each sync that lands rows, the changed chats are applied to the full-text
index on a background thread (debounced): new rows are added, rows moved into a
`_fork_archive` file are re-pointed there (so they stay searchable and their
links open), and rows WeChat rewrote in place are re-indexed. Rows are built
exactly like the full build (`chat_search_index._build_worker`).

The index is only maintained when it exists and is ready; if it exists but is
unusable (old schema), one full rebuild is scheduled. While a full build runs,
changes wait and are applied afterwards (already indexed rows are skipped).
On the first pass per process a reconcile adds whatever the index is missing
(for example the startup catch-up, or messages that arrived while the backend
was off).
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..account_identity import resolve_account_self_rowid
from ..chat_helpers import _iter_message_db_paths, _row_to_search_hit, _should_keep_session, _to_char_token_text
from ..chat_search_index import (
    _hit_to_index_payload,
    _json_dumps_compact,
    get_chat_search_index_db_path,
    get_chat_search_index_status,
    start_chat_search_index_build,
)
from ..logging_config import get_logger
from ..wcdb_realtime import resolve_account_native_wxid
from .btree import MSG_TABLE_RE

logger = get_logger(__name__)

_DEBOUNCE_SECONDS = 1.0
_MAX_DELAY_SECONDS = 5.0
_REBUILD_EVERY_SECONDS = 3600.0
_CHUNK = 500


@dataclass
class IndexChange:
    kind: str  # "add" | "move" | "reindex"
    db: str  # database file holding the rows now
    table: str
    username: str
    ids: Optional[list[int]] = None
    after_id: int = 0  # add by range: after_id < local_id <= to_id
    to_id: int = 0
    old_db: str = ""  # move: database the index entries point at today
    published_at: float = field(default_factory=time.time)


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _single_char_tokens(token_text: str) -> set[str]:
    return {t for t in str(token_text or "").split() if len(t) == 1}


class SearchIndexFollower:
    def __init__(self, stop: threading.Event) -> None:
        self._stop = stop
        self._mu = threading.Lock()
        self._wake = threading.Event()
        self._pending: dict[str, list[IndexChange]] = {}
        self._first_at = 0.0
        self._last_at = 0.0
        self._thread: Optional[threading.Thread] = None
        self._reconciled: set[str] = set()
        self._rebuild_at: dict[str, float] = {}
        self._status: dict[str, dict[str, Any]] = {}

    # -- queue -------------------------------------------------------------
    def submit(self, account_dir: Path, changes: Iterable[IndexChange]) -> None:
        changes = list(changes)
        key = str(account_dir)
        with self._mu:
            if key not in self._reconciled or changes:
                now = time.monotonic()
                self._first_at = self._first_at or now
                self._last_at = now
                self._pending.setdefault(key, []).extend(changes)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="standalone-sync-index", daemon=True)
                self._thread.start()
        self._wake.set()

    def status(self, account: str) -> dict[str, Any]:
        with self._mu:
            return dict(self._status.get(account) or {"state": "idle"})

    def _set_status(self, account_dir: Path, **fields: Any) -> None:
        with self._mu:
            self._status.setdefault(account_dir.name, {}).update(fields)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=5.0)
            self._wake.clear()
            # Debounce: let a burst of syncs settle, but never hold changes longer than the cap.
            while not self._stop.is_set():
                with self._mu:
                    now = time.monotonic()
                    ready = bool(self._pending) and (
                        now - self._last_at >= _DEBOUNCE_SECONDS or now - self._first_at >= _MAX_DELAY_SECONDS
                    )
                    if ready or not self._pending:
                        batch, self._pending = self._pending, {}
                        self._first_at = 0.0
                        break
                self._stop.wait(0.2)
            else:
                return
            for key, changes in batch.items():
                try:
                    self._apply(Path(key), changes)
                except Exception as exc:
                    logger.exception("[standalone-sync] search index update failed account=%s", Path(key).name)
                    self._set_status(Path(key), state="error", lastError=type(exc).__name__)

    # -- applying ------------------------------------------------------------
    def _apply(self, account_dir: Path, changes: list[IndexChange]) -> None:
        index_path = get_chat_search_index_db_path(account_dir)
        if not index_path.is_file():
            self._set_status(account_dir, state="absent")
            return
        info = get_chat_search_index_status(account_dir)["index"]
        if str((info.get("build") or {}).get("status") or "") == "building":
            with self._mu:  # retry after the full build; its rows are skipped then
                self._pending.setdefault(str(account_dir), []).extend(changes)
                self._first_at = self._first_at or time.monotonic()
            self._set_status(account_dir, state="waiting_for_build")
            return
        if not info.get("ready"):
            last = self._rebuild_at.get(str(account_dir), 0.0)
            if time.monotonic() - last > _REBUILD_EVERY_SECONDS:
                self._rebuild_at[str(account_dir)] = time.monotonic()
                start_chat_search_index_build(account_dir, rebuild=True)
                logger.info("[standalone-sync] search index not usable; scheduled a full rebuild account=%s", account_dir.name)
            self._set_status(account_dir, state="rebuild_scheduled")
            return
        if str(account_dir) not in self._reconciled:
            self._reconciled.add(str(account_dir))
            changes = self._reconcile_changes(account_dir, index_path) + changes
        if not changes:
            self._set_status(account_dir, state="following", lastError="")
            return
        started = time.time()
        added, removed = self._write(account_dir, index_path, changes)
        done = time.time()
        oldest = min((c.published_at for c in changes), default=done)
        self._set_status(
            account_dir, state="following", lastAppliedAt=int(done * 1000), lastAdded=added, lastRemoved=removed,
            lastApplyMs=round((done - started) * 1000.0, 1), lastDelayMs=round((done - oldest) * 1000.0, 1),
            lastError="",
        )
        if added or removed:
            logger.info(
                "[standalone-sync] search index account=%s added=%s removed=%s apply_ms=%.1f delay_ms=%.1f",
                account_dir.name, added, removed, (done - started) * 1000.0, (done - oldest) * 1000.0,
            )

    def _reconcile_changes(self, account_dir: Path, index_path: Path) -> list[IndexChange]:
        """Ranges the index is missing (rows newer than what it has per chat table)."""

        conn = sqlite3.connect(index_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        try:
            indexed = {
                (str(db), str(table)): int(top or 0)
                for db, table, top in conn.execute(
                    "SELECT db_stem, table_name, max(local_id) FROM message_meta GROUP BY db_stem, table_name"
                )
            }
        finally:
            conn.close()
        usernames = _known_usernames(account_dir)
        out: list[IndexChange] = []
        for db_path in _iter_message_db_paths(account_dir):
            try:
                mconn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            except sqlite3.Error:
                continue
            try:
                by_md5 = dict(usernames)
                try:
                    for (name,) in mconn.execute("SELECT user_name FROM Name2Id"):
                        if name:
                            by_md5.setdefault(hashlib.md5(str(name).encode()).hexdigest(), str(name))
                except sqlite3.Error:
                    pass
                for (table,) in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                    table = str(table)
                    if not MSG_TABLE_RE.match(table):
                        continue
                    username = by_md5.get(table[4:].lower(), "")
                    if not username or not _should_keep_session(username, include_official=True):
                        continue
                    top = int(mconn.execute(f"SELECT max(local_id) FROM {_q(table)}").fetchone()[0] or 0)
                    have = indexed.get((db_path.stem, table), 0)
                    if top > have:
                        out.append(IndexChange("add", db_path.name, table, username, after_id=have, to_id=top))
            finally:
                mconn.close()
        return out

    def _write(self, account_dir: Path, index_path: Path, changes: list[IndexChange]) -> tuple[int, int]:
        hidden = _hidden_flags(account_dir, {c.username for c in changes})
        self_username = resolve_account_native_wxid(account_dir)
        conn = sqlite3.connect(str(index_path), timeout=30.0)
        added = removed = 0
        try:
            next_rowid = int(conn.execute("SELECT COALESCE(max(rowid), 0) FROM message_meta").fetchone()[0]) + 1
            for change in changes:
                if change.kind in {"move", "reindex"} and change.ids:
                    stem = Path(change.old_db if change.kind == "move" else change.db).stem
                    removed += _remove(conn, change.username, stem, change.table, change.ids)
                records = _records(account_dir, change, self_username, hidden.get(change.username, 0))
                if not records:
                    continue
                present = _present(conn, change.username, Path(change.db).stem, change.table, [r[0] for r in records])
                for local_id, rec in records:
                    if local_id in present:
                        continue
                    conn.execute(
                        "INSERT INTO message_fts(rowid, text, username, render_type, create_time, sort_seq, local_id, "
                        "server_id, local_type, db_stem, table_name, sender_username, is_hidden, is_official, payload_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (next_rowid, *rec),
                    )
                    conn.execute(
                        "INSERT INTO message_meta(rowid, text, username, render_type, create_time, sort_seq, local_id, "
                        "server_id, local_type, db_stem, table_name, sender_username, is_hidden, is_official) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (next_rowid, *rec[:13]),
                    )
                    for token in _single_char_tokens(rec[0]):
                        conn.execute(
                            "INSERT INTO message_token_stats(token, doc_count) VALUES (?, 1) "
                            "ON CONFLICT(token) DO UPDATE SET doc_count = doc_count + 1", (token,),
                        )
                    next_rowid += 1
                    added += 1
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('incremental_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(int(time.time())),),
            )
            conn.commit()
        finally:
            conn.close()
        return added, removed


def _known_usernames(account_dir: Path) -> dict[str, str]:
    path = account_dir / "session.db"
    if not path.is_file():
        return {}
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {hashlib.md5(str(u).encode()).hexdigest(): str(u) for (u,) in conn.execute("SELECT username FROM SessionTable") if u}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _hidden_flags(account_dir: Path, usernames: set[str]) -> dict[str, int]:
    path = account_dir / "session.db"
    if not usernames or not path.is_file():
        return {}
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        names = sorted(usernames)
        out: dict[str, int] = {}
        for i in range(0, len(names), _CHUNK):
            chunk = names[i : i + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for u, hidden in conn.execute(f"SELECT username, is_hidden FROM SessionTable WHERE username IN ({marks})", chunk):
                out[str(u)] = 1 if int(hidden or 0) == 1 else 0
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _remove(conn: sqlite3.Connection, username: str, db_stem: str, table: str, ids: list[int]) -> int:
    removed = 0
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i : i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"SELECT rowid, text FROM message_meta WHERE username=? AND db_stem=? AND table_name=? AND local_id IN ({marks})",
            [username, db_stem, table, *chunk],
        ).fetchall()
        for rowid, text in rows:
            conn.execute("DELETE FROM message_fts WHERE rowid=?", (rowid,))
            conn.execute("DELETE FROM message_meta WHERE rowid=?", (rowid,))
            for token in _single_char_tokens(text):
                conn.execute("UPDATE message_token_stats SET doc_count = max(0, doc_count - 1) WHERE token=?", (token,))
            removed += 1
    return removed


def _present(conn: sqlite3.Connection, username: str, db_stem: str, table: str, ids: list[int]) -> set[int]:
    out: set[int] = set()
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i : i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        out.update(
            int(r[0])
            for r in conn.execute(
                f"SELECT local_id FROM message_meta WHERE username=? AND db_stem=? AND table_name=? AND local_id IN ({marks})",
                [username, db_stem, table, *chunk],
            )
        )
    return out


def _records(account_dir: Path, change: IndexChange, self_username: str, is_hidden: int) -> list[tuple[int, tuple]]:
    """Index rows for a change, built like the full build does."""

    db_path = account_dir / change.db
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.text_factory = bytes
    try:
        my_rowid, matched = resolve_account_self_rowid(conn, account_dir)
        if my_rowid is None:
            my_rowid, matched = resolve_account_self_rowid(conn, account_dir, candidates=(self_username,))
        db_self = matched or self_username
        where, args = ("m.local_id > ? AND m.local_id <= ?", [change.after_id, change.to_id])
        rows: list[sqlite3.Row] = []
        id_chunks = [change.ids[i : i + _CHUNK] for i in range(0, len(change.ids), _CHUNK)] if change.ids else [None]
        for chunk in id_chunks:
            if chunk is not None:
                where, args = (f"m.local_id IN ({','.join('?' * len(chunk))})", list(chunk))
            select = (
                "SELECT m.local_id, m.server_id, m.local_type, m.sort_seq, m.real_sender_id, m.create_time, "
                "m.message_content, m.compress_content, {sender} AS sender_username FROM {table} m {join} WHERE {where}"
            )
            try:
                rows.extend(conn.execute(select.format(
                    sender="n.user_name", table=_q(change.table), join="LEFT JOIN Name2Id n ON m.real_sender_id = n.rowid",
                    where=where), args))
            except sqlite3.Error:
                rows.extend(conn.execute(select.format(sender="''", table=_q(change.table), join="", where=where), args))
        out: list[tuple[int, tuple]] = []
        for r in rows:
            try:
                hit = _row_to_search_hit(
                    r, db_path=db_path, table_name=change.table, username=change.username, account_dir=account_dir,
                    is_group=change.username.endswith("@chatroom"), my_rowid=my_rowid, self_username=db_self,
                )
            except Exception:
                continue
            haystack = "\n".join(
                x for x in (str(hit.get(k) or "") for k in ("content", "title", "url", "quoteTitle", "quoteContent", "amount"))
                if x.strip()
            )
            token_text = _to_char_token_text(haystack) if haystack.strip() else ""
            if not token_text:
                continue
            local_id = int(hit.get("localId") or 0)
            out.append((local_id, (
                token_text, change.username, str(hit.get("renderType") or ""), int(hit.get("createTime") or 0),
                int(hit.get("sortSeq") or 0), local_id, int(hit.get("serverId") or 0), int(hit.get("type") or 0),
                db_path.stem, change.table, str(hit.get("senderUsername") or ""), int(is_hidden),
                1 if change.username.startswith("gh_") else 0,
                _json_dumps_compact(_hit_to_index_payload(hit, source="decrypted")),
            )))
        return out
    finally:
        conn.close()
