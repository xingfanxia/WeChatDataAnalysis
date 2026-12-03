"""Read one chat row by its message id, hash it, and render it like the chat API.

Message ids are `<db stem>:<table>:<local_id>`. When WeChat deletes a message
the sync engine moves the row into `<db stem>_fork_archive.db` under the same
table and local_id, so a target is identified by its *base* stem (archive
suffix stripped) and looked up in both places.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..account_identity import resolve_account_self_rowid, resolve_account_self_username
from ..standalone_sync.archive import ARCHIVE_SUFFIX
from .store import LOCAL_STEM

CONTENT_COLUMNS = ("local_type", "message_content", "compress_content")


class BadMessageId(ValueError):
    pass


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def base_stem(stem: str) -> str:
    stem = str(stem or "")
    return stem[: -len(ARCHIVE_SUFFIX)] if stem.endswith(ARCHIVE_SUFFIX) else stem


def parse_message_id(message_id: str) -> tuple[str, str, int]:
    """`(stem, table, local_id)`; local additions are `local:<op id>` → `("local", "", op_id)`."""

    text = str(message_id or "").strip()
    if text.startswith(f"{LOCAL_STEM}:"):
        try:
            op_id = int(text.split(":", 1)[1])
        except ValueError:
            raise BadMessageId("invalid message id") from None
        if op_id <= 0:
            raise BadMessageId("invalid message id")
        return LOCAL_STEM, "", op_id
    parts = text.split(":", 2)
    if len(parts) != 3 or not parts[0] or not parts[1]:
        raise BadMessageId("invalid message id")
    try:
        local_id = int(parts[2])
    except ValueError:
        raise BadMessageId("invalid message id") from None
    if local_id <= 0:
        raise BadMessageId("invalid message id")
    return parts[0], parts[1], local_id


def item_key(message_id: str) -> Optional[tuple[str, str, int]]:
    """The overlay key of an API item id (None for ids that are not message rows)."""

    try:
        stem, table, local_id = parse_message_id(message_id)
    except BadMessageId:
        return None
    return (base_stem(stem), table.lower(), local_id)


def chat_table(username: str) -> str:
    return "Msg_" + hashlib.md5(str(username).encode("utf-8")).hexdigest()


def _hash_values(pairs: Iterable[tuple[str, str, Any]]) -> str:
    """sha256 over (column, sqlite type, value) triples; exact for TEXT and BLOB bytes."""

    digest = hashlib.sha256()
    for name, kind, value in pairs:
        if isinstance(value, (bytes, bytearray, memoryview)):
            data = bytes(value)
        elif value is None:
            data = b""
        else:
            data = str(value).encode("utf-8")
        for part in (str(name).encode("utf-8"), str(kind).encode("ascii"), data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


class RowUnreadable(RuntimeError):
    """The row's database could not be read (locked, damaged, I/O error), which is not the same as absent."""


def _cell_bytes(value: Any) -> bytes:
    """A cell as bytes, whatever Python type the reader gave it (a TEXT cell arrives as str or, with
    text_factory=bytes, as bytes; the same text gives the same bytes)."""

    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if value is None:
        return b""
    return str(value).encode("utf-8", "surrogatepass")


def content_fingerprint(server_id: Any, create_time: Any, cells: dict[str, Any]) -> str:
    """`<server_id>:<create_time>:<sha256 of the content columns>` of one row's values.

    The content columns are the ones an operation binds to (CONTENT_COLUMNS). Storage classes are not part of
    it, so two rows that differ only in a cell's storage class have the same fingerprint: a hide then still
    applies (conservative), where the full typed `content_hash` would call it changed.
    """

    digest = hashlib.sha256()
    lower = {str(k).lower(): v for k, v in cells.items()}
    for name in CONTENT_COLUMNS:
        for part in (name.encode("ascii"), _cell_bytes(lower.get(name))):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return f"{int(server_id or 0)}:{int(create_time or 0)}:{digest.hexdigest()}"


def captured_row(row: Any) -> str:
    """The fingerprint of a row exactly as a chat route read it (sqlite3.Row or dict), so that what is
    decided about it (hidden, edited) is decided about these bytes, not about a later read of the file."""

    def cell(name: str) -> Any:
        try:
            return row[name]
        except (KeyError, IndexError):
            return None

    return content_fingerprint(cell("server_id"), cell("create_time"), {c: cell(c) for c in CONTENT_COLUMNS})


