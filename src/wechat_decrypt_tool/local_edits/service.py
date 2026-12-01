"""Create, undo and list local edits (UI only; see routers/local_edits.py)."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Optional

from ..chat_helpers import _decode_message_content, _iter_message_db_paths
from .overlay import (
    CONFLICT_MESSAGES,
    ChatOverlay,
    addition_item,
    apply_state,
    op_conflict,
    resolve_state,
)
from .rows import (
    BadMessageId,
    MessageRow,
    _read_from,
    chat_table,
    parse_message_id,
    read_row,
    render_rows,
    row_from_before_image,
)
from .store import LOCAL_STEM, active_ops, all_ops, get_op, insert_op, target_key, undo_ops

EDITABLE_RENDER_TYPES = {"text", "quote"}
FINANCIAL_RENDER_TYPES = {"transfer", "redPacket"}
FINANCIAL_APP_TYPES = {2000, 2001, 2002, 2003}  # transfer, red packet, AA / pay variants
PAY_CHATS = {"gh_3dfda90e39d6"}  # WeChat Pay notices
MAX_TEXT = 20000
MAX_NOTE = 2000
_EARLIEST = 946684800  # 2000-01-01


class LocalEditError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _err(status: int, code: str, message: str) -> LocalEditError:
    return LocalEditError(status, code, message)


def _financial(username: str, row: Optional[MessageRow], item: dict[str, Any]) -> bool:
    if username in PAY_CHATS:
        return True
    if str(item.get("renderType") or "") in FINANCIAL_RENDER_TYPES:
        return True
    if row is None:
        return False
    local_type = row.local_type
    if local_type & 0xFFFFFFFF == 49 and (local_type >> 32) in FINANCIAL_APP_TYPES:
        return True
    raw = _decode_message_content(row.value("compress_content"), row.value("message_content")).lower()
    if "<wcpayinfo" in raw:
        return True
    match = re.search(r"<appmsg\b.*?<type>\s*(\d+)\s*</type>", raw, flags=re.DOTALL)
    return bool(match and int(match.group(1)) in FINANCIAL_APP_TYPES)


_FINANCIAL_MESSAGE = "转账、红包和支付类记录不能在本地修改、隐藏、加备注或补录。"


def _text(value: Any, *, field: str, limit: int) -> str:
    text = str(value if value is not None else "").replace("\r\n", "\n")
    if not text.strip():
        raise _err(400, "empty_content", "内容不能为空。")
    if len(text) > limit:
        raise _err(400, "too_long", f"{field}最多 {limit} 个字符。")
    return text


class _Target:
    """The message an operation is about, with its current overlay state."""

    def __init__(self, account_dir: Path, username: str, message_id: str) -> None:
        self.account_dir = Path(account_dir)
        self.username = str(username or "").strip()
        if not self.username:
            raise _err(400, "missing_username", "缺少会话。")
        try:
            stem, table, local_id = parse_message_id(message_id)
        except BadMessageId:
            raise _err(400, "invalid_message_id", "消息 ID 无效。") from None
        self.local = stem == LOCAL_STEM
        self.row: Optional[MessageRow] = None
        self.add_op: Optional[dict[str, Any]] = None
        overlay = ChatOverlay.load(self.account_dir, self.username) or ChatOverlay(self.account_dir, self.username, [])
        if self.local:
            op = get_op(self.account_dir, local_id)
            if not op or op["kind"] != "add" or op["undone_at"] is not None or op["username"] != self.username:
                raise _err(404, "message_not_found", "找不到这条本地补录的消息（可能已撤销）。")
            self.add_op = op
            self.item = addition_item(op, self_username=overlay.self_username, chat_username=self.username)
            self.key = (LOCAL_STEM, "", int(op["id"]))
            self.message_id = self.item["id"]
        else:
            try:
                self.row = read_row(self.account_dir, message_id, username=self.username)
            except BadMessageId:
                raise _err(400, "invalid_message_id", "这条消息不属于这个会话。") from None
            if self.row is None:
                raise _err(404, "message_not_found", "找不到这条消息。")
            self.item = render_rows(self.account_dir, self.username, [self.row])[0]
            self.key = (self.row.base, self.row.table.lower(), self.row.local_id)
            self.message_id = self.row.message_id
        self.ops = overlay.by_key.get(self.key, [])
        self.state = resolve_state(self.ops, self.row)
        self.wechat_content = str(self.item.get("content") or "")
        shown = dict(self.item)
        apply_state(shown, self.state)
        self.shown_content = str(shown.get("content") or "")

    def check_not_financial(self) -> None:
        if _financial(self.username, self.row, self.item):
            raise _err(422, "financial_record", _FINANCIAL_MESSAGE)

    def record(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        rendered = {
            "content": self.shown_content,
            "wechatContent": self.wechat_content,
            "renderType": str(self.item.get("renderType") or ""),
            "senderUsername": str(self.item.get("senderUsername") or ""),
            "isSent": bool(self.item.get("isSent")),
            "createTime": int(self.item.get("createTime") or 0),
            "hidden": self.state.hide is not None,
            "note": str(self.state.note["payload"].get("note") or "") if self.state.note else "",
        }
        if self.local:
            op = self.add_op or {}
            ident = {"server_id": 0, "create_time": int(self.item["createTime"]), "local_type": 1,
                     "row_hash": f"add:{op.get('id')}", "content_hash": f"add:{op.get('id')}"}
            before = {"addOp": int(op.get("id") or 0), "rendered": rendered}
            stem, table, local_id = self.key
        else:
            row = self.row
            assert row is not None
            ident = {"server_id": row.server_id, "create_time": row.create_time, "local_type": row.local_type,
                     "row_hash": row.row_hash(), "content_hash": row.content_hash()}
            before = {"row": row.before_image(), "location": row.message_id, "rendered": rendered}
            stem, table, local_id = row.base, row.table, row.local_id
        return insert_op(
            self.account_dir, kind=kind, username=self.username, message_id=self.message_id, db_stem=stem,
            table_name=table, local_id=local_id, before=before, payload=payload, **ident,
        )


def edit_message(account_dir: Path, *, username: str, message_id: str, content: Any) -> dict[str, Any]:
    target = _Target(account_dir, username, message_id)
    target.check_not_financial()
    if not target.local and str(target.item.get("renderType") or "") not in EDITABLE_RENDER_TYPES:
        raise _err(400, "not_editable", "只能修改文字消息（含引用回复的文字）。图片、文件等可以隐藏或加备注。")
    if target.state.hide is not None:
        raise _err(409, "hidden", "这条消息已隐藏，请先恢复。")
    text = _text(content, field="消息内容", limit=MAX_TEXT)
    if text == target.shown_content:
        raise _err(409, "unchanged", "内容没有变化。")
    op = target.record("edit", {"content": text})
    return {"op": op, "item": listing_item(account_dir, username, target.key)}


def hide_message(account_dir: Path, *, username: str, message_id: str) -> dict[str, Any]:
    target = _Target(account_dir, username, message_id)
    target.check_not_financial()
    if target.local:
        raise _err(400, "not_editable", "本地补录的消息不需要隐藏，直接撤销即可。")
    if target.state.hide is not None:
        raise _err(409, "already_hidden", "这条消息已经隐藏。")
    op = target.record("hide", {})
    return {"op": op, "item": listing_item(account_dir, username, target.key)}


def restore_message(account_dir: Path, *, username: str, message_id: str) -> dict[str, Any]:
    target = _Target(account_dir, username, message_id)
    hides = [int(op["id"]) for op in target.ops if op["kind"] == "hide"]
    if not hides:
        raise _err(409, "not_hidden", "这条消息没有被隐藏。")
    undo_ops(account_dir, hides, "restore")
    return {"op": get_op(account_dir, hides[-1]), "item": listing_item(account_dir, username, target.key)}


def note_message(account_dir: Path, *, username: str, message_id: str, note: Any) -> dict[str, Any]:
    target = _Target(account_dir, username, message_id)
    target.check_not_financial()
    text = _text(note, field="备注", limit=MAX_NOTE)
    op = target.record("note", {"note": text})
    return {"op": op, "item": listing_item(account_dir, username, target.key)}


def _chat_exists(account_dir: Path, username: str) -> bool:
    table = chat_table(username).lower()
    import sqlite3

    for path in _iter_message_db_paths(Path(account_dir)):
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            continue
        try:
            if any(str(n).lower() == table for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")):
                return True
        except sqlite3.Error:
            continue
        finally:
            conn.close()
    session = Path(account_dir) / "session.db"
    if session.is_file():
        conn = sqlite3.connect(session.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        try:
            return conn.execute("SELECT 1 FROM SessionTable WHERE username = ?", (username,)).fetchone() is not None
        except sqlite3.Error:
            return False
        finally:
            conn.close()
    return False


def add_message(
    account_dir: Path,
    *,
    username: str,
    content: Any,
    create_time: Any,
    is_sent: Any,
    sender_username: Any = None,
    render_type: Any = None,
) -> dict[str, Any]:
    username = str(username or "").strip()
    if not username:
        raise _err(400, "missing_username", "缺少会话。")
    if username in PAY_CHATS:
        raise _err(422, "financial_record", _FINANCIAL_MESSAGE)
    if render_type not in (None, "", "text"):
        raise _err(422, "financial_record" if str(render_type) in FINANCIAL_RENDER_TYPES else "not_editable",
                   _FINANCIAL_MESSAGE if str(render_type) in FINANCIAL_RENDER_TYPES else "只能补录文字消息。")
    if not _chat_exists(account_dir, username):
        raise _err(404, "chat_not_found", "找不到这个会话。")
    text = _text(content, field="消息内容", limit=MAX_TEXT)
    try:
        ts = int(create_time)
    except (TypeError, ValueError):
        raise _err(400, "invalid_time", "时间无效。") from None
    if ts < _EARLIEST or ts > int(time.time()) + 86400:
        raise _err(400, "invalid_time", "时间超出范围。")
    if not isinstance(is_sent, bool):
        raise _err(400, "invalid_sender", "请指定是我发的还是对方发的。")
    sender = str(sender_username or "").strip()
    if is_sent or not username.endswith("@chatroom"):
        sender = ""
    if len(sender) > 200:
        raise _err(400, "invalid_sender", "发送者无效。")
    payload = {"content": text, "createTime": ts, "isSent": is_sent, "senderUsername": sender}
    op = insert_op(
        account_dir, kind="add", username=username, message_id="", db_stem=LOCAL_STEM, table_name="", local_id=0,
        server_id=0, create_time=ts, local_type=1, row_hash="add", content_hash="add",
        before={"rendered": None}, payload=payload,
    )
    return {"op": op, "item": listing_item(account_dir, username, (LOCAL_STEM, "", int(op["id"])))}


def undo(account_dir: Path, *, op_id: Any) -> dict[str, Any]:
    try:
        op = get_op(account_dir, int(op_id))
    except (TypeError, ValueError):
        op = None
    if op is None:
        raise _err(404, "op_not_found", "找不到这条本地修改。")
    if op["undone_at"] is not None:
        raise _err(409, "already_undone", "这条本地修改已经撤销。")
    ids = [int(op["id"])]
    if op["kind"] == "add":  # edits and notes on an added message go with it
        ids += [int(o["id"]) for o in active_ops(account_dir, username=op["username"]) if target_key(o) == target_key(op)]
    undo_ops(account_dir, ids, "undo")
    return {"op": get_op(account_dir, int(op["id"])), "item": listing_item(account_dir, op["username"], target_key(op))}


def reset_message(account_dir: Path, *, username: str, message_id: str) -> dict[str, Any]:
    try:
        stem, table, local_id = parse_message_id(message_id)
    except BadMessageId:
        raise _err(400, "invalid_message_id", "消息 ID 无效。") from None
    if stem == LOCAL_STEM:
        key = (LOCAL_STEM, "", local_id)
    else:
        from .rows import base_stem

        key = (base_stem(stem), table.lower(), local_id)
    ids = [int(o["id"]) for o in active_ops(account_dir, username=username) if target_key(o) == key]
    if not ids:
        raise _err(409, "nothing_to_reset", "这条消息没有本地修改。")
    undone = undo_ops(account_dir, ids, "reset_message")
    return {"undone": undone, "item": listing_item(account_dir, username, key)}


def reset_chat(account_dir: Path, *, username: str) -> dict[str, Any]:
    ids = [int(o["id"]) for o in active_ops(account_dir, username=str(username or ""))]
    return {"undone": undo_ops(account_dir, ids, "reset_chat") if ids else 0}


# -- listing -------------------------------------------------------------------------------------
def _find_row(account_dir: Path, key: tuple[str, str, int], ops: list[dict[str, Any]]) -> Optional[MessageRow]:
    """The target's row: the copy (live or archived) whose identity matches the ops, else whatever is there."""

    found: Optional[MessageRow] = None
    for candidate in (f"{key[0]}.db", f"{key[0]}_fork_archive.db"):
        row = _read_from(Path(account_dir) / candidate, key[1], key[2], Path(account_dir))
        if row is None:
            continue
        if not ops or op_conflict(ops[0], row) is None:
            return row
        found = found or row
    return found


