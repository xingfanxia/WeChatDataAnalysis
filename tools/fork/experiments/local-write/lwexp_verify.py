"""Independent verification for the local write-back experiment.

A strict pure-Python reader (the repo's own page decryption and WAL reader:
every page's HMAC must verify) and the header/page/schema/row comparisons the
experiment reports. Import lwexp_common first (it keeps library imports from
writing logs into the repo's output/).
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from lwexp_common import ExperimentError, assert_scratch, redact, table_label
from wechat_decrypt_tool.standalone_sync.sqlcipher import (
    EffectiveImage,
    KeyCache,
    PageKeys,
    decrypt_page,
    patch_plain_header,
    read_committed_wal,
)
from wechat_decrypt_tool.wechat_decrypt import PAGE_SIZE


# -- strict pure-Python reader ------------------------------------------------------
HEADER_FIELDS: list[tuple[str, int, int]] = [
    ("page_size", 16, 2),
    ("write_version", 18, 1),
    ("read_version", 19, 1),
    ("reserved_bytes", 20, 1),
    ("max_payload_fraction", 21, 1),
    ("min_payload_fraction", 22, 1),
    ("leaf_payload_fraction", 23, 1),
    ("change_counter", 24, 4),
    ("page_count", 28, 4),
    ("freelist_trunk", 32, 4),
    ("freelist_count", 36, 4),
    ("schema_cookie", 40, 4),
    ("schema_format", 44, 4),
    ("default_cache_size", 48, 4),
    ("largest_root_page", 52, 4),
    ("text_encoding", 56, 4),
    ("user_version", 60, 4),
    ("incremental_vacuum", 64, 4),
    ("application_id", 68, 4),
    ("version_valid_for", 92, 4),
    ("sqlite_version_number", 96, 4),
]


def parse_header(page1_plain: bytes) -> dict[str, int]:
    out = {name: int.from_bytes(page1_plain[off : off + size], "big") for name, off, size in HEADER_FIELDS}
    out["reserved_72_91_zero"] = int(page1_plain[72:92] == bytes(20))
    return out


class StrictHmacError(ExperimentError):
    pass


@dataclass
class EncryptedImage:
    """main file + committed WAL frames, as SQLite would see the database."""

    main: bytes
    wal: bytes
    image: EffectiveImage

    @classmethod
    def load(cls, main_path: Path) -> "EncryptedImage":
        main = main_path.read_bytes()
        if len(main) % PAGE_SIZE:
            raise ExperimentError("main file is not a whole number of pages")
        wal_path = Path(str(main_path) + "-wal")
        wal = wal_path.read_bytes() if wal_path.exists() else b""
        return cls(main=main, wal=wal, image=EffectiveImage(main, wal, read_committed_wal(wal)))

    @property
    def page_count(self) -> int:
        return self.image.page_count

    @property
    def wal_committed_frames(self) -> int:
        return self.image.snapshot.committed_frames

    def page(self, pgno: int) -> bytes:
        return self.image.page(pgno)


@dataclass
class PlainCopy:
    path: Path
    page_count: int
    header: dict[str, int]
    key_mode: str
    wal_committed_frames: int
    main_pages: int


def strict_decrypt(main_path: Path, key_hex: str, out_plain: Path) -> PlainCopy:
    """Decrypt main + committed WAL; every page's HMAC must verify (else fatal)."""

    assert_scratch(out_plain)
    enc = EncryptedImage.load(main_path)
    keys: PageKeys = KeyCache(key_hex).resolve(enc.page(1))
    out_plain.parent.mkdir(parents=True, exist_ok=True)
    bad: list[int] = []
    header: dict[str, int] = {}
    with open(out_plain, "wb") as stream:
        for pgno in range(1, enc.page_count + 1):
            plain, ok = decrypt_page(keys, enc.page(pgno), pgno)
            if not ok:
                bad.append(pgno)
            if pgno == 1:
                header = parse_header(plain)
                plain = patch_plain_header(plain, enc.page_count)
            stream.write(plain)
    if bad:
        out_plain.unlink()
        raise StrictHmacError(f"{len(bad)} page(s) failed HMAC verification (first: {bad[:5]})")
    return PlainCopy(
        path=out_plain,
        page_count=enc.page_count,
        header=header,
        key_mode=keys.mode,
        wal_committed_frames=enc.wal_committed_frames,
        main_pages=len(enc.main) // PAGE_SIZE,
    )


# -- comparisons ----------------------------------------------------------------------
def diff_pages(
    page_a: Callable[[int], bytes], count_a: int, page_b: Callable[[int], bytes], count_b: int
) -> dict[str, Any]:
    pages: list[int] = []
    differing_bytes = 0
    for pgno in range(1, max(count_a, count_b) + 1):
        a = page_a(pgno) if pgno <= count_a else b""
        b = page_b(pgno) if pgno <= count_b else b""
        if a == b:
            continue
        pages.append(pgno)
        if len(a) != len(b):
            differing_bytes += max(len(a), len(b))
        else:
            differing_bytes += sum(1 for x, y in zip(a, b) if x != y)
    return {
        "pagesA": count_a,
        "pagesB": count_b,
        "pagesDiffering": len(pages),
        "bytesDiffering": differing_bytes,
        "differingPageNumbers": pages[:50],
    }


