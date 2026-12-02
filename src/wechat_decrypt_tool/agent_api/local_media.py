"""Pictures for agent tools from files on this computer only (fork).

Chat images, video covers and stickers (also inside forwarded chat histories
and Favorites) are found with the same local lookups the chat UI's media routes
use (hardlink table, this chat's attachment folder, forwarded-history `Rec/.../Img`
folders, the app's decrypted cache), but never through those routes, because
the routes also reach the network: a sticker missing locally is fetched from the
URL in the sticker database or message history, and an image can be downloaded
through the account's automatic-download setting. Here:

- nothing is fetched and no server id is used (a stored server id can name a
  message in any chat; looking it up is how a forwarded item could pull another
  chat's picture);
- every candidate path must lie under the account's WeChat folder (which for an
  imported snapshot is its `wechat_media/` copy) or under the app's own
  `resource/` cache, and is read with descriptor-anchored, no-follow opens
  (`local_files.open_in_tree`); a path a lookup returned from altered metadata
  that points elsewhere is skipped;
- the bytes are decoded by the app's usual decoder, from a private temporary
  copy, and only an image result is returned.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

from . import local_files
from .registry import ToolError

MAX_PICTURE_SOURCE_BYTES = 40 * 1024 * 1024
_MD5_RE = re.compile(r"^[0-9a-f]{32}\Z")
_FILE_ID_RE = re.compile(r"^[0-9a-fA-F]{16,512}\Z")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}\Z")
NOT_HERE = "The picture is not on this computer (never downloaded or cleaned up)."


@dataclass(frozen=True)
class RecordHint:
    """Where a forwarded chat-history item's media sits: its position and stored size, in this chat."""

    index: int
    size: int = 0
    src_create_time: int = 0


def _candidates(kind: str, *, account_dir: Path, wxid: Path, username: str, md5s: list[str],
                file_id: str, record: Optional[RecordHint]) -> Iterator[Callable[[], Optional[Path]]]:
    from .. import media_helpers as mh
    from ..routers import chat_media as cm

    hardlink = account_dir / "hardlink.db"
    db_storage = mh._resolve_account_db_storage_dir(account_dir)
    extra_roots = [wxid / "msg" / "attach", wxid / "msg" / "file", wxid / "msg" / "video", wxid / "cache"]
    chat_hash = hashlib.md5(username.encode("utf-8")).hexdigest() if username else ""
    record_kwargs = {}
    if record is not None:
        record_kwargs = dict(
            src_create_time=int(record.src_create_time or 0), file_size=int(record.size or 0),
            record_index=int(record.index), record_index_path="", record_attach=chat_hash,
        )
    for md5 in md5s:
        if kind == "image":
            yield lambda md5=md5: mh._resolve_media_path_from_hardlink(hardlink, wxid, md5=md5, kind="image", username=username or None, extra_roots=extra_roots)
            if username:
                yield lambda md5=md5: _path(cm._fast_probe_image_path_in_chat_attach(wxid_dir_str=str(wxid), username=username, md5=md5, record_attach=chat_hash if record else ""))
            if record is not None and username:
                yield lambda md5=md5: _path(cm._fast_probe_record_image_in_chat_attach(wxid_dir_str=str(wxid), username=username, md5=md5, **record_kwargs))
        elif kind == "video_thumb":
            yield lambda md5=md5: mh._resolve_media_path_from_hardlink(hardlink, wxid, md5=md5, kind="video_thumb", username=username or None, extra_roots=extra_roots)
            yield lambda md5=md5: cm._resolve_video_path_from_weflow_index(md5=md5, wxid_dir=wxid, db_storage_dir=db_storage, want_thumb=True)
            yield lambda md5=md5: cm._fast_probe_video_path_by_md5(md5=md5, wxid_dir=wxid, db_storage_dir=db_storage, want_thumb=True,
                                                                     username=username or None, **({k: v for k, v in record_kwargs.items()} or {}))
        elif kind == "emoji":
            yield lambda md5=md5: mh._resolve_media_path_for_kind(account_dir, kind="emoji", md5=md5, username=username or None)
        yield lambda md5=md5: mh._try_find_decrypted_resource(account_dir, md5)
    if record is not None and username:
        if kind == "image" and not md5s:
            yield lambda: _path(cm._fast_probe_record_image_in_chat_attach(wxid_dir_str=str(wxid), username=username, md5="", **record_kwargs))
        if kind == "video_thumb" and not md5s:
            yield lambda: _path(cm._fast_probe_record_video_in_chat_attach(wxid_dir_str=str(wxid), username=username, md5="", want_thumb=True, **record_kwargs))
    if file_id and kind in {"image", "video_thumb"}:
        yield lambda: _path(mh._fallback_search_media_by_file_id(str(wxid), file_id, kind=kind, username=username, allow_global_scan=False))
    table = {"image": "image_hardlink_info", "video_thumb": "video_hardlink_info"}.get(kind)
    if table and not cm._hardlink_has_table_prefix(str(hardlink), table):
        # The UI's routes scan WeChat's folder only when hardlink.db lacks the table; same here.
        for md5 in md5s:
            yield lambda md5=md5: _path(mh._fallback_search_media_by_md5(str(wxid), md5, kind=kind))


