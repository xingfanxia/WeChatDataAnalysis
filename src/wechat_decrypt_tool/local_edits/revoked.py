"""Show what was revoked: attach the retained original to a revoke notice.

The sync engine keeps the version of a row WeChat rewrote in place in
`fork_message_history` of `<db stem>_fork_archive.db` (see
`standalone_sync/archive.py`). A revoke turns a message into a system notice
(`local_type` 10000) with the same `local_id`; the newest retained version of
that row that was not a notice is the original. It is attached to the item as
`revokedOriginal`; the item's own `content` stays the notice.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote

from ..standalone_sync.archive import ARCHIVE_SUFFIX, HISTORY_TABLE
from .rows import MessageRow, base_stem, item_key, render_rows

SYSTEM_TYPE = 10000
_MEDIA_TYPES = {"image", "voice", "video", "file", "emoji"}


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _decode(value: Any) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    return "" if value is None else str(value)


def history_rows(account_dir: Path, base: str, table: str, local_ids: Iterable[int]) -> dict[int, MessageRow]:
    """Newest retained non-notice version per local_id (only rows that are notices now matter to callers)."""

    path = Path(account_dir) / f"{base}{ARCHIVE_SUFFIX}.db"
    ids = sorted({int(i) for i in local_ids if int(i) > 0})
    if not ids or not path.is_file():
        return {}
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.text_factory = bytes
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (HISTORY_TABLE,)).fetchone():
            return {}
        names = [_decode(c[1]) for c in conn.execute(f"PRAGMA table_info({HISTORY_TABLE})")]
        skip = {"id", "table_name", "local_id", "changed_at"}
        cols = [n for n in names if n not in skip]
        select = ", ".join(f"typeof({_q(n)}), {_q(n)}" for n in cols)
        out: dict[int, MessageRow] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT local_id, changed_at, {select} FROM {HISTORY_TABLE} WHERE lower(table_name) = lower(?) "
                f"AND local_id IN ({marks}) AND local_type IS NOT ? ORDER BY changed_at DESC, id DESC",
                [table, *chunk, SYSTEM_TYPE],
            ).fetchall()
            for r in rows:
                local_id = int(r[0])
                if local_id in out:
                    continue
                columns: dict[str, tuple[str, Any]] = {}
                for i, name in enumerate(cols):
                    columns[name] = (_decode(r[2 + 2 * i]), r[3 + 2 * i])
                out[local_id] = MessageRow(
                    message_id=f"{base}:{table}:{local_id}", stem=f"{base}{ARCHIVE_SUFFIX}", base=base, table=table,
                    local_id=local_id, columns=columns, db_path=path, extra={"changed_at": int(r[1] or 0)},
                )
        _resolve_senders(conn, out.values())
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _resolve_senders(conn: sqlite3.Connection, rows: Iterable[MessageRow]) -> None:
    for row in rows:
        try:
            hit = conn.execute("SELECT user_name FROM Name2Id WHERE rowid = ?", (int(row.value("real_sender_id") or 0),)).fetchone()
        except sqlite3.Error:
            return
        if hit and hit[0]:
            row.sender_username = _decode(hit[0])


def _voice_on_disk(account_dir: Path, server_id: int) -> bool:
    if server_id <= 0:
        return False
    for path in sorted(Path(account_dir).glob("media_*.db")):
        if not re.fullmatch(r"media_\d+\.db", path.name):
            continue
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            continue
        try:
            if conn.execute("SELECT 1 FROM VoiceInfo WHERE svr_id = ? LIMIT 1", (int(server_id),)).fetchone():
                return True
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return False


def _file_on_disk(account_dir: Path, username: str, md5: str, kind: str) -> bool:
    md5 = str(md5 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", md5):
        return False
    from ..media_helpers import _resolve_account_wxid_dir, _resolve_media_path_from_hardlink, _try_find_decrypted_resource

    try:
        if kind in {"image", "emoji"} and _try_find_decrypted_resource(Path(account_dir), md5):
            return True
    except Exception:
        pass
    try:
        wxid_dir = _resolve_account_wxid_dir(Path(account_dir))
        if wxid_dir is None:
            return False
        hit = _resolve_media_path_from_hardlink(Path(account_dir) / "hardlink.db", wxid_dir, md5, kind, username)
        return bool(hit and Path(hit).exists())
    except Exception:
        return False


def _media_url(base_url: str, path: str, account: str, username: str, **params: str) -> str:
    query = "&".join(f"{k}={quote(str(v))}" for k, v in {"account": account, **params, "username": username}.items() if v)
    return f"{base_url}{path}?{query}"


def describe_original(
    account_dir: Path, username: str, row: MessageRow, item: dict[str, Any], *, base_url: str = ""
) -> dict[str, Any]:
    """The `revokedOriginal` payload: text, or a typed placeholder plus media when still on disk."""

    rt = str(item.get("renderType") or "text")
    account = Path(account_dir).name
    out: dict[str, Any] = {
        "renderType": rt,
        "type": int(item.get("type") or row.local_type),
        "content": str(item.get("content") or ""),
        "title": str(item.get("title") or ""),
        "fileSize": str(item.get("fileSize") or ""),
        "createTime": int(item.get("createTime") or row.create_time),
        "senderUsername": str(item.get("senderUsername") or row.sender_username or ""),
        "isSent": bool(item.get("isSent")),
        "retainedAt": int(row.extra.get("changed_at") or 0),
    }
    if rt not in _MEDIA_TYPES:
        if rt == "quote":
            out["quoteTitle"] = str(item.get("quoteTitle") or "")
            out["quoteContent"] = str(item.get("quoteContent") or "")
        return out
    available = False
    if rt == "image":
        md5 = str(item.get("imageMd5") or "")
        available = _file_on_disk(account_dir, username, md5, "image")
        if available:
            out["imageUrl"] = _media_url(base_url, "/api/chat/media/image", account, username, md5=md5, v="local-quality-1")
        out["content"] = "[图片]"
    elif rt == "emoji":
        md5 = str(item.get("emojiMd5") or "")
        available = _file_on_disk(account_dir, username, md5, "emoji")
        if available:
            out["imageUrl"] = _media_url(base_url, "/api/chat/media/emoji", account, username, md5=md5)
        out["content"] = "[表情]"
    elif rt == "voice":
        sid = int(item.get("serverId") or row.server_id or 0)
        available = _voice_on_disk(account_dir, sid)
        out["voiceLength"] = str(item.get("voiceLength") or "")
        if available:
            out["voiceUrl"] = _media_url(base_url, "/api/chat/media/voice", account, "", server_id=str(sid))
    elif rt == "video":
        md5 = str(item.get("videoThumbMd5") or "")
        available = _file_on_disk(account_dir, username, md5, "video_thumb")
        if available:
            out["videoThumbUrl"] = _media_url(base_url, "/api/chat/media/video_thumb", account, username, md5=md5)
        out["content"] = "[视频]"
    elif rt == "file":
        md5 = str(item.get("fileMd5") or "")
        available = _file_on_disk(account_dir, username, md5, "file")
        out["content"] = f"[文件] {out['title']}".strip() if out["title"] else "[文件]"
    out["mediaAvailable"] = bool(available)
    return out


def attach_revoked_originals(account_dir: Path, username: str, items: list[dict[str, Any]], *, base_url: str = "") -> int:
    """Set `revokedOriginal` on revoke notices whose original the fork retained. Returns how many."""

    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        if int(item.get("type") or 0) != SYSTEM_TYPE or item.get("revokedOriginal"):
            continue
        key = item_key(str(item.get("id") or ""))
        if key is None or key[0] == "local":
            continue
        wanted.setdefault((key[0], str(item.get("id")).split(":", 2)[1]), []).append(item)
    if not wanted:
        return 0
    attached = 0
    for (base, table), notices in wanted.items():
        if not (Path(account_dir) / f"{base_stem(base)}{ARCHIVE_SUFFIX}.db").is_file():
            continue
        found = history_rows(account_dir, base, table, [int(n.get("localId") or 0) for n in notices])
        if not found:
            continue
        ordered = [(n, found[int(n.get("localId") or 0)]) for n in notices if int(n.get("localId") or 0) in found]
        rendered = render_rows(account_dir, username, [row for _n, row in ordered])
        for (notice, row), original in zip(ordered, rendered):
            notice["revokedOriginal"] = describe_original(account_dir, username, row, original, base_url=base_url)
            attached += 1
    return attached


def original_search_text(item: dict[str, Any]) -> str:
    original = item.get("revokedOriginal") or {}
    return "\n".join(str(original.get(k) or "") for k in ("content", "title", "quoteContent") if original.get(k))


__all__ = ["SYSTEM_TYPE", "attach_revoked_originals", "describe_original", "history_rows", "original_search_text"]
