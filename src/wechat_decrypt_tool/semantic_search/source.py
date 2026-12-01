"""Read one account's chats from the decrypted message databases (read-only).

Message parsing is delegated to `chat_helpers._row_to_search_hit`, the same
parser the keyword index uses, so message ids here are exactly the `id` values
of `/api/chat/messages` (`<db stem>:<table>:<local_id>`).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from ..account_identity import resolve_account_self_rowid
from ..chat_helpers import (
    _contact_row_to_dict,
    _decode_sqlite_text,
    _extract_voice_transcript_from_packed_info,
    _iter_message_db_paths,
    _load_group_nickname_map_from_contact_db,
    _pick_display_name,
    _quote_ident,
    _resolve_msg_table_name_by_map,
    _row_to_search_hit,
    _should_keep_session,
)
from ..chat_search_index import _load_sessions_for_index
from ..wcdb_realtime import resolve_account_native_wxid
from .chunking import SKIP_LOCAL_TYPES, ChatMessage, message_text

SELF_LABEL = "我"
_T = TypeVar("_T")


def connect_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)


def list_index_chats(account_dir: Path, *, include_official: bool = False) -> list[str]:
    """Chats eligible for indexing; official/service accounts excluded by default."""

    sessions = _load_sessions_for_index(account_dir)
    return sorted(u for u in sessions if _should_keep_session(u, include_official=include_official))


def _inode(path: Path) -> Optional[int]:
    try:
        return os.stat(path).st_ino
    except FileNotFoundError:
        return None


class _MessageDb:
    def __init__(self, path: Path, account_dir: Path, native_self: str):
        self.path = path
        self.stem = path.stem
        self.inode = _inode(path)
        self.conn = connect_readonly(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.text_factory = bytes
        names = [_decode_sqlite_text(r[0]).strip() for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        self.tables = {n.lower(): n for n in names if n}
        my_rowid, matched = resolve_account_self_rowid(self.conn, account_dir)
        if my_rowid is None:
            native_rowid, native_match = resolve_account_self_rowid(self.conn, account_dir, candidates=(native_self,))
            if native_rowid is not None:
                my_rowid, matched = native_rowid, native_match
        self.my_rowid = my_rowid
        self.self_username = matched or native_self
        self._has_packed: dict[str, bool] = {}

    def replaced(self) -> bool:
        return _inode(self.path) != self.inode

    def table_for(self, username: str) -> Optional[str]:
        return _resolve_msg_table_name_by_map(self.tables, username)

    def has_packed_info(self, table: str) -> bool:
        if table not in self._has_packed:
            cols = {str(r[1]).lower() for r in self.conn.execute(f"PRAGMA table_info({_quote_ident(table)})")}
            self._has_packed[table] = "packed_info_data" in cols
        return self._has_packed[table]


class AccountSource:
    """Read-only view of an account's chats for the index builder (one thread).

    Standalone sync swaps message shards with an atomic rename while a build
    runs; a connection to the replaced file then fails or reads stale data.
    Every chat read first reopens shards whose inode changed, and retries once
    after reopening everything if a swap lands in the middle of the read.
    """

    def __init__(self, account_dir: Path):
        self.account_dir = Path(account_dir)
        self.native_self = resolve_account_native_wxid(self.account_dir)
        self._dbs: list[_MessageDb] = []
        self.reopened = 0
        self.refresh()
        self._names = self._load_contact_names()
        self._voice_cache = self._load_voice_transcript_cache()

    def close(self) -> None:
        for db in self._dbs:
            db.conn.close()
        self._dbs = []

    def refresh(self, *, force: bool = False) -> None:
        current = {db.path: db for db in self._dbs}
        fresh: list[_MessageDb] = []
        for path in _iter_message_db_paths(self.account_dir):
            db = current.pop(path, None)
            if db is not None and (force or db.replaced()):
                db.conn.close()
                db = None
            if db is None:
                db = _MessageDb(path, self.account_dir, self.native_self)
                self.reopened += 1
            fresh.append(db)
        for db in current.values():  # shard no longer present
            db.conn.close()
        self._dbs = fresh

    def _read(self, fn: Callable[[str], _T], username: str) -> _T:
        self.refresh()
        try:
            return fn(username)
        except sqlite3.OperationalError:
            self.refresh(force=True)
            return fn(username)

    # -- names --------------------------------------------------------------

    def _load_contact_names(self) -> dict[str, str]:
        path = self.account_dir / "contact.db"
        names: dict[str, str] = {}
        if not path.exists():
            return names
        conn = connect_readonly(path)
        conn.row_factory = sqlite3.Row
        conn.text_factory = bytes
        try:
            for table in ("stranger", "contact"):  # contact wins
                try:
                    rows = conn.execute(f"SELECT username, remark, nick_name, alias FROM {table}").fetchall()
                except sqlite3.Error:
                    continue
                for row in rows:
                    item = _contact_row_to_dict(row)
                    username = str(item.get("username") or "").strip()
                    if username:
                        names[username] = _pick_display_name(item, username)
        finally:
            conn.close()
        return names

    def display_name(self, username: str) -> str:
        return self._names.get(username) or username

    def _sender_label(self, sender: str, *, is_sent: bool, is_group: bool, group_names: dict[str, str]) -> str:
        if is_sent:
            return SELF_LABEL
        name = group_names.get(sender) or self._names.get(sender) or ""
        if name and name != sender:
            return name
        if sender and not sender.startswith("wxid_"):
            return sender
        return "群成员" if is_group else "对方"

    # -- voice transcripts ----------------------------------------------------

    def _load_voice_transcript_cache(self) -> dict[int, str]:
        """Transcripts this app already produced (`_cache/voice_transcripts.sqlite3`)."""

        path = self.account_dir / "_cache" / "voice_transcripts.sqlite3"
        out: dict[int, str] = {}
        if not path.exists():
            return out
        try:
            conn = connect_readonly(path)
            try:
                rows = conn.execute(
                    "SELECT server_id, text FROM transcript WHERE trim(text) <> '' ORDER BY updated_at ASC"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            return out
        for server_id, text in rows:
            out[int(server_id)] = str(text or "")
        return out

    # -- chats ----------------------------------------------------------------

    def chat_signature(self, username: str) -> list[list[Any]]:
        """Per-shard (db stem, table, max local_id, max sort_seq, row count)."""

        return self._read(self._chat_signature, username)

    def read_messages(self, username: str) -> list[ChatMessage]:
        """All searchable messages of a chat in chat order (across shards)."""

        return self._read(self._read_messages, username)

    def _chat_signature(self, username: str) -> list[list[Any]]:
        sig: list[list[Any]] = []
        for db in self._dbs:
            table = db.table_for(username)
            if not table:
                continue
            q = _quote_ident(table)
            row = db.conn.execute(
                f"SELECT (SELECT max(local_id) FROM {q}), (SELECT max(sort_seq) FROM {q}), (SELECT count(*) FROM {q})"
            ).fetchone()
            sig.append([db.stem, table, int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)])
        return sig

    def _read_messages(self, username: str) -> list[ChatMessage]:
        is_group = username.endswith("@chatroom")
        # Compact rows only: the largest chats have ~300k messages.
        # (sort key, msg id, create_time, sort_seq, sender, is_sent, text)
        parsed: list[tuple[tuple[int, int, str, int], str, int, int, str, bool, str]] = []
        skip = ",".join(str(t) for t in SKIP_LOCAL_TYPES)
        for db in self._dbs:
            table = db.table_for(username)
            if not table:
                continue
            q = _quote_ident(table)
            packed = "m.packed_info_data" if db.has_packed_info(table) else "NULL"
            base = (
                "SELECT m.local_id, m.server_id, m.local_type, m.sort_seq, m.real_sender_id, m.create_time, "
                f"m.message_content, m.compress_content, {packed} AS packed_info_data, "
            )
            where = f" WHERE m.local_type NOT IN ({skip})"
            try:
                cursor = db.conn.execute(
                    base + f"n.user_name AS sender_username FROM {q} m LEFT JOIN Name2Id n ON m.real_sender_id = n.rowid" + where
                )
            except sqlite3.Error:
                cursor = db.conn.execute(base + f"'' AS sender_username FROM {q} m" + where)
            for row in cursor:
                try:
                    hit = _row_to_search_hit(
                        row,
                        db_path=db.path,
                        table_name=table,
                        username=username,
                        account_dir=self.account_dir,
                        is_group=is_group,
                        my_rowid=db.my_rowid,
                        self_username=db.self_username,
                    )
                except Exception:
                    continue
                transcript = ""
                if hit.get("renderType") == "voice":
                    transcript = _extract_voice_transcript_from_packed_info(row["packed_info_data"]) or self._voice_cache.get(
                        int(hit.get("serverId") or 0), ""
                    )
                text = message_text(hit, voice_transcript=transcript)
                if not text:
                    continue
                create_time, sort_seq = int(hit.get("createTime") or 0), int(hit.get("sortSeq") or 0)
                parsed.append(
                    (
                        (create_time, sort_seq, db.stem, int(hit.get("localId") or 0)),
                        str(hit["id"]),
                        create_time,
                        sort_seq,
                        str(hit.get("senderUsername") or "").strip(),
                        bool(hit.get("isSent")),
                        text,
                    )
                )
        parsed.sort(key=lambda item: item[0])

        group_names: dict[str, str] = {}
        if is_group and parsed:
            senders = list({p[4] for p in parsed if not p[5]} - {""})
            try:
                group_names = _load_group_nickname_map_from_contact_db(self.account_dir / "contact.db", username, senders)
            except Exception:
                group_names = {}

        labels: dict[tuple[str, bool], str] = {}
        out: list[ChatMessage] = []
        for _, msg_id, create_time, sort_seq, sender, is_sent, text in parsed:
            label = labels.get((sender, is_sent))
            if label is None:
                label = self._sender_label(sender, is_sent=is_sent, is_group=is_group, group_names=group_names)
                labels[(sender, is_sent)] = label
            out.append(ChatMessage(msg_id, create_time, sort_seq, sender, label, text))
        return out
