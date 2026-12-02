"""The local file behind a chat or Favorites attachment, located by the server (fork).

Agent tools never take a path. They pass a message ref (or a favorite id) and
the server finds the file from what WeChat stored for that attachment:

- a file message (or a Favorites file): the md5 WeChat recorded, resolved the
  way the chat UI's "show in folder" does
  (`media_helpers._resolve_media_path_for_kind`, kind `file`); the file must lie
  inside `<wxid dir>/msg/file`;
- a file inside a forwarded chat history: WeChat keeps it at
  `<wxid dir>/msg/attach/<md5(chat)>/<YYYY-MM>/Rec/<record id>/F/<item index>/<file name>`;
  the name is the item's stored title (refused unless it is a plain file
  name), the index its position, and the size must equal the stored size;
  the file must lie inside `<wxid dir>/msg/attach/<md5(chat)>`.

In both cases the resolved real path (all symlinks resolved) must lie inside
that root (also resolved), so a stored name with `..` or a symlink pointing
elsewhere is refused; the file is opened without following a final symlink,
must be a regular file and the same file (device and inode) that was checked;
files over `file_text.MAX_FILE_BYTES` are not read.

Read-only: nothing here writes to WeChat's folders.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .file_text import MAX_FILE_BYTES
from .registry import ToolError

_MD5_RE = re.compile(r"^[0-9a-f]{32}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
MAX_RECORD_DIRS_SCANNED = 20_000


@dataclass(frozen=True)
class LocalFile:
    name: str      # base name of the file on disk
    size: int
    data: bytes
    key: tuple     # (device, inode, size, mtime_ns): identity for the text cache


def file_root(wxid_dir: Path) -> Path:
    return wxid_dir / "msg" / "file"


def _inside(path: Path, root: Path) -> bool:
    return path != root and path.is_relative_to(root)


NOT_HERE = "The file is not on this computer (WeChat never downloaded it, or it was cleaned up)."


def _account_dirs(account: Optional[str]) -> tuple[Path, Path]:
    from fastapi import HTTPException

    from .. import media_helpers

    try:
        account_dir = media_helpers._resolve_account_dir(account)
    except HTTPException as exc:
        raise ToolError(f"Account not available: {exc.detail}") from exc
    wxid_dir = media_helpers._resolve_account_wxid_dir(account_dir)
    if not wxid_dir:
        raise ToolError("WeChat's file folder for this account is not on this computer.")
    return Path(account_dir), Path(wxid_dir)


def _resolved_root(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise ToolError("WeChat's file folder for this account is not on this computer.") from exc


def read_attachment_file(account: Optional[str], *, md5: str, username: str) -> LocalFile:
    """Resolve (by md5), check and read one attachment file. Blocking; raises ToolError."""

    from .. import media_helpers

    md5 = str(md5 or "").strip().lower()
    if not _MD5_RE.match(md5):
        raise ToolError("WeChat recorded no file checksum for this attachment, so its file cannot be located.")
    username = str(username or "").strip()
    if username and not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    account_dir, wxid_dir = _account_dirs(account)
    root = _resolved_root(file_root(wxid_dir))
    found = media_helpers._resolve_media_path_for_kind(account_dir, kind="file", md5=md5, username=username or None)
    if not found:
        raise ToolError(NOT_HERE)
    return _read_checked(Path(found), root)


def plain_file_name(name: str) -> bool:
    return bool(name) and len(name) <= 255 and name not in {".", ".."} and not any(ch in name for ch in "/\\\0")


def read_record_file(account: Optional[str], *, username: str, index: int, name: str,
                     size: Optional[int], month_hint: str = "") -> LocalFile:
    """Find, check and read a file inside a forwarded chat history (see the module docstring). Blocking."""

    username = str(username or "").strip()
    if not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this attachment.")
    if not plain_file_name(name) or index < 0:
        raise ToolError("The forwarded item has no usable file name, so its file cannot be located.")
    _account_dir, wxid_dir = _account_dirs(account)
    chat_dir = wxid_dir / "msg" / "attach" / hashlib.md5(username.encode("utf-8")).hexdigest()
    if not chat_dir.is_dir():
        raise ToolError(NOT_HERE)
    root = _resolved_root(chat_dir)
    try:
        months = sorted((d.name for d in chat_dir.iterdir() if _MONTH_RE.match(d.name)), reverse=True)
    except OSError as exc:
        raise ToolError(NOT_HERE) from exc
    if month_hint in months:
        months.remove(month_hint)
        months.insert(0, month_hint)
    scanned = 0
    for month in months:
        rec = chat_dir / month / "Rec"
        try:
            record_dirs = sorted(d.name for d in rec.iterdir()) if rec.is_dir() else []
        except OSError:
            continue
        for record in record_dirs:
            scanned += 1
            if scanned > MAX_RECORD_DIRS_SCANNED:
                raise ToolError(NOT_HERE)
            candidate = rec / record / "F" / str(index) / name
            try:
                st = os.stat(candidate, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and (size is None or size <= 0 or st.st_size == size):
                return _read_checked(candidate, root)
    raise ToolError(NOT_HERE)


def month_of(timestamp: object) -> str:
    try:
        return datetime.datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _read_checked(found: Path, root: Path) -> LocalFile:
    try:
        real = Path(found).resolve(strict=True)
    except OSError as exc:
        raise ToolError(NOT_HERE) from exc
    if not _inside(real, root):
        raise ToolError("Refusing a file that resolves outside WeChat's file folder.")
    try:
        before = os.stat(real, follow_symlinks=False)
    except OSError as exc:
        raise ToolError("The file is not readable.") from exc
    if not stat.S_ISREG(before.st_mode):
        raise ToolError("The attachment is not a regular file.")
    if before.st_size > MAX_FILE_BYTES:
        raise ToolError(
            f"The file is {before.st_size / (1024 * 1024):.1f} MB; files over {MAX_FILE_BYTES // (1024 * 1024)} MB are not read."
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(real, flags)
    except OSError as exc:
        raise ToolError("The file is not readable.") from exc
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(opened.st_mode):
            raise ToolError("The file changed while it was being opened; try again.")
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ToolError(f"The file is over {MAX_FILE_BYTES // (1024 * 1024)} MB; it is not read.")
    return LocalFile(
        name=real.name,
        size=len(data),
        data=data,
        key=(opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns),
    )
