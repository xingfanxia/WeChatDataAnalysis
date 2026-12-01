"""SQLCipher 4 page helpers for WeChat 4.x databases.

Crypto comes from `wechat_decrypt.py`; this module only adds what an
incremental mirror needs: a per-salt key cache, a WAL reader that follows
SQLite's own recovery rules, and the "effective" encrypted image (main file
overlaid with committed WAL frames) with its per-page IV table.

Every SQLCipher page write uses a fresh random IV, so comparing IV tables
between two snapshots yields exactly the pages that were rewritten.
"""

from __future__ import annotations

import hmac
import struct
from dataclasses import dataclass
from typing import Union

from ..sqlite_wal import _checksum
from ..wechat_decrypt import (
    HMAC_SIZE,
    IV_SIZE,
    PAGE_SIZE,
    RESERVE_SIZE,
    SALT_SIZE,
    SQLITE_HEADER,
    _compute_page_hmac,
    _decrypt_page,
    _resolve_page1_key_material,
)

Buffer = Union[bytes, bytearray, memoryview, "mmap.mmap"]  # noqa: F821

IV_OFFSET = PAGE_SIZE - RESERVE_SIZE
_WAL_MAGICS = (0x377F0682, 0x377F0683)
_WAL_VERSION = 3007000
_WAL_HEADER = 32
_FRAME_HEADER = 24


class KeyMismatchError(ValueError):
    """The account key does not authenticate this database's page 1."""


@dataclass(frozen=True)
class PageKeys:
    enc_key: bytes
    mac_key: bytes
    mode: str


class KeyCache:
    """Resolves (and caches per salt) the page keys for one account key."""

    def __init__(self, key_hex: str) -> None:
        key = bytes.fromhex(str(key_hex or "").strip())
        if len(key) != 32:
            raise ValueError("db key must be 64 hex characters")
        self._key = key
        self._by_salt: dict[bytes, PageKeys] = {}
        self._failed: set[bytes] = set()

    def resolve(self, page1: bytes) -> PageKeys:
        salt = bytes(page1[:SALT_SIZE])
        cached = self._by_salt.get(salt)
        if cached is not None:
            return cached
        if salt in self._failed:
            raise KeyMismatchError("db key does not match this database")
        resolved = _resolve_page1_key_material(self._key, bytes(page1[:PAGE_SIZE]))
        if resolved is None:
            self._failed.add(salt)
            raise KeyMismatchError("db key does not match this database")
        keys = PageKeys(enc_key=resolved[0], mac_key=resolved[1], mode=resolved[2])
        self._by_salt[salt] = keys
        return keys


def decrypt_page(keys: PageKeys, page: bytes, pgno: int) -> tuple[bytes, bool]:
    """Return (plain page, hmac_ok). Plain pages keep the zeroed reserve tail."""

    page = bytes(page)
    hmac_ok = hmac.compare_digest(page[-HMAC_SIZE:], _compute_page_hmac(keys.mac_key, page, pgno))
    return _decrypt_page(keys.enc_key, page, pgno), hmac_ok


def patch_plain_header(page1: bytes, page_count: int) -> bytes:
    """Make a decrypted page 1 a standalone rollback-journal database header."""

    out = bytearray(page1)
    if out[:16] != SQLITE_HEADER:
        raise ValueError("decrypted page 1 has no SQLite header")
    # Readers must not create -wal/-shm beside the mirror or published copy.
    if out[18:20] == b"\x02\x02":
        out[18:20] = b"\x01\x01"
    out[28:32] = int(page_count).to_bytes(4, "big")
    return bytes(out)


@dataclass(frozen=True)
class WalSnapshot:
    frames: dict[int, int]  # pgno -> offset of the encrypted page inside the WAL
    db_size: int  # page count after the last valid commit, 0 when none
    committed_frames: int


EMPTY_WAL = WalSnapshot(frames={}, db_size=0, committed_frames=0)


