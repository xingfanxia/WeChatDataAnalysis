"""Local files behind chat and Favorites attachments, read only inside trusted trees (fork).

Agent tools never take a path. They pass a message ref (or a favorite id) and
the server finds the file from what WeChat stored for that attachment:

- a file message (or a Favorites file): the md5 WeChat recorded, resolved the
  way the chat UI's "show in folder" does
  (`media_helpers._resolve_media_path_for_kind`, kind `file`); the file must lie
  under `<wxid dir>/msg/file`, and **the md5 of the bytes read must equal the
  recorded md5** (the resolver can return another chat's file of the same name);
- a file inside a forwarded chat history: WeChat keeps it at
  `<wxid dir>/msg/attach/<md5(chat)>/<YYYY-MM>/Rec/<record>/F/<item index>/<file name>`;
  the stored size is required and must match, a stored checksum must match the
  bytes, and two candidates with different content are refused as ambiguous.

Every read is anchored at a trusted directory (the account's WeChat folder as
configured, or the app's own account folder) and walks down one component at a
time with `O_NOFOLLOW` relative to the parent's descriptor: no symlink below the
root is followed, so a symlinked `msg/file`, a swapped ancestor or a `..` in a
stored name cannot lead outside. The last component must be a regular file.
Files over `file_text.MAX_FILE_BYTES` are not read.

Errors never contain local paths. Read-only: nothing here writes to WeChat's folders.
"""

from __future__ import annotations

import datetime
import errno
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .file_text import MAX_FILE_BYTES
from .registry import ToolError

_MD5_RE = re.compile(r"^[0-9a-f]{32}\Z")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}\Z")
_MONTH_RE = re.compile(r"^[0-9]{4}-[0-9]{2}\Z")
MAX_RECORD_DIRS_SCANNED = 20_000
MAX_RECORD_CANDIDATES = 8

NOT_HERE = "The file is not on this computer (WeChat never downloaded it, or it was cleaned up)."
MISMATCH = (
    "The file found on this computer is not the one this message sent (its checksum differs; WeChat may have "
    "stored another file under the same name). Refusing to read it."
)
AMBIGUOUS = "Several different files match this forwarded item; cannot tell which one it is, so none is read."
UNCONFIRMED = "WeChat stored neither a size nor a checksum for this forwarded file, so it cannot be identified safely."
OUTSIDE = "Refusing a file outside WeChat's folder for this account (or reached through a symbolic link)."

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)


@dataclass(frozen=True)
class LocalFile:
    name: str      # base name of the file on disk
    size: int
    data: bytes
    key: tuple     # (device, inode, size, mtime_ns, md5 of the bytes): identity for the text cache


# --------------------------------------------------------------------------- descriptor-anchored reads


def tree_parts(root: Path, candidate: Path) -> Optional[list[str]]:
    """Components of `candidate` below `root` (lexically, after normalising); None if not below it."""

    cand = os.path.normpath(os.fspath(candidate))
    for base in dict.fromkeys((os.path.normpath(os.fspath(root)), os.path.realpath(os.fspath(root)))):
        if cand.startswith(base.rstrip(os.sep) + os.sep):
            parts = cand[len(base.rstrip(os.sep)) + 1:].split(os.sep)
            if parts and all(p not in ("", ".", "..") for p in parts):
                return parts
    return None


def open_in_tree(root: Path, parts: list[str]) -> int:
    """Open `root/parts...` for reading without following any symlink below `root`. Returns a descriptor."""

    if not parts or any(p in ("", ".", "..") or "/" in p or "\0" in p for p in parts):
        raise ToolError(OUTSIDE)
    try:
        dfd = os.open(os.fspath(root), _DIR_FLAGS)  # the trusted root itself, as configured
    except OSError as exc:
        raise ToolError("WeChat's folder for this account is not on this computer.") from exc
    try:
        for part in parts[:-1]:
            try:
                nfd = os.open(part, _DIR_FLAGS | _NOFOLLOW, dir_fd=dfd)
            except OSError as exc:
                raise ToolError(_open_error(exc)) from exc
            os.close(dfd)
            dfd = nfd
        try:
            fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=dfd)
        except OSError as exc:
            raise ToolError(_open_error(exc)) from exc
    finally:
        os.close(dfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise ToolError("The attachment is not a regular file.")
    return fd


def _open_error(exc: OSError) -> str:
    # O_NOFOLLOW on a symlink fails with ELOOP (or ENOTDIR for O_DIRECTORY on some systems).
    return OUTSIDE if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK) else NOT_HERE


def stat_in_tree(root: Path, parts: list[str]) -> os.stat_result:
    fd = open_in_tree(root, parts)
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def read_in_tree(root: Path, parts: list[str], max_bytes: int = MAX_FILE_BYTES) -> tuple[bytes, os.stat_result]:
    """Read a whole regular file under `root` (descriptor-anchored); refuses files over `max_bytes`."""

    fd = open_in_tree(root, parts)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if st.st_size > max_bytes:
            raise ToolError(
                f"The file is {st.st_size / (1024 * 1024):.1f} MB; files over {max_bytes // (1024 * 1024)} MB are not read."
            )
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ToolError(f"The file is over {max_bytes // (1024 * 1024)} MB; it is not read.")
    return data, st


# --------------------------------------------------------------------------- account folders


