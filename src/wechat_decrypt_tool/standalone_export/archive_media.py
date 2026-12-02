"""Fork: carry WeChat's own chat and Moments media in an account archive.

In standalone mode chat images, videos (and their covers), files and the
Moments cache are read from WeChat's own account folder each time they are
opened. The account archive packs the app's account folder, so without this
module none of that media travels with it.

With ``include_media`` the archive gets a copy of the media parts of WeChat's
account folder under ``<account>/wechat_media/``, keeping WeChat's relative
paths and file names. Encrypted images are decrypted while the archive is
written (no key goes into the archive); everything else is copied byte for
byte. After import, :func:`imported_media_dir` makes that copy the snapshot's
WeChat folder, so the existing lookups (``hardlink.db``, per-chat attachment
probes, merged-record media, the video index, file lookup, the Moments cache
keys) run unchanged against it.

WeChat's folder is only ever read. See ``docs/fork/exports.md``.
"""

from __future__ import annotations

import os
import re
import stat
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

MEDIA_DIR_NAME = "wechat_media"
MEDIA_KINDS = ("images", "videos", "files", "moments")

# Encrypted images are decrypted in memory; anything larger is not an image.
MAX_DECRYPT_BYTES = 64 * 1024 * 1024
_COPY_CHUNK = 1024 * 1024
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_WECHAT_DAT_SIGNATURES = (b"\x07\x08V1\x08\x07", b"\x07\x08V2\x08\x07")
_V1_FIXED_AES_KEY = b"cfcd208495d565ef"


def imported_media_dir(account_dir: Path) -> Optional[Path]:
    """The WeChat media copy an imported archive brought along, if any."""
    path = Path(account_dir) / MEDIA_DIR_NAME
    return path if path.is_dir() else None


def normalize_media_kinds(value: Any) -> tuple[str, ...]:
    """Selected kinds in canonical order; None/empty means all. Raises ValueError on unknown kinds."""
    if value is None:
        return MEDIA_KINDS
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    wanted = {str(item or "").strip().lower() for item in value if str(item or "").strip()}
    if not wanted:
        return MEDIA_KINDS
    unknown = sorted(wanted - set(MEDIA_KINDS))
    if unknown:
        raise ValueError(f"Unknown media kind: {', '.join(unknown)}")
    return tuple(kind for kind in MEDIA_KINDS if kind in wanted)


def classify_media_path(parts: tuple[str, ...]) -> str:
    """Media kind of a file, from its path parts relative to WeChat's account folder ('' = not media)."""
    if len(parts) < 3:
        return ""
    top, second = parts[0], parts[1]
    if top == "msg":
        if second == "video":
            return "videos"
        if second == "file":
            return "files"
        if second == "attach":
            # msg/attach/<chat>/<month>/{Img,Rec/<id>/{Img,V,F}}/...
            inner = parts[2:-1]
            if "V" in inner:
                return "videos"
            if "F" in inner:
                return "files"
            return "images"
        return ""
    if top == "cache" and _MONTH_RE.match(second) and len(parts) >= 4:
        if parts[2] == "Message":
            return "images"
        if parts[2] == "Sns":
            return "moments"
        return ""
    if parts[:3] == ("business", "sns", "bkg") and len(parts) >= 4:
        return "moments"
    return ""


def _scan_roots(wechat_dir: Path, kinds: tuple[str, ...]) -> list[Path]:
    roots: list[Path] = []
    if {"images", "videos", "files"} & set(kinds):
        roots.append(wechat_dir / "msg" / "attach")
    if "videos" in kinds:
        roots.append(wechat_dir / "msg" / "video")
    if "files" in kinds:
        roots.append(wechat_dir / "msg" / "file")
    cache_subdirs = [name for kind, name in (("images", "Message"), ("moments", "Sns")) if kind in kinds]
    if cache_subdirs:
        try:
            with os.scandir(wechat_dir / "cache") as entries:
                months = sorted(e.path for e in entries if _MONTH_RE.match(e.name) and e.is_dir(follow_symlinks=False))
        except OSError:
            months = []
        for month in months:
            roots.extend(Path(month) / name for name in cache_subdirs)
    if "moments" in kinds:
        roots.append(wechat_dir / "business" / "sns" / "bkg")
    return roots


@dataclass(frozen=True)
class MediaItem:
    path: Path
    rel: str
    kind: str
    size: int
    mtime: float
    mode: int
    month: str


