"""Per-account bookkeeping for archive retention (see archive.py for the policy).

Holds the chat-table stats of the last published copy of each message
database, the in-place edit candidates noticed by mirror updates (persisted
until their database is published, so a failed publish or a restart does not
lose them), and the counts shown in the sync status.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

from ..chat_helpers import _iter_message_db_paths
from .archive import ArchiveResult, archive_changes, archive_name, archive_totals, chat_has_rows, table_stats
from .publish import DELETED_FLAG, RETAINED_SESSIONS
from .search_index import IndexChange


class RetentionBook:
    def __init__(self, state_dir: Path) -> None:
        self._pending_path = Path(state_dir) / "pending_edits.json"
        self.stats: dict[str, dict[str, tuple[int, int]]] = {}
        self.pending: dict[str, dict[str, list[int]]] = {}
        try:
            self.pending = json.loads(self._pending_path.read_text(encoding="utf-8"))
        except Exception:
            self.pending = {}
        self.totals: Optional[dict[str, int]] = None
        self.retained_sessions = 0

    def reset(self) -> None:
        """Another backend synced meanwhile: recompute stats from the published copies."""

        self.stats.clear()

    def _save_pending(self) -> None:
        self._pending_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._pending_path.with_name(".pending_edits.json.tmp")
        tmp.write_text(json.dumps(self.pending), encoding="utf-8")
        os.replace(tmp, self._pending_path)

    def note_touched(self, db_name: str, touched: Optional[dict[str, list[int]]]) -> None:
        if not touched:
            return
        bucket = self.pending.setdefault(db_name, {})
        for table, ids in touched.items():
            bucket[table] = sorted(set(bucket.get(table, [])) | set(ids))
        self._save_pending()

    def archive(self, account_dir: Path, db_name: str, mirror_path: Path) -> tuple[ArchiveResult, dict]:
        before = self.stats.get(db_name)
        if before is None:
            before = table_stats(account_dir / db_name)
        after = table_stats(mirror_path)
        result = archive_changes(
            account_dir=account_dir, db_name=db_name, mirror_path=mirror_path,
            before=before, after=after, touched=self.pending.get(db_name),
        )
        return result, after

    def published(self, account_dir: Path, db_name: str, result: ArchiveResult, after: dict) -> list[IndexChange]:
        self.stats[db_name] = after
        if self.pending.pop(db_name, None) is not None:
            self._save_pending()
        if not result.archive:
            return []
        self.totals = archive_totals(account_dir)
        names = _usernames(account_dir / result.archive)
        changes = [
            IndexChange("move", result.archive, table, names[table[4:].lower()], ids=ids, old_db=db_name)
            for table, ids in result.archived_rows.items() if ids and table[4:].lower() in names
        ]
        changes += [
            IndexChange("reindex", db_name, table, names[table[4:].lower()], ids=ids)
            for table, ids in result.history_rows.items() if table[4:].lower() in names
        ]
        return changes

    def sessions_to_keep(self, account_dir: Path, old: dict[str, tuple], live_session_db: Path) -> list[str]:
        """Conversations WeChat deleted whose messages the fork still has."""

        try:
            conn = sqlite3.connect(Path(live_session_db).resolve().as_uri() + "?mode=ro", uri=True)
            try:
                live = {str(r[0]) for r in conn.execute("SELECT username FROM SessionTable")}
            finally:
                conn.close()
        except sqlite3.Error:
            return []
        gone = [u for u in old if u not in live]
        if not gone:
            return []
        dbs = _iter_message_db_paths(account_dir)
        return [u for u in gone if chat_has_rows(u, dbs)]

    def status(self, account_dir: Optional[Path], *, enabled: bool) -> dict[str, Any]:
        if self.totals is None and account_dir is not None:
            self.totals = archive_totals(account_dir)
        return {"enabled": enabled, **(self.totals or {}), "retainedSessions": self.retained_sessions}


def _usernames(db_path: Path) -> dict[str, str]:
    """md5 -> username from a database's Name2Id (chat tables are `Msg_<md5(username)>`)."""

    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        return {hashlib.md5(str(u).encode()).hexdigest(): str(u) for (u,) in conn.execute("SELECT user_name FROM Name2Id") if u}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def flag_retained_previews(session_db: Path) -> None:
    """Re-apply the deleted flag to previews of kept conversations (after a preview refresh)."""

    try:
        conn = sqlite3.connect(str(session_db), timeout=5.0)
    except sqlite3.Error:
        return
    try:
        names = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if RETAINED_SESSIONS in names and "session_last_message" in names:
            conn.execute(
                f"UPDATE session_last_message SET preview = ? || preview WHERE preview NOT LIKE ? "
                f"AND username IN (SELECT username FROM {RETAINED_SESSIONS})",
                (DELETED_FLAG, DELETED_FLAG + "%"),
            )
            conn.commit()
    finally:
        conn.close()


__all__ = ["RetentionBook", "archive_name", "flag_retained_previews"]
