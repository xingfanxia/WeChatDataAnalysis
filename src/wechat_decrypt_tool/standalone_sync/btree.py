"""Just enough of the SQLite b-tree format to map pages to tables and read leaf rowids.

Used on the plaintext mirror to turn "these pages changed" into "these rows of
these chat tables were rewritten", which is how in-place edits (a revoke turns
a message into a system notice with the same `local_id`) are noticed without
comparing whole tables. Format: https://sqlite.org/fileformat2.html#b_tree_pages
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from ..wechat_decrypt import PAGE_SIZE

MSG_TABLE_RE = re.compile(r"^msg_[0-9a-f]{32}$", re.IGNORECASE)
_INTERIOR_TABLE = 0x05
_LEAF_TABLE = 0x0D


def _u16(buf: Any, offset: int) -> int:
    return (buf[offset] << 8) | buf[offset + 1]


def _u32(buf: Any, offset: int) -> int:
    return int.from_bytes(bytes(buf[offset : offset + 4]), "big")


def _varint(buf: Any, pos: int) -> tuple[int, int]:
    value = 0
    for i in range(8):
        byte = buf[pos + i]
        value = (value << 7) | (byte & 0x7F)
        if byte < 0x80:
            return value, pos + i + 1
    return (value << 8) | buf[pos + 8], pos + 9


def chat_table_roots(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT name, rootpage FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        conn.close()
    return {str(name): int(root) for name, root in rows if MSG_TABLE_RE.match(str(name)) and root}


def table_pages(data: Any, roots: dict[str, int]) -> dict[int, str]:
    """page number -> owning table, for the b-trees of `roots` (interior and leaf pages)."""

    page_count = len(data) // PAGE_SIZE
    owners: dict[int, str] = {}
    for name, root in roots.items():
        stack = [root]
        while stack:
            pgno = stack.pop()
            if pgno < 1 or pgno > page_count or pgno in owners:
                continue
            owners[pgno] = name
            base = (pgno - 1) * PAGE_SIZE
            header = base + (100 if pgno == 1 else 0)
            if data[header] != _INTERIOR_TABLE:
                continue
            stack.append(_u32(data, header + 8))
            for i in range(_u16(data, header + 3)):
                cell = base + _u16(data, header + 12 + 2 * i)
                if cell + 4 <= base + PAGE_SIZE:
                    stack.append(_u32(data, cell))
    return owners


def leaf_rowids(page: bytes, pgno: int) -> list[int]:
    """Rowids of the cells on a table leaf page (empty for any other page type)."""

    header = 100 if pgno == 1 else 0
    if len(page) < PAGE_SIZE or page[header] != _LEAF_TABLE:
        return []
    out: list[int] = []
    for i in range(_u16(page, header + 3)):
        cell = _u16(page, header + 8 + 2 * i)
        if cell + 2 > PAGE_SIZE:
            break
        _payload, pos = _varint(page, cell)
        rowid, _ = _varint(page, pos)
        out.append(rowid)
    return out