def scan_wechat_media(
    wechat_dir: Path,
    kinds: Iterable[str] = MEDIA_KINDS,
    *,
    check_cancel: Optional[Callable[[], None]] = None,
) -> list[MediaItem]:
    """List media files of the selected kinds under WeChat's account folder (stat only, nothing is read)."""
    selected = normalize_media_kinds(list(kinds))
    base = os.path.abspath(os.fspath(wechat_dir))
    items: list[MediaItem] = []
    for root in _scan_roots(Path(base), selected):
        stack = [os.fspath(root)]
        while stack:
            if check_cancel is not None:
                check_cancel()
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    entry_list = list(entries)
            except OSError:
                continue
            for entry in entry_list:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                parts = tuple(Path(os.path.relpath(entry.path, base)).parts)
                kind = classify_media_path(parts)
                if kind not in selected:
                    continue
                items.append(
                    MediaItem(
                        path=Path(entry.path),
                        rel="/".join(parts),
                        kind=kind,
                        size=int(st.st_size),
                        mtime=float(st.st_mtime),
                        mode=int(st.st_mode),
                        month=next((p for p in parts if _MONTH_RE.match(p)), ""),
                    )
                )
    return items


def plan_media(items: list[MediaItem], max_bytes: Optional[int] = None) -> list[MediaItem]:
    """Newest month first; with ``max_bytes`` (a debugging cap) stop before the cap is exceeded."""
    ordered = sorted(sorted(items, key=lambda item: item.rel), key=lambda item: item.month, reverse=True)
    if not max_bytes or max_bytes <= 0:
        return ordered
    planned: list[MediaItem] = []
    total = 0
    for item in ordered:
        if total + item.size > max_bytes:
            break
        planned.append(item)
        total += item.size
    return planned


def summarize_media(items: Iterable[MediaItem]) -> dict[str, dict[str, int]]:
    summary = {kind: {"files": 0, "bytes": 0} for kind in MEDIA_KINDS}
    for item in items:
        bucket = summary[item.kind]
        bucket["files"] += 1
        bucket["bytes"] += int(item.size)
    return summary


def is_safe_archive_rel(rel: str) -> bool:
    """Names the archive importer accepts unchanged (it rejects ':' and splits on backslashes)."""
    parts = rel.split("/")
    return all(part not in {"", ".", ".."} and not any(ch in part for ch in ":\\\x00") for part in parts)


# ---------------------------------------------------------------------------
# decryption (same primitives and order as the media endpoints)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ImageKeys:
    xor: Optional[int]
    aes: bytes


def load_image_keys(account_dir: Path) -> ImageKeys:
    """The account's image keys, read once per export. They are used in memory only."""
    from ..media_helpers import _load_media_keys

    keys = _load_media_keys(account_dir)
    xor: Optional[int]
    try:
        xor = int(keys.get("xor")) if keys.get("xor") is not None else None
    except (TypeError, ValueError):
        xor = None
    if xor is not None and not 0 <= xor <= 255:
        xor = None
    aes = str(keys.get("aes") or "").strip()
    return ImageKeys(xor=xor, aes=aes[:16].encode("ascii", errors="ignore") if len(aes) >= 16 else b"")


def _is_plain_media_head(head: bytes) -> bool:
    from ..media_helpers import _detect_image_media_type

    if head[:4] == b"wxgf" or (len(head) >= 8 and head[4:8] == b"ftyp"):
        return True
    return _detect_image_media_type(head[:32]) != "application/octet-stream"


def _plain_media_bytes(data: bytes) -> Optional[bytes]:
    """Decrypted payload as `_read_and_maybe_decrypt_media` would serve it (wxgf is kept; the reader converts it).

    Like the reader, an image whose header is right but whose trailer is missing (a partial
    download) is kept; each endpoint applies its own validity check when it serves it.
    """
    from ..media_helpers import _detect_image_media_type, _is_probably_valid_image, _try_strip_media_prefix

    if not data:
        return None
    if data[:4] == b"wxgf" or (len(data) >= 8 and data[4:8] == b"ftyp"):
        return data
    media_type = _detect_image_media_type(data[:32])
    if media_type != "application/octet-stream" and _is_probably_valid_image(data, media_type):
        return data
    stripped, stripped_type = _try_strip_media_prefix(data)
    if stripped_type != "application/octet-stream":
        return stripped
    if media_type != "application/octet-stream":
        return data
    return None


def decrypt_wechat_image(data: bytes, keys: ImageKeys) -> Optional[bytes]:
    """Decrypt a WeChat image file (V1/V2 `.dat` or XOR); None when it cannot be made into plain media."""
    from ..media_helpers import (
        _decrypt_wechat_dat_v3,
        _decrypt_wechat_dat_v4,
        _detect_wechat_dat_version,
        _try_xor_decrypt_by_magic,
    )

    version = _detect_wechat_dat_version(data)
    decrypted: Optional[bytes] = None
    if keys.xor is not None:
        try:
            if version == 0:
                decrypted = _decrypt_wechat_dat_v3(data, keys.xor)
            elif version == 1:
                decrypted = _decrypt_wechat_dat_v4(data, keys.xor, _V1_FIXED_AES_KEY)
            elif version == 2 and keys.aes:
                decrypted = _decrypt_wechat_dat_v4(data, keys.xor, keys.aes)
        except Exception:
            decrypted = None
    plain = _plain_media_bytes(decrypted) if decrypted else None
    if plain is not None:
        return plain
    if version in (0, -1):
        guessed, media_type = _try_xor_decrypt_by_magic(data)
        if guessed is not None and media_type:
            return guessed
    return None


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------