def before_fingerprint(op: dict[str, Any]) -> str:
    """The fingerprint of the row an operation was made on (its stored before-image, `before["row"]`)."""

    cells: dict[str, Any] = {}
    image = (op.get("before") or {}).get("row") or {}
    for name, cell in (image.items() if isinstance(image, dict) else ()):
        if isinstance(cell, dict):
            cells[str(name)] = bytes.fromhex(cell["hex"]) if "hex" in cell else cell.get("v")
    return content_fingerprint(op.get("server_id"), op.get("create_time"), cells)


@dataclass
class MessageRow:
    message_id: str  # id as found now (may be the archive copy)
    stem: str
    base: str
    table: str
    local_id: int
    columns: dict[str, tuple[str, Any]]  # name -> (sqlite typeof, value) in table order
    sender_username: str = ""
    is_sent: bool = False
    db_path: Optional[Path] = None
    extra: dict[str, Any] = field(default_factory=dict)

    def value(self, name: str) -> Any:
        hit = self.columns.get(name)
        if hit is None:
            for key, val in self.columns.items():
                if key.lower() == name.lower():
                    return val[1]
            return None
        return hit[1]

    @property
    def server_id(self) -> int:
        return int(self.value("server_id") or 0)

    @property
    def create_time(self) -> int:
        return int(self.value("create_time") or 0)

    @property
    def local_type(self) -> int:
        return int(self.value("local_type") or 0)

    def row_hash(self) -> str:
        return _hash_values((name, kind, val) for name, (kind, val) in self.columns.items())

    def content_hash(self) -> str:
        lower = {k.lower(): v for k, v in self.columns.items()}
        return _hash_values((c, *(lower.get(c) or ("null", None))) for c in CONTENT_COLUMNS)

    def before_image(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, (kind, value) in self.columns.items():
            if isinstance(value, (bytes, bytearray, memoryview)):
                out[name] = {"t": kind, "hex": bytes(value).hex()}
            else:
                out[name] = {"t": kind, "v": value}
        return out

    def as_chat_row(self) -> dict[str, Any]:
        """A row dict accepted by `routers.chat._append_full_messages_from_rows`."""

        return {
            "local_id": self.local_id,
            "server_id": self.value("server_id"),
            "local_type": self.value("local_type"),
            "sort_seq": self.value("sort_seq"),
            "real_sender_id": self.value("real_sender_id"),
            "create_time": self.value("create_time"),
            "message_content": self.value("message_content"),
            "compress_content": self.value("compress_content"),
            "packed_info_data": self.value("packed_info_data"),
            "msg_source": self.value("source"),
            "sender_username": self.sender_username,
        }


def row_from_before_image(message_id: str, image: dict[str, Any], *, sender_username: str = "") -> MessageRow:
    """Rebuild a row from a stored before-image (to show what an op targeted after the row is gone)."""

    stem, table, local_id = parse_message_id(message_id)
    columns: dict[str, tuple[str, Any]] = {}
    for name, cell in (image or {}).items():
        if not isinstance(cell, dict):
            continue
        value = bytes.fromhex(cell["hex"]) if "hex" in cell else cell.get("v")
        columns[str(name)] = (str(cell.get("t") or ""), value)
    return MessageRow(message_id=message_id, stem=stem, base=base_stem(stem), table=table, local_id=local_id,
                      columns=columns, sender_username=sender_username)


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.text_factory = bytes
    return conn


def _actual_table(conn: sqlite3.Connection, table: str) -> Optional[str]:
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        name = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)
        if name.lower() == table.lower():
            return name
    return None


