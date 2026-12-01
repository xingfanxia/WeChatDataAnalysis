"""Page-exact plaintext mirror of one live WeChat database.

The mirror is a private file that always equals "decrypt(main + committed
WAL)" of the live database.  Updates rewrite only the pages whose IV changed,
so a steady-state refresh costs a scan of the IV column plus a handful of
AES page decrypts.  Published output databases are cloned from the mirror.

The live database is never opened with SQLite and never written: it is
APFS-cloned (or read) into a private temp dir, and the clone is only accepted
when the main file and WAL did not change while it was taken.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import json
import mmap
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from ..wechat_decrypt import PAGE_SIZE
from .btree import chat_table_roots, leaf_rowids, table_pages
from .sqlcipher import (
    IV_SIZE,
    EffectiveImage,
    KeyCache,
    changed_pages,
    decrypt_page,
    patch_plain_header,
    read_committed_wal,
)

_META_VERSION = 1
# Above this many rewritten pages (a vacuum, a bulk import) in-place edit
# tracking is skipped for that update; row retention does not depend on it.
_TRACK_PAGE_LIMIT = 5000


class SourceBusyError(RuntimeError):
    """The live files kept changing while we tried to take a snapshot."""


class SourceNotReadyError(RuntimeError):
    """The live database is missing or smaller than one page."""


_clonefile_fn: Any = None


def _clonefile():
    global _clonefile_fn
    if _clonefile_fn is None:
        _clonefile_fn = False
        if sys.platform == "darwin":
            try:
                libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
                fn = libc.clonefile
                fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
                fn.restype = ctypes.c_int
                _clonefile_fn = fn
            except Exception:
                _clonefile_fn = False
    return _clonefile_fn or None


def clone_file(src: Path, dst: Path) -> bool:
    """APFS clone `src` to a new file `dst`. False when cloning is unavailable."""

    fn = _clonefile()
    if fn is None:
        return False
    return fn(os.fsencode(str(src)), os.fsencode(str(dst)), 0) == 0


def _stat_tuple(path: Path) -> Optional[tuple[int, int, int]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return (int(st.st_size), int(st.st_mtime_ns), int(st.st_ino))


def source_signature(main: Path) -> tuple[Any, Any]:
    return (_stat_tuple(main), _stat_tuple(Path(str(main) + "-wal")))


@contextmanager
def capture_source(main: Path, tmp_dir: Path, *, attempts: int = 6) -> Iterator[tuple[Any, bytes, tuple]]:
    """Yield (main buffer, wal bytes, signature) of a consistent source snapshot."""

    wal = Path(str(main) + "-wal")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for attempt in range(attempts):
        before = source_signature(main)
        if before[0] is None or before[0][0] < PAGE_SIZE:
            raise SourceNotReadyError(f"{main.name} is missing or empty")
        token = f"{os.getpid()}-{time.monotonic_ns()}"
        main_clone = tmp_dir / f"{main.name}.{token}"
        wal_clone = tmp_dir / f"{main.name}-wal.{token}"
        main_buf: Any = None
        stream = None
        try:
            if clone_file(main, main_clone) and (before[1] is None or clone_file(wal, wal_clone)):
                after = source_signature(main)
                if after == before:
                    stream = open(main_clone, "rb")
                    main_buf = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
                    wal_bytes = wal_clone.read_bytes() if before[1] is not None else b""
            else:
                # No APFS clone (other volume/OS): read directly, then re-check.
                main_buf = main.read_bytes()
                wal_bytes = wal.read_bytes() if before[1] is not None else b""
                if source_signature(main) != before:
                    main_buf = None
        except FileNotFoundError:
            main_buf = None
        finally:
            for path in (main_clone, wal_clone):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
        if main_buf is not None:
            try:
                yield main_buf, wal_bytes, before
            finally:
                if isinstance(main_buf, mmap.mmap):
                    main_buf.close()
                if stream is not None:
                    stream.close()
            return
        if stream is not None:
            stream.close()
        time.sleep(0.05 * (attempt + 1))
    raise SourceBusyError(f"{main.name} kept changing while it was being read")


@dataclass(frozen=True)
class MirrorUpdate:
    name: str
    changed: bool
    rebuilt: bool
    changed_pages: int
    page_count: int
    wal_frames: int
    hmac_warnings: int
    elapsed_ms: float
    # chat table -> rowids that sat on rewritten pages before and after this
    # update (candidates for in-place edits). None when not tracked.
    touched_rows: Optional[dict[str, list[int]]] = None


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


class DatabaseMirror:
    def __init__(self, name: str, source: Path, mirror_dir: Path, tmp_dir: Path) -> None:
        self.name = name
        self.source = Path(source)
        self.path = Path(mirror_dir) / name
        self._ivs_path = Path(mirror_dir) / f"{name}.ivs"
        self._meta_path = Path(mirror_dir) / f"{name}.json"
        self._tmp_dir = Path(tmp_dir)
        self._ivs: Optional[bytes] = None
        self._owners: Optional[tuple[int, dict[int, str]]] = None  # (generation, page -> chat table)
        try:
            self._meta: dict[str, Any] = json.loads(self._meta_path.read_text(encoding="utf-8"))
        except Exception:
            self._meta = {}

    # -- state -----------------------------------------------------------
    @property
    def synced_signature(self) -> Any:
        value = self._meta.get("sourceSig")
        return _tupleize(value) if value is not None else None

    @property
    def page_count(self) -> int:
        return int(self._meta.get("pages") or 0)

    @property
    def generation(self) -> int:
        """Bumped whenever mirror content changes; compared with what was published."""

        return int(self._meta.get("generation") or 0)

    def _load_ivs(self) -> Optional[bytes]:
        if self._ivs is None:
            try:
                self._ivs = self._ivs_path.read_bytes()
            except FileNotFoundError:
                self._ivs = None
        return self._ivs

    def is_valid(self) -> bool:
        if self._meta.get("version") != _META_VERSION:
            return False
        pages = self.page_count
        ivs = self._load_ivs()
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return False
        return bool(pages and ivs is not None and len(ivs) == pages * IV_SIZE and size == pages * PAGE_SIZE)

    def is_current(self) -> bool:
        return self.is_valid() and self.synced_signature == source_signature(self.source)

    # -- update ----------------------------------------------------------
    def _page_owners(self) -> dict[int, str]:
        cached = self._owners
        if cached is not None and cached[0] == self.generation:
            return cached[1]
        with open(self.path, "rb") as stream:
            data = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                owners = table_pages(data, chat_table_roots(self.path))
            finally:
                data.close()
        self._owners = (self.generation, owners)
        return owners

    def update(self, keys: KeyCache, *, force_full: bool = False, track_rows: bool = False) -> MirrorUpdate:
        started = time.perf_counter()
        with capture_source(self.source, self._tmp_dir) as (main, wal, signature):
            image = EffectiveImage(main, wal, read_committed_wal(wal))
            page1 = image.page(1)
            page_keys = keys.resolve(page1)
            salt_id = hashlib.sha256(page1[:16]).hexdigest()[:16]
            new_ivs = image.iv_table()
            old_ivs = self._load_ivs()
            rebuild = bool(force_full or not self.is_valid() or self._meta.get("salt") != salt_id)
            touched_rows: Optional[dict[str, list[int]]] = None
            if rebuild:
                hmac_warnings = self._rebuild(image, page_keys)
                touched = image.page_count
                self._owners = None
            else:
                pages = changed_pages(old_ivs or b"", new_ivs)
                if image.page_count != self.page_count and 1 not in pages:
                    pages.insert(0, 1)
                track = track_rows and 0 < len(pages) <= _TRACK_PAGE_LIMIT
                before = self._rows_on_pages(pages, None) if track else {}
                plain_pages: Optional[dict[int, bytes]] = {} if track else None
                hmac_warnings = self._patch(image, page_keys, pages, keep=plain_pages) if pages else 0
                touched = len(pages)
            self._ivs = new_ivs
            _atomic_write(self._ivs_path, new_ivs)
            generation = self.generation + (1 if (rebuild or touched) else 0)
            self._meta = {
                "version": _META_VERSION,
                "generation": generation,
                "pages": image.page_count,
                "salt": salt_id,
                "keyMode": page_keys.mode,
                "sourceSig": signature,
                "updatedAt": int(time.time() * 1000),
            }
            _atomic_write(self._meta_path, json.dumps(self._meta).encode("utf-8"))
            if not rebuild and track_rows and plain_pages is not None:
                after = self._rows_on_pages(pages, plain_pages)
                touched_rows = {
                    table: sorted(ids & after[table]) for table, ids in before.items() if ids & after.get(table, set())
                }
            return MirrorUpdate(
                name=self.name,
                changed=bool(rebuild or touched),
                rebuilt=rebuild,
                changed_pages=int(touched),
                page_count=image.page_count,
                wal_frames=image.snapshot.committed_frames,
                hmac_warnings=hmac_warnings,
                elapsed_ms=round((time.perf_counter() - started) * 1000.0, 1),
                touched_rows=touched_rows,
            )

    def _rows_on_pages(self, pages: list[int], plain_pages: Optional[dict[int, bytes]]) -> dict[str, set[int]]:
        """chat table -> rowids on `pages`, read from the mirror (or from freshly decrypted pages)."""

        owners = self._page_owners()
        out: dict[str, set[int]] = {}
        with open(self.path, "rb") as stream:
            for pgno in pages:
                table = owners.get(pgno)
                if table is None:
                    continue
                page = plain_pages.get(pgno) if plain_pages is not None else None
                if page is None:
                    page = os.pread(stream.fileno(), PAGE_SIZE, (pgno - 1) * PAGE_SIZE)
                out.setdefault(table, set()).update(leaf_rowids(page, pgno))
        return out

    def _plain(self, image: EffectiveImage, keys: Any, pgno: int) -> tuple[bytes, bool]:
        plain, ok = decrypt_page(keys, image.page(pgno), pgno)
        if pgno == 1:
            plain = patch_plain_header(plain, image.page_count)
        return plain, ok

    def _rebuild(self, image: EffectiveImage, keys: Any) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.name}.rebuild")
        warnings = 0
        with open(tmp, "wb") as stream:
            for pgno in range(1, image.page_count + 1):
                plain, ok = self._plain(image, keys, pgno)
                warnings += 0 if ok else 1
                stream.write(plain)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.path)
        return warnings

    def _patch(self, image: EffectiveImage, keys: Any, pages: list[int], *, keep: Optional[dict[int, bytes]] = None) -> int:
        warnings = 0
        fd = os.open(self.path, os.O_RDWR)
        try:
            for pgno in pages:
                plain, ok = self._plain(image, keys, pgno)
                warnings += 0 if ok else 1
                os.pwrite(fd, plain, (pgno - 1) * PAGE_SIZE)
                if keep is not None:
                    keep[pgno] = plain
            os.ftruncate(fd, image.page_count * PAGE_SIZE)
            os.fsync(fd)
        finally:
            os.close(fd)
        return warnings


def _tupleize(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_tupleize(v) for v in value)
    return value