@dataclass
class MediaWriteStats:
    written: int = 0
    decrypted: int = 0
    written_bytes: int = 0
    failures: dict[str, int] = field(default_factory=lambda: {"unreadable": 0, "undecryptable": 0, "unsafeName": 0})

    @property
    def failed(self) -> int:
        return sum(self.failures.values())


def _zip_info(arcname: str, mtime: float, mode: int) -> zipfile.ZipInfo:
    modified = time.localtime(mtime)[:6]
    if modified[0] < 1980:
        modified = (1980, 1, 1, 0, 0, 0)
    info = zipfile.ZipInfo(arcname, modified)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = (mode & 0xFFFF) << 16
    return info


class _SourceReadError(Exception):
    """Reading WeChat's file failed after its entry was started."""


def _drop_partial_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
    """Remove an entry whose source failed mid-copy and rewind the archive to where it started."""
    if archive.filelist and archive.filelist[-1] is info:
        archive.filelist.pop()
        archive.NameToInfo.pop(info.filename, None)
    archive.fp.seek(info.header_offset)
    archive.fp.truncate()
    archive.start_dir = info.header_offset


def _stream_into_zip(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    source,
    size: int,
    check_cancel: Callable[[], None],
) -> int:
    """Copy at most ``size`` bytes (the size when the file was opened) into a new stored entry.

    A read error drops the partial entry, so a file WeChat is changing never leaves a
    truncated entry behind. Write errors (e.g. a full disk) propagate and fail the export.
    """
    info.file_size = size
    written = 0
    try:
        with archive.open(info, "w", force_zip64=True) as target:
            while written < size:
                check_cancel()
                try:
                    chunk = source.read(min(_COPY_CHUNK, size - written))
                except OSError as exc:
                    raise _SourceReadError() from exc
                if not chunk:
                    break
                target.write(chunk)
                written += len(chunk)
    except _SourceReadError:
        _drop_partial_entry(archive, info)
        raise
    return written


def write_media_item(
    writer: Any,
    archive: zipfile.ZipFile,
    item: MediaItem,
    arcname: str,
    *,
    keys: ImageKeys,
    stats: MediaWriteStats,
    check_cancel: Callable[[], None],
) -> None:
    """Add one media file to the archive; a file that cannot be read or decrypted is counted and skipped.

    ``writer`` is the export's IntegrityZipWriter (records entries when upstream sealing is on),
    ``archive`` the raw ZipFile it wraps (used to stream and, on a read error, roll back).
    """
    if not is_safe_archive_rel(item.rel):
        stats.failures["unsafeName"] += 1
        return
    info = _zip_info(arcname, item.mtime, item.mode)
    try:
        source = open(item.path, "rb")
    except OSError:
        stats.failures["unreadable"] += 1
        return
    with source:
        data: Optional[bytes] = None
        try:
            size = os.fstat(source.fileno()).st_size
            head = source.read(64)
            source.seek(0)
            may_be_encrypted = item.kind in {"images", "moments"} and not _is_plain_media_head(head)
            if may_be_encrypted and size <= MAX_DECRYPT_BYTES:
                data = source.read(size)
                source.seek(0)
        except OSError:
            stats.failures["unreadable"] += 1
            return
        if data is not None:
            plain = decrypt_wechat_image(data, keys)
            if plain is not None:
                writer.writestr(info, plain)
                stats.written += 1
                stats.decrypted += 1
                stats.written_bytes += len(plain)
                return
        if may_be_encrypted and head[:6] in _WECHAT_DAT_SIGNATURES:
            # Encrypted and not decryptable here: useless without a key, so it stays out.
            stats.failures["undecryptable"] += 1
            return
        try:
            written = _stream_into_zip(archive, info, source, size, check_cancel)
        except _SourceReadError:
            stats.failures["unreadable"] += 1
            return
    writer.add_file_entry(item.path, arcname)
    stats.written += 1
    stats.written_bytes += written


def media_arcname(account_prefix: str, item: MediaItem) -> str:
    return f"{account_prefix}/{MEDIA_DIR_NAME}/{item.rel}"


__all__ = [
    "MEDIA_DIR_NAME",
    "MEDIA_KINDS",
    "ImageKeys",
    "MediaItem",
    "MediaWriteStats",
    "classify_media_path",
    "decrypt_wechat_image",
    "imported_media_dir",
    "is_safe_archive_rel",
    "load_image_keys",
    "media_arcname",
    "normalize_media_kinds",
    "plan_media",
    "scan_wechat_media",
    "summarize_media",
    "write_media_item",
]