def _public_op(op: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(op["id"]), "kind": op["kind"], "messageId": op["message_id"], "createdAt": int(op["created_at"]),
        "undoneAt": op["undone_at"], "undoneReason": op["undone_reason"], "payload": op["payload"],
    }


def _item_for(account_dir: Path, username: str, key: tuple[str, str, int], ops: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    active = [o for o in ops if o["undone_at"] is None]
    overlay = ChatOverlay(account_dir, username, [])
    if key[0] == LOCAL_STEM:
        add = next((o for o in ops if o["kind"] == "add"), None) or get_op(account_dir, key[2])
        if add is None:
            return None
        base_item = addition_item(add, self_username=overlay.self_username, chat_username=username)
        row = None
        wechat_content = ""
    else:
        row = _find_row(account_dir, key, active or ops)
        if row is None:
            first = ops[0]
            row_image = (first.get("before") or {}).get("row") or {}
            rebuilt = row_from_before_image(first["message_id"], row_image)
            base_item = render_rows(account_dir, username, [rebuilt])[0] if row_image else {"content": "", "renderType": ""}
        else:
            base_item = render_rows(account_dir, username, [row])[0]
        wechat_content = str(base_item.get("content") or "")
    state = resolve_state([o for o in active if o["kind"] != "add"], row)
    shown = dict(base_item)
    apply_state(shown, state)
    conflict = None
    if state.conflicts:
        reason = state.conflicts[0][1]
        conflict = {"reason": reason, "message": CONFLICT_MESSAGES.get(reason, "本地修改未生效")}
    add_active = key[0] == LOCAL_STEM and any(o["kind"] == "add" and o["undone_at"] is None for o in ops)
    return {
        "messageId": f"{LOCAL_STEM}:{key[2]}" if key[0] == LOCAL_STEM else (row.message_id if row else ops[0]["message_id"]),
        "username": username,
        "localOnly": key[0] == LOCAL_STEM,
        "active": bool(add_active or state.hide or state.edit or state.note),
        "createTime": int(base_item.get("createTime") or 0),
        "senderUsername": str(base_item.get("senderUsername") or ""),
        "isSent": bool(base_item.get("isSent")),
        "renderType": str(base_item.get("renderType") or ""),
        "originalContent": wechat_content,
        "currentContent": str(shown.get("content") or ""),
        "hidden": state.hide is not None,
        "edited": state.edit is not None,
        "note": str(state.note["payload"].get("note") or "") if state.note else "",
        "conflict": conflict,
        "ops": [_public_op(o) for o in ops],
        "lastChangedAt": max(int(o["undone_at"] or o["created_at"]) for o in ops),
    }


def listing_item(account_dir: Path, username: str, key: tuple[str, str, int]) -> Optional[dict[str, Any]]:
    ops = [o for o in all_ops(account_dir, username=username) if target_key(o) == key]
    return _item_for(account_dir, username, key, ops) if ops else None


def listing(account_dir: Path, *, username: Optional[str] = None, include_undone: bool = False) -> dict[str, Any]:
    from ..chat_helpers import _load_contact_rows, _pick_display_name

    ops = all_ops(account_dir, username=username) if include_undone else active_ops(account_dir, username=username)
    groups: dict[tuple[str, tuple[str, str, int]], list[dict[str, Any]]] = {}
    for op in ops:
        groups.setdefault((op["username"], target_key(op)), []).append(op)
    items = [it for (chat, key), group in groups.items() if (it := _item_for(account_dir, chat, key, group))]
    contacts = _load_contact_rows(Path(account_dir) / "contact.db",
                                  sorted({it["username"] for it in items} | {it["senderUsername"] for it in items if it["senderUsername"]}))
    for it in items:
        it["conversationName"] = _pick_display_name(contacts.get(it["username"]), it["username"])
        su = it["senderUsername"]
        it["senderDisplayName"] = _pick_display_name(contacts.get(su), su) if su else ""
    items.sort(key=lambda it: it["lastChangedAt"], reverse=True)
    active = [it for it in items if it["active"]]
    counts = {
        "messages": len(active),
        "edit": sum(1 for it in active if it["edited"]),
        "hide": sum(1 for it in active if it["hidden"]),
        "note": sum(1 for it in active if it["note"]),
        "add": sum(1 for it in active if it["localOnly"]),
        "conflicts": sum(1 for it in items if it["conflict"]),
    }
    return {"account": Path(account_dir).name, "username": username, "counts": counts, "items": items}


__all__ = [
    "LocalEditError", "add_message", "edit_message", "hide_message", "listing", "note_message", "reset_chat",
    "reset_message", "restore_message", "undo",
]