def _path(value: object) -> Optional[Path]:
    return Path(str(value)) if value else None


def _source_root(candidate: Path, *, account_dir: Path, wxid: Path) -> Optional[tuple[Path, list[str]]]:
    parts = local_files.tree_parts(wxid, candidate)
    if parts:
        return wxid, parts
    parts = local_files.tree_parts(account_dir, candidate)
    if parts and parts[0] == "resource":
        return account_dir, parts
    return None


def _decode(data: bytes, name: str, *, account_dir: Path, wxid: Path) -> tuple[bytes, str]:
    """Decode WeChat media bytes with the app's decoder, from a private temporary copy."""

    from .. import media_helpers as mh

    folder = tempfile.mkdtemp(prefix="wda-agent-media-")
    try:
        suffix = Path(name).suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", Path(name).suffix or "") else ""
        tmp = Path(folder) / f"media{suffix}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        return mh._read_and_maybe_decrypt_media(tmp, account_dir=account_dir, weixin_root=wxid)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def read_local_picture(account: Optional[str], *, kind: str, username: str, md5s: list[str],
                       file_id: str = "", record: Optional[RecordHint] = None) -> tuple[bytes, str]:
    """(bytes, mime) of a picture found on this computer; ToolError when none is. Blocking; never uses the network."""

    if kind not in {"image", "video_thumb", "emoji"}:
        raise ToolError("Not a picture.")
    username = str(username or "").strip()
    if username and not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this picture.")
    md5s = list(dict.fromkeys(str(m or "").strip().lower() for m in md5s if _MD5_RE.match(str(m or "").strip().lower())))
    file_id = str(file_id or "").strip()
    file_id = file_id if _FILE_ID_RE.match(file_id) else ""
    if not md5s and not file_id and record is None:
        raise ToolError("No stored media identifier for this picture.")
    account_dir, wxid = local_files._account_dirs(account)
    seen: set[str] = set()
    for lookup in _candidates(kind, account_dir=account_dir, wxid=wxid, username=username, md5s=md5s,
                              file_id=file_id, record=record):
        try:
            candidate = lookup()
        except Exception:
            continue
        if not candidate or os.fspath(candidate) in seen:
            continue
        seen.add(os.fspath(candidate))
        located = _source_root(Path(candidate), account_dir=account_dir, wxid=wxid)
        if located is None:
            continue  # a lookup pointed outside the account's folders: never read it
        root, parts = located
        try:
            data, _st = local_files.read_in_tree(root, parts, MAX_PICTURE_SOURCE_BYTES)
        except ToolError:
            continue
        try:
            payload, mime = _decode(data, parts[-1], account_dir=account_dir, wxid=wxid)
        except Exception:
            continue
        if str(mime or "").startswith("image/") and payload:
            return payload, str(mime)
    raise ToolError(NOT_HERE)
