"""Pictures for agent tools from files on this computer only (fork).

Never the network, never a stored server id or URL: the media routes the UI
uses can fall back to downloads (sticker URLs, the account's automatic photo
download), so tools read files here instead.

**Forwarded chat histories** (`record` given) are bound by content. WeChat's
`Rec/<record folder>` name cannot be derived from the message or the record
XML (checked on real data: no field, hash or number matches), so a picture is
returned only when the md5 of its decoded bytes equals the digest WeChat stored
for that item (the item's own elements in the stored message, `tools/messages.stored_forwarded_items`)
and that kind of file: `fullmd5` for an original picture, `thumbfullmd5` for a
picture's thumbnail or a video's cover, the sticker's `md5` (else `fullmd5`).
Each file is checked against one digest, never "either" (`_digest_for`).

Candidates, in order:
1. pictures and video covers: this chat's `Rec/*/Img/` entries named for the
   item (`_IMAGE_ORIGINAL`, `_IMAGE_THUMB`, `_VIDEO_COVER`), the message's month
   first;
2. only when `RecordHint.in_chat_only` is false (account-wide callers): the
   digest looked up across the account. Pictures and covers: the hardlink table,
   then the app's decoded cache. Stickers (no Rec folder): the sticker lookup
   without its recursive search, the name search `_scan`, the app's cache.
A digest only shows the bytes are the same, not that this chat received them,
so a question limited to some chats gets step 1 only. An item without a usable
digest is refused ("cannot confirm"); position and size alone never select a
picture. The deadline is cooperative: it is checked between candidates and
folders, so a decode already running finishes first.

**Ordinary messages** (image, video cover, sticker) use the message's own
identifiers with the UI's local lookups. Their stored md5 names the file but is
not the md5 of the local (re-encoded) copy, so no content check is possible.
Those identifiers come from the sender, so a question limited to some chats
(`in_chat_only`) only uses a file in this chat's own folders (`_in_chat_folder`).

Every content read (probing included) goes through `local_files.read_in_tree`:
descriptor-anchored, `O_NOFOLLOW` at every level, `fstat` before reading,
`MAX_PICTURE_SOURCE_BYTES` at most, and only under the account's WeChat folder
(an imported snapshot's `wechat_media/`) or the app's `resource/` cache. Upstream
helpers that read candidate files themselves (the forwarded-history record
probes) are not used, and the UI's recursive name search is replaced by
`local_files.find_by_name`, which checks the deadline at every folder. Bytes are
decoded by the app's usual decoder from a private temporary copy; only an image
result is returned.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

from . import local_files
from .registry import ToolError

MAX_PICTURE_SOURCE_BYTES = 40 * 1024 * 1024
MAX_DECODE_ATTEMPTS = 64
LOOKUP_SECONDS = 30.0
_MD5_RE = re.compile(r"^[0-9a-f]{32}\Z")
_FILE_ID_RE = re.compile(r"^[0-9a-fA-F]{16,512}\Z")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_@.\-]{1,128}\Z")
_MONTH_RE = re.compile(r"^[0-9]{4}-[0-9]{2}\Z")
NOT_HERE = "The picture is not on this computer (never downloaded or cleaned up)."
UNCONFIRMED = (
    "Cannot confirm which picture belongs to this forwarded item: WeChat stored no checksum for it, so none is "
    "returned."
)
NOT_IN_CHAT_FOLDER = (
    "A question limited to some chats only shows a picture stored in this chat's own folder in WeChat's data. "
    "This chat's folder has no copy of it; copies elsewhere in the account, found by the identifier the message "
    "carries, are not used, so it is not shown."
)
IN_CHAT_ONLY = (
    "No picture in this chat's own forwarded-history folder matches the checksum WeChat stored for this item. "
    "A question limited to some chats does not look elsewhere in the account (a matching checksum there does "
    "not show this chat received that picture), so none is returned."
)
NOT_CONFIRMED = (
    "No picture on this computer matches the checksum WeChat stored for this forwarded item (it was never "
    "downloaded, or what is there is another picture), so none is returned."
)


@dataclass(frozen=True)
class RecordHint:
    """A picture inside a forwarded chat history: its position and the digests WeChat stored for it."""

    index: int
    full_md5: str = ""   # the original picture (`fullmd5`)
    thumb_md5: str = ""  # the thumbnail, or a video's cover (`thumbfullmd5`)
    month: str = ""      # month of the forwarded-history message; its Rec folder is searched first
    in_chat_only: bool = False  # no account-wide lookups by digest (a question limited to some chats)


def _md5_or_empty(value: str) -> str:
    value = str(value or "").strip().lower()
    return value if _MD5_RE.match(value) else ""


def _account(account: Optional[str]) -> tuple[Path, Optional[Path]]:
    """The app's account folder, and WeChat's folder for it when it is on this computer."""

    from fastapi import HTTPException

    from .. import media_helpers as mh

    try:
        account_dir = Path(mh._resolve_account_dir(account))
    except HTTPException as exc:
        raise ToolError("That account is not available.") from exc
    wxid = mh._resolve_account_wxid_dir(account_dir)
    return account_dir, (Path(wxid) if wxid else None)


def _located(candidate: Path, *, account_dir: Path, wxid: Optional[Path]) -> Optional[tuple[Path, list[str]]]:
    if wxid is not None:
        parts = local_files.tree_parts(wxid, candidate)
        if parts:
            return wxid, parts
    parts = local_files.tree_parts(account_dir, candidate)
    if parts and parts[0] == "resource":
        return account_dir, parts
    return None


def _decode(data: bytes, name: str, *, account_dir: Path, wxid: Optional[Path]) -> tuple[bytes, str]:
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


def _load(root: Path, parts: list[str], *, account_dir: Path, wxid: Optional[Path]) -> Optional[tuple[bytes, str]]:
    """Bounded, contained read of one candidate, decoded; None if it is not a readable picture."""

    try:
        data, _st = local_files.read_in_tree(root, parts, MAX_PICTURE_SOURCE_BYTES)
        payload, mime = _decode(data, parts[-1], account_dir=account_dir, wxid=wxid)
    except Exception:
        return None
    return (payload, str(mime)) if payload and str(mime or "").startswith("image/") else None


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise ToolError("Looking for the picture took too long; stopped.")


# --------------------------------------------------------------------------- ordinary messages


# The UI's name search (`media_helpers._fallback_search_media_by_md5`), done by `local_files.find_by_name`
# so it stops at the deadline: same folders and name patterns.
_SCAN_DIRS = [["msg", "attach"], ["msg", "file"], ["msg", "video"], ["cache"]]
_SCAN_MEDIA = ("{m}_h.dat", "{m}_t.dat", "{m}.dat", "{m}*.dat", "{m}*.jpg", "{m}*.jpeg", "{m}*.m4v", "{m}*.mov",
               "{m}*.png", "{m}*.gif", "{m}*.webp", "{m}*.mp4")
_SCAN_EMOJI = ("{m}_h.dat", "{m}_t.dat", "{m}.dat", "{m}*.dat", "{m}*.gif", "{m}*.webp", "{m}*.png", "{m}*.jpg", "*{m}*")
_EMOJI_BUCKETS = ("Emoticon", "emoticon", "Emoji", "emoji")


def _scan(wxid: Path, kind: str, md5: str, deadline: float) -> Optional[Path]:
    if kind == "emoji":
        prefix = md5[:2]
        cache = [["cache", c, b, prefix] for c in local_files.child_dirs(wxid, ["cache"]) for b in _EMOJI_BUCKETS]
        dirs = cache + [["cache", b, prefix] for b in _EMOJI_BUCKETS] + [
            ["msg", "emoji"], ["msg", "emoticon"], ["emoji"], ["emoticon"], ["msg", "attach"], ["msg", "file"], ["msg", "video"]]
        return local_files.find_by_name(wxid, dirs, [p.format(m=md5) for p in _SCAN_EMOJI], deadline)
    return local_files.find_by_name(wxid, _SCAN_DIRS, [p.format(m=md5) for p in _SCAN_MEDIA], deadline)


def _ordinary_candidates(kind: str, *, account_dir: Path, wxid: Optional[Path], username: str, md5s: list[str],
                         file_id: str, deadline: float) -> Iterator[Callable[[], Optional[Path]]]:
    from .. import media_helpers as mh
    from ..routers import chat_media as cm

    for md5 in md5s:
        if wxid is not None:
            hardlink = account_dir / "hardlink.db"
            extra = [wxid / "msg" / "attach", wxid / "msg" / "file", wxid / "msg" / "video", wxid / "cache"]
            if kind == "image":
                yield lambda md5=md5: mh._resolve_media_path_from_hardlink(hardlink, wxid, md5=md5, kind="image", username=username or None, extra_roots=extra)
                if username:
                    yield lambda md5=md5: _path(cm._fast_probe_image_path_in_chat_attach(wxid_dir_str=str(wxid), username=username, md5=md5))
            elif kind == "video_thumb":
                db_storage = mh._resolve_account_db_storage_dir(account_dir)
                yield lambda md5=md5: mh._resolve_media_path_from_hardlink(hardlink, wxid, md5=md5, kind="video_thumb", username=username or None, extra_roots=extra)
                yield lambda md5=md5: cm._resolve_video_path_from_weflow_index(md5=md5, wxid_dir=wxid, db_storage_dir=db_storage, want_thumb=True)
                # username=None: with a chat the helper also probes forwarded-history videos by reading
                # and hashing candidate files itself; ordinary covers live under msg/video.
                yield lambda md5=md5: cm._fast_probe_video_path_by_md5(md5=md5, wxid_dir=wxid, db_storage_dir=db_storage, want_thumb=True, username=None)
            elif kind == "emoji":
                yield lambda md5=md5: mh._resolve_media_path_for_kind(account_dir, kind="emoji", md5=md5, username=username or None,
                                                                      allow_fallback_scan=False)
                yield lambda md5=md5: _scan(wxid, "emoji", md5, deadline)
        yield lambda md5=md5: mh._try_find_decrypted_resource(account_dir, md5)
    if wxid is not None:
        if file_id and kind in {"image", "video_thumb"}:
            yield lambda: _path(mh._fallback_search_media_by_file_id(str(wxid), file_id, kind=kind, username=username, allow_global_scan=False))
        table = {"image": "image_hardlink_info", "video_thumb": "video_hardlink_info"}.get(kind)
        if table and not cm._hardlink_has_table_prefix(str(account_dir / "hardlink.db"), table):
            for md5 in md5s:  # the UI's routes scan WeChat's folder only when hardlink.db lacks the table
                yield lambda md5=md5: _scan(wxid, kind, md5, deadline)


def _path(value: object) -> Optional[Path]:
    return Path(str(value)) if value else None


# --------------------------------------------------------------------------- forwarded histories


_IMAGE_ORIGINAL = ("{i}", "{i}.dat", "{i}.jpg", "{i}.jpeg", "{i}.png", "{i}.webp", "{i}_h", "{i}_h.dat", "{i}_b", "{i}_b.dat")
_IMAGE_THUMB = ("{i}_t", "{i}_t.dat")
_VIDEO_COVER = ("{i}_t", "{i}_t.dat", "{i}_thumb.jpg", "{i}_thumb.jpeg", "{i}_thumb.png", "{i}.jpg", "{i}.jpeg", "{i}.png", "{i}.webp", "{i}")


_MEDIA_EXTENSIONS = {".dat", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic"}


def _stem(name: str) -> str:
    """The file name without its media extensions (`a.b_t.jpg.dat` -> `a.b_t`), lower-cased."""

    stem = name.lower()
    while True:
        root, ext = os.path.splitext(stem)
        if ext not in _MEDIA_EXTENSIONS or not root:
            return stem
        stem = root


def _digest_for(kind: str, root_is_wechat: bool, name: str, looked_up_as: str) -> str:
    """Which stored digest ("full" or "thumb") a found file must match: exactly one.

    Video covers: thumb. Stickers: their own (full). Pictures in WeChat's folder: thumb when the
    file's real stem ends with `_t`, else full. A file in the app's cache: the digest it is filed under.
    """

    if kind == "video_thumb":
        return "thumb"
    if kind == "image" and root_is_wechat:
        return "thumb" if _stem(name).endswith("_t") else "full"
    return looked_up_as


def _rec_candidates(wxid: Path, username: str, record: RecordHint, names: list[tuple[str, str]],
                    deadline: float) -> Iterator[tuple[list[str], str]]:
    """(parts, which digest) of `Rec/*/Img/<name>` regular entries in this chat, message month first.

    Directory listings only (descriptor-relative, no symlink followed); no file content is read here.
    """

    chat = ["msg", "attach", hashlib.md5(username.encode("utf-8")).hexdigest()]
    try:
        chat_fd = local_files._open_dir(wxid, chat)
    except ToolError:
        return
    try:
        months = sorted((n for n in os.listdir(chat_fd) if _MONTH_RE.match(n)), reverse=True)
        if record.month in months:
            months.remove(record.month)
            months.insert(0, record.month)
        scanned = 0
        for month in months:
            try:
                rec_fd = local_files._open_dir_fd(chat_fd, [month, "Rec"])
            except ToolError:
                continue
            try:
                records = sorted(os.listdir(rec_fd))
                for rid in records:
                    scanned += 1
                    if scanned > local_files.MAX_RECORD_DIRS_SCANNED:
                        return
                    _check_deadline(deadline)
                    try:
                        img_fd = local_files._open_dir_fd(rec_fd, [rid, "Img"])
                    except ToolError:
                        continue
                    try:
                        present = set(os.listdir(img_fd))
                    finally:
                        os.close(img_fd)
                    for name, which in names:
                        if name in present:
                            yield chat + [month, "Rec", rid, "Img", name], which
            finally:
                os.close(rec_fd)
    finally:
        os.close(chat_fd)


def _read_record_picture(kind: str, *, account_dir: Path, wxid: Optional[Path], username: str, md5s: list[str],
                         record: RecordHint, deadline: float) -> tuple[bytes, str]:
    from .. import media_helpers as mh

    full, thumb = _md5_or_empty(record.full_md5), _md5_or_empty(record.thumb_md5)
    if kind == "emoji":
        full, thumb = (md5s[0] if md5s else ""), ""
    elif kind == "video_thumb":
        full = ""  # a video's fullmd5 is the video file; its cover is checked against thumbfullmd5
    if not (full or thumb):
        raise ToolError(UNCONFIRMED)
    expected = {"full": full, "thumb": thumb}
    attempts = 0

    def verified(root: Path, parts: list[str], which: str) -> Optional[tuple[bytes, str]]:
        nonlocal attempts
        digest = expected.get(which) or ""
        if not digest or attempts >= MAX_DECODE_ATTEMPTS:
            return None
        attempts += 1
        loaded = _load(root, parts, account_dir=account_dir, wxid=wxid)
        if loaded and hashlib.md5(loaded[0]).hexdigest() == digest:
            return loaded
        return None

    i = str(int(record.index))
    # 1. This chat's own forwarded-history folders (names say which digest applies).
    if wxid is not None and kind in {"image", "video_thumb"}:
        if kind == "image":
            names = [(n.format(i=i), "full") for n in _IMAGE_ORIGINAL] + [(n.format(i=i), "thumb") for n in _IMAGE_THUMB]
        else:
            names = [(n.format(i=i), "thumb") for n in _VIDEO_COVER]
        for parts, which in _rec_candidates(wxid, username, record, names, deadline):
            hit = verified(wxid, parts, which)
            if hit:
                return hit
    if record.in_chat_only:
        raise ToolError(IN_CHAT_ONLY)
    # 2. The digests themselves, anywhere in the account; the bytes must still hash to them.
    for digest, which in ((full, "full"), (thumb, "thumb")):
        if not digest:
            continue
        lookups: list[Callable[[], Optional[Path]]] = [lambda d=digest: mh._try_find_decrypted_resource(account_dir, d)]
        if wxid is not None:
            hardlink = account_dir / "hardlink.db"
            if kind == "emoji":
                lookups[:0] = [lambda d=digest: mh._resolve_media_path_for_kind(account_dir, kind="emoji", md5=d, username=username or None,
                                                                                allow_fallback_scan=False),
                               lambda d=digest: _scan(wxid, "emoji", d, deadline)]
            else:
                lookups.insert(0, lambda d=digest: mh._resolve_media_path_from_hardlink(
                    hardlink, wxid, md5=d, kind="image" if kind == "image" else "video_thumb", username=username or None,
                    extra_roots=[wxid / "msg" / "attach", wxid / "msg" / "video", wxid / "cache"]))
        for lookup in lookups:
            _check_deadline(deadline)
            try:
                candidate = lookup()
            except ToolError:
                raise  # the deadline, from a name scan
            except Exception:
                continue
            located = _located(Path(candidate), account_dir=account_dir, wxid=wxid) if candidate else None
            if located is None:
                continue
            root, parts = located
            hit = verified(root, parts, _digest_for(kind, root == wxid, parts[-1], which))
            if hit:
                return hit
    raise ToolError(NOT_CONFIRMED)


# --------------------------------------------------------------------------- entry point


def _in_chat_folder(root: Path, parts: list[str], *, wxid: Optional[Path], username: str) -> bool:
    """Whether a found file lies in this chat's own folders in WeChat's data (independent of the message):
    `msg/attach/<md5(chat)>/...` or `cache/<month>/Message/<md5(chat)>/...`."""

    if wxid is None or root != wxid or not username:
        return False
    chat = hashlib.md5(username.encode("utf-8")).hexdigest()
    return parts[:3] == ["msg", "attach", chat] or (
        len(parts) > 4 and parts[0] == "cache" and bool(_MONTH_RE.match(parts[1])) and parts[2] == "Message" and parts[3] == chat)


def read_local_picture(account: Optional[str], *, kind: str, username: str, md5s: list[str],
                       file_id: str = "", record: Optional[RecordHint] = None,
                       deadline: Optional[float] = None, in_chat_only: bool = False) -> tuple[bytes, str]:
    """(bytes, mime) of a picture found on this computer; ToolError when none is. Blocking; never uses the network.

    `in_chat_only` (a question limited to some chats), ordinary messages: only a file in this chat's own
    folders (`_in_chat_folder`) is used; a hit found only elsewhere (the app's cache, `msg/video`, the sticker
    cache) gives NOT_IN_CHAT_FOLDER. Forwarded items carry the same choice in `RecordHint.in_chat_only`.
    """

    if kind not in {"image", "video_thumb", "emoji"}:
        raise ToolError("Not a picture.")
    deadline = deadline if deadline is not None else time.monotonic() + LOOKUP_SECONDS
    username = str(username or "").strip()
    if username and not _USERNAME_RE.match(username):
        raise ToolError("Invalid chat for this picture.")
    md5s = list(dict.fromkeys(m for m in (_md5_or_empty(x) for x in md5s) if m))
    file_id = str(file_id or "").strip()
    file_id = file_id if _FILE_ID_RE.match(file_id) else ""
    account_dir, wxid = _account(account)
    if record is not None:
        if not username:
            raise ToolError("Invalid chat for this picture.")
        return _read_record_picture(kind, account_dir=account_dir, wxid=wxid, username=username, md5s=md5s,
                                    record=record, deadline=deadline)
    if not md5s and not file_id:
        raise ToolError("No stored media identifier for this picture.")
    seen: set[str] = set()
    elsewhere = False
    for lookup in _ordinary_candidates(kind, account_dir=account_dir, wxid=wxid, username=username, md5s=md5s, file_id=file_id,
                                       deadline=deadline):
        _check_deadline(deadline)
        try:
            candidate = lookup()
        except ToolError:
            raise  # the deadline, from a name scan
        except Exception:
            continue
        if not candidate or os.fspath(candidate) in seen:
            continue
        seen.add(os.fspath(candidate))
        located = _located(Path(candidate), account_dir=account_dir, wxid=wxid)
        if located is None:
            continue  # a lookup pointed outside the account's folders: never read it
        if in_chat_only and not _in_chat_folder(located[0], located[1], wxid=wxid, username=username):
            elsewhere = True
            continue
        loaded = _load(located[0], located[1], account_dir=account_dir, wxid=wxid)
        if loaded:
            return loaded
    raise ToolError(NOT_IN_CHAT_FOLDER if elsewhere else NOT_HERE)