def _account_dirs(account: Optional[str]) -> tuple[Path, Path]:
    from fastapi import HTTPException

    from .. import media_helpers

    try:
        account_dir = media_helpers._resolve_account_dir(account)
    except HTTPException as exc:
        raise ToolError("That account is not available.") from exc
    wxid_dir = media_helpers._resolve_account_wxid_dir(account_dir)
    if not wxid_dir:
        raise ToolError("WeChat's folder for this account is not on this computer.")
    return Path(account_dir), Path(wxid_dir)


def _local_file(name: str, data: bytes, st: os.stat_result) -> LocalFile:
    digest = hashlib.md5(data).hexdigest()
    return LocalFile(name=name, size=len(data), data=data, key=(st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, digest))


def read_attachment_file(account: Optional[str], *, md5: str, username: str) -> LocalFile:
    """The file a message (or Favorite) recorded by md5, verified against that md5. Blocking; raises ToolError."""

    from .. import media_helpers

    md5 = str(md5 or "").strip().lower()
    if not _MD5_RE.match(md5):
        raise ToolError("WeChat recorded no file checksum for this attachment, so its file cannot be located.")
    username = str(username or "").strip()
    if username and not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    account_dir, wxid_dir = _account_dirs(account)
    found = media_helpers._resolve_media_path_for_kind(account_dir, kind="file", md5=md5, username=username or None)
    if not found:
        raise ToolError(NOT_HERE)
    parts = tree_parts(wxid_dir, Path(found))
    if not parts or parts[:2] != ["msg", "file"] or len(parts) < 3:
        raise ToolError(OUTSIDE)
    data, st = read_in_tree(wxid_dir, parts)
    if hashlib.md5(data).hexdigest() != md5:
        raise ToolError(MISMATCH)
    return _local_file(parts[-1], data, st)


def plain_file_name(name: str) -> bool:
    return bool(name) and len(name) <= 255 and name not in {".", ".."} and not any(ch in name for ch in "/\\\0")


def read_record_file(account: Optional[str], *, username: str, index: int, name: str, size: Optional[int],
                     md5: str = "", month_hint: str = "") -> LocalFile:
    """The file of a forwarded chat-history item (see the module docstring). Blocking; raises ToolError."""

    username = str(username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    if not plain_file_name(name) or index < 0:
        raise ToolError("The forwarded item has no usable file name, so its file cannot be located.")
    md5 = str(md5 or "").strip().lower()
    md5 = md5 if _MD5_RE.match(md5) else ""
    if not size or size <= 0:
        raise ToolError(UNCONFIRMED)
    _account_dir, wxid_dir = _account_dirs(account)
    chat = ["msg", "attach", hashlib.md5(username.encode("utf-8")).hexdigest()]
    try:
        chat_fd = _open_dir(wxid_dir, chat)
    except ToolError:
        raise ToolError(NOT_HERE) from None
    try:
        months = sorted((n for n in os.listdir(chat_fd) if _MONTH_RE.match(n)), reverse=True)
        if month_hint in months:
            months.remove(month_hint)
            months.insert(0, month_hint)
        candidates: list[list[str]] = []
        scanned = 0
        for month in months:
            try:
                rec_fd = _open_dir_fd(chat_fd, [month, "Rec"])
            except ToolError:
                continue
            try:
                records = sorted(os.listdir(rec_fd))
            except OSError:
                continue
            finally:
                os.close(rec_fd)
            for record in records:
                scanned += 1
                if scanned > MAX_RECORD_DIRS_SCANNED:
                    raise ToolError(NOT_HERE)
                parts = chat + [month, "Rec", record, "F", str(index), name]
                try:
                    st = stat_in_tree(wxid_dir, parts)
                except ToolError:
                    continue
                if st.st_size == size:
                    candidates.append(parts)
                    if len(candidates) > MAX_RECORD_CANDIDATES:
                        raise ToolError(AMBIGUOUS)
    finally:
        os.close(chat_fd)
    if not candidates:
        raise ToolError(NOT_HERE)
    found: list[tuple[LocalFile, list[str]]] = []
    for parts in candidates:
        data, st = read_in_tree(wxid_dir, parts)
        local = _local_file(parts[-1], data, st)
        if md5 and local.key[-1] != md5:
            continue
        found.append((local, parts))
    if not found:
        raise ToolError(MISMATCH)
    if len({local.key[-1] for local, _parts in found}) > 1:
        raise ToolError(AMBIGUOUS)
    return found[0][0]


def _open_dir(root: Path, parts: list[str]) -> int:
    try:
        dfd = os.open(os.fspath(root), _DIR_FLAGS)
    except OSError as exc:
        raise ToolError(NOT_HERE) from exc
    try:
        return _open_dir_fd(dfd, parts)
    finally:
        os.close(dfd)


def _open_dir_fd(dfd: int, parts: list[str]) -> int:
    """A directory below `dfd`, one O_NOFOLLOW component at a time (the caller closes the result)."""

    current = os.dup(dfd)
    try:
        for part in parts:
            if part in ("", ".", "..") or "/" in part:
                raise ToolError(OUTSIDE)
            try:
                nfd = os.open(part, _DIR_FLAGS | _NOFOLLOW, dir_fd=current)
            except OSError as exc:
                raise ToolError(_open_error(exc)) from exc
            os.close(current)
            current = nfd
        result, current = current, -1
        return result
    finally:
        if current >= 0:
            os.close(current)


def month_of(timestamp: object) -> str:
    try:
        return datetime.datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