def _read_from(path: Path, table: str, local_id: int, account_dir: Path, *, strict: bool = False) -> Optional[MessageRow]:
    """The row, or None when the file, table or row does not exist. A read error is also None, unless
    `strict`: then it raises RowUnreadable (the caller must not take "unreadable" for "gone")."""

    if not path.is_file():
        return None
    try:
        conn = _open_ro(path)
    except sqlite3.Error as exc:
        if strict:
            raise RowUnreadable("the message database cannot be read") from exc
        raise
    try:
        actual = _actual_table(conn, table)
        if not actual:
            return None
        names = [
            (c[1].decode("utf-8") if isinstance(c[1], bytes) else str(c[1]))
            for c in conn.execute(f"PRAGMA table_info({_q(actual)})")
        ]
        select = ", ".join(f"typeof({_q(n)}), {_q(n)}" for n in names)
        row = conn.execute(f"SELECT {select} FROM {_q(actual)} WHERE local_id = ?", (int(local_id),)).fetchone()
        if row is None:
            return None
        columns: dict[str, tuple[str, Any]] = {}
        for i, name in enumerate(names):
            kind = row[2 * i]
            kind = kind.decode("ascii") if isinstance(kind, bytes) else str(kind)
            columns[name] = (kind, row[2 * i + 1])
        sender = ""
        try:
            hit = conn.execute(
                "SELECT user_name FROM Name2Id WHERE rowid = ?", (int(columns.get("real_sender_id", ("", 0))[1] or 0),)
            ).fetchone()
            if hit and hit[0]:
                sender = hit[0].decode("utf-8", "replace") if isinstance(hit[0], bytes) else str(hit[0])
        except sqlite3.Error:
            sender = ""
        is_sent = False
        try:
            my_rowid, _matched = resolve_account_self_rowid(conn, account_dir)
            if my_rowid is not None:
                is_sent = int(columns.get("real_sender_id", ("", 0))[1] or 0) == int(my_rowid)
        except Exception:
            is_sent = False
        return MessageRow(
            message_id=f"{path.stem}:{actual}:{int(local_id)}", stem=path.stem, base=base_stem(path.stem),
            table=actual, local_id=int(local_id), columns=columns, sender_username=sender, is_sent=is_sent,
            db_path=path,
        )
    except sqlite3.Error as exc:
        if strict:
            raise RowUnreadable("the message database cannot be read") from exc
        return None
    finally:
        conn.close()


def read_row(account_dir: Path, message_id: str, *, username: Optional[str] = None) -> Optional[MessageRow]:
    """The row a message id points at, wherever it lives now (live shard first, then its archive)."""

    stem, table, local_id = parse_message_id(message_id)
    if stem == LOCAL_STEM:
        return None
    if username is not None and table.lower() != chat_table(username).lower():
        raise BadMessageId("message does not belong to this chat")
    base = base_stem(stem)
    if "/" in base or "\\" in base or base.startswith("."):
        raise BadMessageId("invalid message id")
    account_dir = Path(account_dir)
    # The copy the id names first (an archived message may share its local_id with a live one).
    candidates = [f"{base}.db", f"{base}{ARCHIVE_SUFFIX}.db"]
    if stem != base:
        candidates.reverse()
    for candidate in candidates:
        found = _read_from(account_dir / candidate, table, local_id, account_dir)
        if found is not None:
            return found
    return None


def read_rows(account_dir: Path, keys: Iterable[tuple[str, str, int]]) -> dict[tuple[str, str, int], MessageRow]:
    """Current rows for overlay keys `(base stem, table lower, local_id)` (missing keys are absent)."""

    out: dict[tuple[str, str, int], MessageRow] = {}
    for base, table, local_id in keys:
        if base == LOCAL_STEM:
            continue
        for candidate in (f"{base}.db", f"{base}{ARCHIVE_SUFFIX}.db"):
            found = _read_from(Path(account_dir) / candidate, table, local_id, Path(account_dir))
            if found is not None:
                out[(base, table, local_id)] = found
                break
    return out


def render_rows(account_dir: Path, username: str, rows: list[MessageRow]) -> list[dict[str, Any]]:
    """Turn rows into chat API items with the same parser `/api/chat/messages` uses."""

    if not rows:
        return []
    from ..routers.chat import _append_full_messages_from_rows  # late: routers.chat imports this package

    out: list[dict[str, Any]] = []
    self_username = resolve_account_self_username(account_dir)
    for row in rows:
        merged: list[dict[str, Any]] = []
        chat_row = dict(row.as_chat_row())
        chat_row["_db_path"] = str(row.db_path or "")
        chat_row["table_name"] = row.table
        try:
            _append_full_messages_from_rows(
                merged=merged, sender_usernames=[], quote_usernames=[], pat_usernames=set(), rows=[chat_row],
                db_path=row.db_path or Path(account_dir) / f"{row.stem}.db", table_name=row.table, username=username,
                account_dir=Path(account_dir), is_group=username.endswith("@chatroom"), my_rowid=None,
                resource_conn=None, resource_chat_id=None, self_username=self_username,
            )
        except Exception:
            merged = []
        item = merged[0] if merged else {"id": row.message_id, "renderType": "text", "content": "", "type": row.local_type}
        item.pop("_forkRow", None)
        if row.is_sent:
            item["isSent"] = True
            item["senderUsername"] = self_username or item.get("senderUsername") or ""
        out.append(item)
    return out


__all__ = [
    "BadMessageId", "MessageRow", "RowUnreadable", "base_stem", "before_fingerprint", "captured_row", "chat_table",
    "content_fingerprint", "item_key", "parse_message_id", "read_row", "read_rows", "render_rows",
]