def read_committed_wal(wal: Buffer, page_size: int = PAGE_SIZE) -> WalSnapshot:
    """Committed frames of a WAL, using SQLite's recovery rules.

    A frame belongs to the current WAL only if its salts match the header and
    its checksum continues the chain; the first frame that fails either test
    ends the log.  Only frames up to the last commit frame count.  A WAL that
    is being created or was reset without frames yields nothing.
    """

    if len(wal) < _WAL_HEADER:
        return EMPTY_WAL
    header = bytes(wal[:_WAL_HEADER])
    magic, version, wal_page_size = struct.unpack(">III", header[:12])
    if magic not in _WAL_MAGICS or version != _WAL_VERSION or wal_page_size != page_size:
        return EMPTY_WAL
    endian = "<" if magic == 0x377F0682 else ">"
    state = _checksum(header[:24], endian)
    if state != struct.unpack(">II", header[24:32]):
        return EMPTY_WAL
    salt = header[16:24]
    frame_size = _FRAME_HEADER + page_size
    pending: dict[int, int] = {}
    committed: dict[int, int] = {}
    db_size = 0
    committed_frames = 0
    for offset in range(_WAL_HEADER, len(wal) - frame_size + 1, frame_size):
        frame_header = bytes(wal[offset : offset + _FRAME_HEADER])
        if frame_header[8:16] != salt:
            break
        pgno, commit_size = struct.unpack(">II", frame_header[:8])
        if pgno == 0:
            break
        page_offset = offset + _FRAME_HEADER
        state = _checksum(
            bytes(wal[page_offset : page_offset + page_size]),
            endian,
            _checksum(frame_header[:8], endian, state),
        )
        if state != struct.unpack(">II", frame_header[16:24]):
            break
        pending[pgno] = page_offset
        if commit_size:
            committed.update(pending)
            pending.clear()
            db_size = int(commit_size)
            committed_frames = (offset + frame_size - _WAL_HEADER) // frame_size
    if not db_size:
        return EMPTY_WAL
    return WalSnapshot(
        frames={pgno: off for pgno, off in committed.items() if pgno <= db_size},
        db_size=db_size,
        committed_frames=committed_frames,
    )


class EffectiveImage:
    """The encrypted database as SQLite would see it: main file + committed WAL."""

    def __init__(self, main: Buffer, wal: Buffer, snapshot: WalSnapshot) -> None:
        self.main = main
        self.wal = wal
        self.snapshot = snapshot
        main_pages = len(main) // PAGE_SIZE
        self.page_count = snapshot.db_size or main_pages
        missing = [p for p in range(main_pages + 1, self.page_count + 1) if p not in snapshot.frames]
        if missing:
            raise ValueError("WAL commit extends the database without the extension pages")

    def page(self, pgno: int) -> bytes:
        offset = self.snapshot.frames.get(pgno)
        if offset is not None:
            return bytes(self.wal[offset : offset + PAGE_SIZE])
        start = (pgno - 1) * PAGE_SIZE
        return bytes(self.main[start : start + PAGE_SIZE])

    def iv_table(self) -> bytes:
        main = self.main
        frames = self.snapshot.frames
        parts: list[bytes] = []
        append = parts.append
        for pgno in range(1, self.page_count + 1):
            offset = frames.get(pgno)
            if offset is not None:
                append(bytes(self.wal[offset + IV_OFFSET : offset + IV_OFFSET + IV_SIZE]))
            else:
                start = (pgno - 1) * PAGE_SIZE + IV_OFFSET
                append(main[start : start + IV_SIZE])
        return b"".join(parts)


def changed_pages(old_ivs: bytes, new_ivs: bytes) -> list[int]:
    """1-based page numbers whose IV differs, plus pages beyond the old table."""

    old_view = memoryview(old_ivs)
    new_view = memoryview(new_ivs)
    common = min(len(old_ivs), len(new_ivs)) // IV_SIZE * IV_SIZE
    block = 64 * IV_SIZE
    out: list[int] = []
    for start in range(0, common, block):
        end = min(start + block, common)
        if old_view[start:end] == new_view[start:end]:
            continue
        for offset in range(start, end, IV_SIZE):
            if old_view[offset : offset + IV_SIZE] != new_view[offset : offset + IV_SIZE]:
                out.append(offset // IV_SIZE + 1)
    out.extend(range(common // IV_SIZE + 1, len(new_ivs) // IV_SIZE + 1))
    return out
