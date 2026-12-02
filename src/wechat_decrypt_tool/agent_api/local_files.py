"""Local files behind chat and Favorites attachments, read only inside trusted trees (fork).

Agent tools never take a path. They pass a message ref (or a favorite id) and
the server finds the file from what WeChat stored for that attachment:

- a file message (or a Favorites file): the md5 WeChat recorded, resolved the
  way the chat UI's "show in folder" does
  (`media_helpers._resolve_media_path_for_kind`, kind `file`); the file must lie
  under `<wxid dir>/msg/file`, and **the md5 of the bytes read must equal the
  recorded md5** (the resolver can return another chat's file of the same name);
- a file inside a forwarded chat history: WeChat keeps it at
  `<wxid dir>/msg/attach/<md5(chat)>/<YYYY-MM>/Rec/<record>/F/<item index>/<file name>`.
  The `<record>` folder name cannot be derived from the message, so the file is
  bound by content: the item must carry a stored checksum (`fullmd5`), and only
  bytes whose md5 equals it are returned (else the md5 lookup above, verified
  the same way). Without a checksum the file is refused; position, name and
  size alone never select one.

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
import fnmatch
import hashlib
import os
import re
import stat
import time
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
MAX_NAME_SCAN_DIRS = 50_000

NOT_HERE = "The file is not on this computer (WeChat never downloaded it, or it was cleaned up)."
MISMATCH = (
    "The file found on this computer is not the one this message sent (its checksum differs; WeChat may have "
    "stored another file under the same name). Refusing to read it."
)
UNCONFIRMED = (
    "Cannot confirm this file belongs to this forwarded message: WeChat stored no checksum for it, so it is not read."
)
OUTSIDE = "Refusing a file outside WeChat's folder for this account (or reached through a symbolic link)."
FILE_NOT_LINKED_TO_CHAT = (
    "A question limited to some chats only reads a file that WeChat's own file index (hardlink.db) lists for this "
    "chat. This file has no such entry, so it cannot be confirmed as this chat's within the question's scope and "
    "is not available."
)
IN_CHAT_ONLY = (
    "This forwarded file was not found in this chat's own forwarded-history folder. A question limited to some "
    "chats does not look for it elsewhere in the account (a matching checksum there does not show this chat "
    "received that file), so it is not read."
)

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


def _check_deadline(deadline: Optional[float]) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise ToolError("Looking for the file took too long; stopped.")


def read_attachment_file(account: Optional[str], *, md5: str, username: str, deadline: Optional[float] = None,
                         in_chat_only: bool = False) -> LocalFile:
    """The file a message (or Favorite) recorded by md5, verified against that md5. Blocking; raises ToolError.

    `in_chat_only` (a question limited to some chats): the md5 comes from the sender, so a file found by it
    anywhere in the account is not enough; only a file WeChat's hardlink index lists for this chat is read
    (`_chat_linked_file`), else FILE_NOT_LINKED_TO_CHAT.
    """

    from .. import media_helpers

    md5 = str(md5 or "").strip().lower()
    if not _MD5_RE.match(md5):
        raise ToolError("WeChat recorded no file checksum for this attachment, so its file cannot be located.")
    username = str(username or "").strip()
    if username and not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    account_dir, wxid_dir = _account_dirs(account)
    if in_chat_only:
        linked = _chat_linked_file(account_dir, wxid_dir, md5=md5, username=username, deadline=deadline)
        if linked is None:
            raise ToolError(FILE_NOT_LINKED_TO_CHAT)
        return linked
    # The resolver's own fallback is a recursive glob that cannot be stopped at the deadline: off, and the
    # same search (`*<md5>*` under msg/file) is done by `find_by_name` instead.
    found = media_helpers._resolve_media_path_for_kind(account_dir, kind="file", md5=md5, username=username or None,
                                                       allow_fallback_scan=False)
    _check_deadline(deadline)
    if not found:
        found = find_by_name(wxid_dir, [["msg", "file"]], [f"*{md5}*"], deadline)
    if not found:
        raise ToolError(NOT_HERE)
    parts = tree_parts(wxid_dir, Path(found))
    if not parts or parts[:2] != ["msg", "file"] or len(parts) < 3:
        raise ToolError(OUTSIDE)
    data, st = read_in_tree(wxid_dir, parts)
    if hashlib.md5(data).hexdigest() != md5:
        raise ToolError(MISMATCH)
    return _local_file(parts[-1], data, st)


MAX_LINKED_ROWS = 32


def _chat_linked_file(account_dir: Path, wxid_dir: Path, *, md5: str, username: str,
                      deadline: Optional[float]) -> Optional[LocalFile]:
    """A file of this md5 that WeChat's hardlink index files under this chat, read and verified; else None.

    The index row's first directory id must name md5(chat) and its second a month; the file is then
    `msg/file/<month>/<file name>` (read through `read_in_tree`) and its bytes must hash to `md5`.
    """

    import sqlite3

    from .. import media_helpers

    if not username:
        return None
    chat = hashlib.md5(username.encode("utf-8")).hexdigest()
    path = account_dir / "hardlink.db"
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        table = media_helpers._resolve_hardlink_table_name(conn, "file_hardlink_info")
        if not table:
            return None
        dirs = media_helpers._build_hardlink_dir2id_map(conn)
        rows = conn.execute(
            f"SELECT dir1, dir2, file_name FROM {media_helpers._quote_ident(table)} WHERE md5 = ? LIMIT ?", (md5, MAX_LINKED_ROWS)
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    for dir1, dir2, file_name in rows:
        _check_deadline(deadline)
        month, name = str(dirs.get(int(dir2 or 0)) or ""), str(file_name or "")
        if str(dirs.get(int(dir1 or 0)) or "") != chat or not _MONTH_RE.match(month) or not plain_file_name(name):
            continue
        try:
            data, st = read_in_tree(wxid_dir, ["msg", "file", month, name])
        except ToolError:
            continue
        if hashlib.md5(data).hexdigest() == md5:
            return _local_file(name, data, st)
    return None


def plain_file_name(name: str) -> bool:
    return bool(name) and len(name) <= 255 and name not in {".", ".."} and not any(ch in name for ch in "/\\\0")


def read_record_file(account: Optional[str], *, username: str, index: int, name: str, size: Optional[int],
                     md5: str = "", month_hint: str = "", deadline: Optional[float] = None) -> LocalFile:
    """The file of a forwarded chat-history item, bound by its stored checksum (module docstring). Blocking."""

    username = str(username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    if not plain_file_name(name) or index < 0:
        raise ToolError("The forwarded item has no usable file name, so its file cannot be located.")
    md5 = str(md5 or "").strip().lower()
    if not _MD5_RE.match(md5):
        raise ToolError(UNCONFIRMED)  # position and name alone never pick a file
    _account_dir, wxid_dir = _account_dirs(account)
    chat = ["msg", "attach", hashlib.md5(username.encode("utf-8")).hexdigest()]
    try:
        chat_fd = _open_dir(wxid_dir, chat)
    except ToolError:
        raise ToolError(NOT_HERE) from None
    candidates: list[list[str]] = []
    try:
        months = sorted((n for n in os.listdir(chat_fd) if _MONTH_RE.match(n)), reverse=True)
        if month_hint in months:
            months.remove(month_hint)
            months.insert(0, month_hint)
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
                    break
                _check_deadline(deadline)
                parts = chat + [month, "Rec", record, "F", str(index), name]
                try:
                    st = stat_in_tree(wxid_dir, parts)
                except ToolError:
                    continue
                if (not size or st.st_size == size) and st.st_size <= MAX_FILE_BYTES:
                    candidates.append(parts)
    finally:
        os.close(chat_fd)
    for parts in candidates[:MAX_RECORD_CANDIDATES]:
        _check_deadline(deadline)
        data, st = read_in_tree(wxid_dir, parts)
        local = _local_file(parts[-1], data, st)
        if local.key[-1] == md5:  # the bytes are this item's file, whichever record folder holds them
            return local
    raise ToolError(MISMATCH if candidates else NOT_HERE)


def find_by_name(root: Path, subdirs: list[list[str]], patterns: list[str], deadline: Optional[float]) -> Optional[Path]:
    """First regular file below `root/<subdir>` whose lower-cased name matches a pattern (in pattern order per folder).

    Stands in for `media_helpers._fallback_search_media_by_md5` (a recursive glob) on agent paths: names
    only, folders opened descriptor-relative without following symlinks, and the deadline checked at
    every folder. Nothing is read here; a hit is read later through `read_in_tree`.
    """

    scanned = 0
    for sub in subdirs:
        stack = [list(sub)]
        while stack:
            parts = stack.pop()
            _check_deadline(deadline)
            scanned += 1
            if scanned > MAX_NAME_SCAN_DIRS:
                return None
            try:
                fd = _open_dir(root, parts)
            except ToolError:
                continue
            try:
                with os.scandir(fd) as listing:
                    entries = [(e.name, e.is_file(follow_symlinks=False), e.is_dir(follow_symlinks=False)) for e in listing]
            except OSError:
                entries = []
            finally:
                os.close(fd)
            names = sorted(name for name, is_file, _d in entries if is_file)
            for pattern in patterns:
                for name in names:
                    if fnmatch.fnmatchcase(name.lower(), pattern):
                        return root.joinpath(*parts, name)
            stack.extend(parts + [name] for name, _f, is_dir in sorted(entries, reverse=True) if is_dir)
    return None


def child_dirs(root: Path, parts: list[str]) -> list[str]:
    """Names of the real (non-symlink) folders directly in `root/parts`; [] when it cannot be opened."""

    try:
        fd = _open_dir(root, parts)
    except ToolError:
        return []
    try:
        with os.scandir(fd) as listing:
            return sorted(e.name for e in listing if e.is_dir(follow_symlinks=False))
    except OSError:
        return []
    finally:
        os.close(fd)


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