def plain_pages(path: Path) -> tuple[Callable[[int], bytes], int]:
    data = path.read_bytes()
    return (lambda pgno: data[(pgno - 1) * PAGE_SIZE : pgno * PAGE_SIZE]), len(data) // PAGE_SIZE


def diff_headers(a: dict[str, int], b: dict[str, int]) -> dict[str, list[int]]:
    return {name: [a.get(name), b.get(name)] for name in sorted(set(a) | set(b)) if a.get(name) != b.get(name)}


def ro_connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _row_hash(values: Iterable[Any]) -> bytes:
    return hashlib.blake2b(repr(tuple(values)).encode("utf-8", "surrogatepass"), digest_size=16).digest()


def db_digest(path: Path) -> dict[str, Any]:
    """Per-object schema rows and per-row hashes of (typeof(c), c) for every table."""

    conn = ro_connect(path)
    try:
        master = [
            tuple(r)
            for r in conn.execute("SELECT type, name, tbl_name, rootpage, sql FROM sqlite_master ORDER BY type, name")
        ]
        tables: dict[str, Any] = {}
        for type_, name, _tbl, _root, sql in master:
            if type_ != "table":
                continue
            if sql and sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE"):
                tables[name] = {"virtual": True}
                continue
            cols = [r[1] for r in conn.execute(f"PRAGMA table_xinfo({q(name)})")]
            exprs = ", ".join(f"typeof({q(c)}), {q(c)}" for c in cols)
            try:
                cursor = conn.execute(f"SELECT rowid, {exprs} FROM {q(name)}")
                rows: Any = {r[0]: _row_hash(r[1:]) for r in cursor}
                keyed = True
            except sqlite3.OperationalError:
                rows = Counter(_row_hash(r) for r in conn.execute(f"SELECT {exprs} FROM {q(name)}"))
                keyed = False
            tables[name] = {"cols": cols, "keyed": keyed, "rows": rows}
        return {"master": master, "tables": tables}
    finally:
        conn.close()


def compare_digests(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    master_a, master_b = set(a["master"]), set(b["master"])
    tables_a, tables_b = a["tables"], b["tables"]
    rows_compared = 0
    differing: dict[str, dict[str, Any]] = {}
    for name in sorted(set(tables_a) | set(tables_b)):
        ta, tb = tables_a.get(name), tables_b.get(name)
        if ta is None or tb is None:
            differing[name] = {"missing": "a" if ta is None else "b"}
            continue
        if ta.get("virtual") or tb.get("virtual"):
            continue
        if ta["cols"] != tb["cols"] or ta["keyed"] != tb["keyed"]:
            differing[name] = {"columns": True}
            continue
        if ta["keyed"]:
            ra, rb = ta["rows"], tb["rows"]
            rows_compared += len(ra)
            added = [k for k in rb if k not in ra]
            removed = [k for k in ra if k not in rb]
            changed = [k for k in ra if k in rb and ra[k] != rb[k]]
            if added or removed or changed:
                differing[name] = {"added": len(added), "removed": len(removed), "changed": sorted(changed)[:20]}
        else:
            rows_compared += sum(ta["rows"].values())
            if ta["rows"] != tb["rows"]:
                delta = (ta["rows"] - tb["rows"]) + (tb["rows"] - ta["rows"])
                differing[name] = {"unkeyedRowsDiffering": sum(delta.values())}
    return {
        "schemaObjectsA": len(master_a),
        "schemaObjectsB": len(master_b),
        "schemaObjectsDiffering": len(master_a ^ master_b),
        "tablesCompared": len(set(tables_a) | set(tables_b)),
        "virtualTablesSkipped": sum(1 for t in tables_a.values() if t.get("virtual")),
        "rowsCompared": rows_compared,
        "tablesDiffering": {table_label(k): v for k, v in differing.items()},
        "_differingRaw": differing,
    }


def row_column_diff(a: Path, b: Path, table: str, rowid: int) -> list[str]:
    """Columns whose (typeof, value) differ for one row between two plain copies."""

    def fetch(path: Path) -> tuple[list[str], tuple]:
        conn = ro_connect(path)
        try:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_xinfo({q(table)})")]
            exprs = ", ".join(f"typeof({q(c)}), {q(c)}" for c in cols)
            row = conn.execute(f"SELECT {exprs} FROM {q(table)} WHERE rowid = ?", (rowid,)).fetchone()
            return cols, tuple(row or ())
        finally:
            conn.close()

    cols_a, row_a = fetch(a)
    cols_b, row_b = fetch(b)
    if cols_a != cols_b or not row_a or not row_b:
        return ["<row or columns missing>"]
    return [c for i, c in enumerate(cols_a) if row_a[2 * i : 2 * i + 2] != row_b[2 * i : 2 * i + 2]]


def plain_checks(path: Path) -> dict[str, Any]:
    conn = ro_connect(path)
    try:
        out: dict[str, Any] = {"sqliteVersion": sqlite3.sqlite_version}
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            out["integrityCheckOk"] = rows == [("ok",)]
            out["integrityCheckRows"] = 0 if rows == [("ok",)] else len(rows)
        except sqlite3.Error as exc:
            out["integrityCheckOk"] = False
            out["integrityCheckError"] = redact(str(exc))
        try:
            out["foreignKeyCheckRows"] = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        except sqlite3.Error as exc:
            out["foreignKeyCheckError"] = redact(str(exc))
        return out
    finally:
        conn.close()


