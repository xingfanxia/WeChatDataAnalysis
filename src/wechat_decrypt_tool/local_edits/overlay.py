"""Apply the local-edit overlay where message rows become API items.

Called from the chat read paths (`/api/chat/messages`, `/api/chat/messages/around`,
`/api/chat/search`) and from exports. The mirrored message databases are only
read. Every operation is checked against the row it was bound to: if WeChat
later replaced or changed that row, the operation is reported as a conflict
(`localConflict`) and not applied.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

from ..account_identity import resolve_account_self_username
from .revoked import attach_revoked_originals, original_search_text
from .rows import (MessageRow, RowUnreadable, _read_from, base_stem, before_fingerprint, captured_row, chat_table,
                   item_key, parse_message_id)
from ..standalone_sync.archive import ARCHIVE_SUFFIX
from .store import LOCAL_STEM, StoreUnreadable, active_ops, get_op, target_key

CONFLICT_MESSAGES = {
    "missing": "本地修改未生效：原消息已不在本地数据中",
    "replaced": "本地修改未生效：这条位置上的消息已被微信换成另一条",
    "changed": "本地修改未生效：原消息在微信中已改变（例如被撤回）",
}
ADDED_SORT_OFFSET = 999  # local additions sort after real messages of the same second


def sort_key(m: dict[str, Any]) -> tuple[int, int, int]:
    return (int(m.get("createTime") or 0), int(m.get("sortSeq") or 0), int(m.get("localId") or 0))


def window_key(m: dict[str, Any]) -> tuple[int, int, str, int]:
    mid = str(m.get("id") or "")
    return (int(m.get("createTime") or 0), int(m.get("sortSeq") or 0), mid.split(":", 1)[0] if ":" in mid else "",
            int(m.get("localId") or 0))


def op_conflict(op: dict[str, Any], row: Optional[MessageRow]) -> Optional[str]:
    """None when the op still applies to `row`, else the conflict reason."""

    if op["db_stem"] == LOCAL_STEM:
        return None
    if row is None:
        return "missing"
    if row.server_id != int(op["server_id"] or 0) or row.create_time != int(op["create_time"] or 0):
        return "replaced"
    if row.content_hash() != op["content_hash"]:
        return "changed"
    return None


@dataclass
class TargetState:
    hide: Optional[dict[str, Any]] = None
    edit: Optional[dict[str, Any]] = None
    note: Optional[dict[str, Any]] = None
    conflicts: list[tuple[dict[str, Any], str]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.hide or self.edit or self.note or self.conflicts)


def resolve_state(ops: list[dict[str, Any]], row: Optional[MessageRow]) -> TargetState:
    state = TargetState()
    for op in ops:  # ordered by id: the latest edit / note wins
        reason = op_conflict(op, row)
        if reason:
            state.conflicts.append((op, reason))
        elif op["kind"] == "hide":
            state.hide = state.hide or op
        elif op["kind"] == "edit":
            state.edit = op
        elif op["kind"] == "note":
            state.note = op
    return state


def resolve_captured(ops: list[dict[str, Any]], fingerprint: str) -> TargetState:
    """`resolve_state` for a row as a route read it (`rows.captured_row`), without reading the file again:
    an op applies when the row has the identity (server id, create time) and the content columns the op was
    made on (`rows.before_fingerprint`); otherwise it is a conflict ("replaced" / "changed")."""

    identity = fingerprint.rsplit(":", 1)[0]
    state = TargetState()
    for op in ops:
        if op["db_stem"] == LOCAL_STEM:
            reason = None
        else:
            expected = op.get("_fingerprint") or before_fingerprint(op)
            op["_fingerprint"] = expected
            reason = None if expected == fingerprint else "replaced" if expected.rsplit(":", 1)[0] != identity else "changed"
        if reason:
            state.conflicts.append((op, reason))
        elif op["kind"] == "hide":
            state.hide = state.hide or op
        elif op["kind"] == "edit":
            state.edit = op
        elif op["kind"] == "note":
            state.note = op
    return state


def unreadable_state(ops: list[dict[str, Any]]) -> TargetState:
    """The row cannot be read to check: an active hide is kept (nothing of it is shown), edits and notes are
    not applied."""

    return TargetState(hide=next((op for op in ops if op["kind"] == "hide"), None))


def apply_state(item: dict[str, Any], state: TargetState) -> None:
    if state.edit is not None:
        item["localEdit"] = {
            "kind": "edit",
            "opId": int(state.edit["id"]),
            "originalContent": str(item.get("content") or ""),
            "editedAt": int(state.edit["created_at"]),
        }
        item["content"] = str(state.edit["payload"].get("content") or "")
    if state.note is not None:
        item["localNote"] = {
            "opId": int(state.note["id"]),
            "text": str(state.note["payload"].get("note") or ""),
            "notedAt": int(state.note["created_at"]),
        }
    if state.conflicts:
        reason = state.conflicts[0][1]
        item["localConflict"] = {
            "reason": reason,
            "message": CONFLICT_MESSAGES.get(reason, "本地修改未生效"),
            "opIds": [int(op["id"]) for op, _r in state.conflicts],
            "kinds": sorted({str(op["kind"]) for op, _r in state.conflicts}),
        }


def addition_item(op: dict[str, Any], *, self_username: str, chat_username: str) -> dict[str, Any]:
    payload = op["payload"]
    create_time = int(payload.get("createTime") or 0)
    is_sent = bool(payload.get("isSent"))
    sender = self_username if is_sent else str(payload.get("senderUsername") or "")
    if not sender and not is_sent and not chat_username.endswith("@chatroom"):
        sender = chat_username
    return {
        "id": f"{LOCAL_STEM}:{int(op['id'])}",
        "localId": 0,
        "serverId": 0,
        "serverIdStr": "",
        "type": 1,
        "createTime": create_time,
        "sortSeq": create_time * 1000 + ADDED_SORT_OFFSET,
        "senderUsername": sender,
        "isSent": is_sent,
        "renderType": "text",
        "content": str(payload.get("content") or ""),
        "atUsernames": [],
        "atUsers": [],
        "title": "", "url": "", "from": "", "fromUsername": "", "recordItem": "", "quoteUsername": "",
        "quoteServerId": "", "quoteType": "", "quoteTitle": "", "quoteContent": "", "amount": "", "fileSize": "",
        "fileMd5": "", "paySubType": "", "transferStatus": "", "transferId": "", "_rawText": "",
        "localOnly": True,
        "localAdd": {"opId": int(op["id"]), "addedAt": int(op["created_at"])},
    }


class ChatOverlay:
    """Active operations of one chat, grouped by target."""

    def __init__(self, account_dir: Path, username: str, ops: list[dict[str, Any]]) -> None:
        self.account_dir = Path(account_dir)
        self.username = username
        self.by_key: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        self.additions: dict[int, dict[str, Any]] = {}
        for op in ops:
            if op["kind"] == "add":
                self.additions[int(op["id"])] = op
            else:
                self.by_key.setdefault(target_key(op), []).append(op)
        self._self_username: Optional[str] = None

    @classmethod
    def load(cls, account_dir: Path, username: str) -> Optional["ChatOverlay"]:
        ops = active_ops(account_dir, username=username)
        return cls(account_dir, username, ops) if ops else None

    @property
    def self_username(self) -> str:
        if self._self_username is None:
            self._self_username = resolve_account_self_username(self.account_dir) or ""
        return self._self_username

    def hidden_count(self) -> int:
        return sum(1 for ops in self.by_key.values() if any(op["kind"] == "hide" for op in ops))

    def states_for(self, items: Iterable[dict[str, Any]]) -> dict[int, TargetState]:
        """`id(item) -> state` for items that have operations.

        An item a chat route built from a row carries that row's fingerprint (`_forkRow`, `rows.captured_row`):
        the ops are judged against exactly those bytes (`resolve_captured`), never against a later read of
        the file, which the live sync may have replaced in between. Other items (search hits, semantic
        search lines, edited rows re-rendered for search) show text that was not read from the row checked
        here, so an active hide always applies to them, even when the row has changed since; the row is
        re-read only for edits and notes (a read error applies none of them: `unreadable_state`).
        """

        out: dict[int, TargetState] = {}
        for item in items:
            mid = str(item.get("id") or "")
            key = item_key(mid)
            if key is None:
                continue
            ops = self.by_key.get(key)
            if not ops:
                continue
            captured = str(item.get("_forkRow") or "")
            if key[0] == LOCAL_STEM:
                if key[2] not in self.additions:
                    continue
                state = resolve_state(ops, None)
            elif captured:
                state = resolve_captured(ops, captured)
            else:
                stem, table, local_id = parse_message_id(mid)
                try:
                    row = _read_from(self.account_dir / f"{stem}.db", table, local_id, self.account_dir, strict=True)
                except RowUnreadable:
                    state = unreadable_state(ops)
                else:
                    state = resolve_state(ops, row)
                    state.hide = state.hide or next((op for op in ops if op["kind"] == "hide"), None)
            if not state.empty:
                out[id(item)] = state
        return out

    def addition_items(self) -> list[dict[str, Any]]:
        items = [addition_item(op, self_username=self.self_username, chat_username=self.username)
                 for op in self.additions.values()]
        states = self.states_for(items)
        for item in items:
            state = states.get(id(item))
            if state is not None:
                state.hide = None  # an added message is removed by undoing it, never hidden
                apply_state(item, state)
        return items


# -- semantic search snippets ------------------------------------------------------------------
def chunk_line_filter(account_dir: Path) -> Callable[[str, list[str], list[str]], tuple[list[str], list[str]]]:
    """Filter for semantic-search chunks: hidden messages drop out, edited ones show the edited text.

    The semantic index is built from the mirrored rows and knows nothing about local edits, so
    its stored chunk lines are corrected here, when results are rendered.
    """

    overlays: dict[str, Optional[ChatOverlay]] = {}

    def apply(username: str, msg_ids: list[str], lines: list[str]) -> tuple[list[str], list[str]]:
        if username not in overlays:
            overlays[username] = ChatOverlay.load(account_dir, username)
        overlay = overlays[username]
        if overlay is None:
            return msg_ids, lines
        if len(msg_ids) != len(lines):
            return [], []  # lines cannot be matched to their messages: show none of them rather than a hidden one
        items = [{"id": mid} for mid in msg_ids]
        states = overlay.states_for(items)
        if not states:
            return msg_ids, lines
        out_ids: list[str] = []
        out_lines: list[str] = []
        for item, mid, line in zip(items, msg_ids, lines):
            state = states.get(id(item))
            if state is not None and state.hide is not None:
                continue
            if state is not None and state.edit is not None:
                label, sep, _body = line.partition(": ")
                edited = " ".join(str(state.edit["payload"].get("content") or "").split())
                line = f"{label}{sep}{edited} 〔已在本应用编辑〕" if sep else f"{edited} 〔已在本应用编辑〕"
            out_ids.append(mid)
            out_lines.append(line)
        return out_ids, out_lines

    return apply


# -- /api/chat/messages ----------------------------------------------------------------------
def extra_scan(account_dir: Path, username: str) -> int:
    """How many more rows a page must read so hidden rows do not shorten it."""

    overlay = ChatOverlay.load(account_dir, username)
    return overlay.hidden_count() if overlay else 0


def overlay_list(
    account_dir: Path,
    username: str,
    merged_desc: list[dict[str, Any]],
    *,
    take: int,
    has_more: bool,
    progressive: bool = False,
) -> list[dict[str, Any]]:
    """Newest-first items with the overlay applied.

    `merged_desc` holds at least the newest `take` rows of the chat (complete
    when `has_more` is false). Hidden rows are dropped and local additions are
    inserted only where the rows read so far are complete, so offset paging
    stays consistent. In progressive (type-filtered) mode positions are raw
    scan offsets: hidden rows are only marked and dropped from the final page
    by `finish_page`, and additions are not inserted.
    """

    overlay = ChatOverlay.load(account_dir, username)
    if overlay is None:
        return merged_desc
    states = overlay.states_for(merged_desc)
    out: list[dict[str, Any]] = []
    for item in merged_desc:
        state = states.get(id(item))
        if state is not None and state.hide is not None:
            if progressive:
                item["_forkHidden"] = True
                out.append(item)
            continue
        if state is not None:
            apply_state(item, state)
        out.append(item)
    if progressive:
        return out
    boundary = sort_key(merged_desc[take - 1]) if has_more and 0 < take <= len(merged_desc) else None
    for item in overlay.addition_items():
        if boundary is None or sort_key(item) >= boundary:
            out.append(item)
    out.sort(key=sort_key, reverse=True)
    if boundary is not None:
        out = [m for m in out if sort_key(m) >= boundary]
    return out


def finish_page(account_dir: Path, username: str, page: list[dict[str, Any]], *, base_url: str = "") -> list[dict[str, Any]]:
    """Last step on a page: drop rows marked hidden, attach retained revoke originals (never to a hidden anchor)."""

    page = [m for m in page if not m.pop("_forkHidden", False)]
    drop_private(page)
    try:
        attach_revoked_originals(account_dir, username, [m for m in page if not m.get("localHidden")], base_url=base_url)
    except Exception:
        pass
    return page


def drop_private(items: Iterable[dict[str, Any]]) -> None:
    """Remove the fork's private item fields (`_forkRow`) before items leave in a response. Called by
    `finish_page` and at the start of `routers.chat._postprocess_full_messages`, the last step of every
    route that builds items from rows (/around in both modes, favorites' `originalMessage`)."""

    for item in items:
        item.pop("_forkRow", None)


class HiddenIndex:
    """Every message with an active hide, for lists whose rows are not read through the chat routes (records from
    WeChat's general database, official-account messages, insights call and revoke lists).

    Conservative, like search: an active hide applies whatever the row looks like now, because the text such a
    list shows was not read from the row checked here. Built once per request; an unreadable store raises
    StoreUnreadable (the list then fails, it never shows everything)."""

    def __init__(self, account_dir: Path) -> None:
        ops = [op for op in active_ops(account_dir) if op["kind"] == "hide" and op["db_stem"] != LOCAL_STEM]
        self.rows = {target_key(op) for op in ops}
        self.by_table_local = {(str(op["table_name"]).lower(), int(op["local_id"])) for op in ops}
        self.by_server = {(str(op["username"]), int(op["server_id"] or 0)) for op in ops if int(op["server_id"] or 0)}

    def __bool__(self) -> bool:
        return bool(self.rows)

    def message_id(self, message_id: str) -> bool:
        key = item_key(str(message_id or ""))
        return key is not None and key in self.rows

    def chat_local(self, username: str, local_id: Any) -> bool:
        """A row of `username`'s chat table by local id (any shard: a conservative over-match)."""

        return (chat_table(str(username)).lower(), int(local_id or 0)) in self.by_table_local

    def chat_server(self, username: str, server_id: Any) -> bool:
        return (str(username), int(server_id or 0)) in self.by_server


class HiddenServerIds:
    """`server_id in this`: a message with this server id, in any chat, has an active hide.

    For a chat export's forwarded histories: an item that names its source message by server id
    (`fromnewmsgid`) must not bring that message's picture into the export when the message is hidden.
    The store is read on the first test only (exports with no such item never read it); a store that cannot be
    read makes every server id count as hidden (nothing is looked up by server id, the export goes on)."""

    def __init__(self, account_dir: Path) -> None:
        self._account_dir = Path(account_dir)
        self._ids: Optional[frozenset[int]] = None
        self._unreadable = False

    def __contains__(self, server_id: Any) -> bool:
        if self._ids is None and not self._unreadable:
            try:
                self._ids = frozenset(sid for _chat, sid in HiddenIndex(self._account_dir).by_server)
            except StoreUnreadable:
                self._unreadable = True
        if self._unreadable:
            return True
        try:
            return int(server_id or 0) in self._ids
        except (TypeError, ValueError):
            return True


def drop_hidden_items(account_dir: Path, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chat-builder items (`_forkRow` captured) minus hidden ones, judged like the chat list (`resolve_captured`).
    For lookups outside the chat routes that return such items (favorites' `originalMessage`)."""

    ops = [op for op in active_ops(account_dir) if op["db_stem"] != LOCAL_STEM]
    if not ops:
        return items
    by_key: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for op in ops:
        by_key.setdefault(target_key(op), []).append(op)
    kept = []
    for item in items:
        key = item_key(str(item.get("id") or ""))
        target_ops = by_key.get(key) if key else None
        if target_ops:
            captured = str(item.get("_forkRow") or "")
            hidden = (resolve_captured(target_ops, captured).hide is not None if captured
                      else any(op["kind"] == "hide" for op in target_ops))
            if hidden:
                continue
        kept.append(item)
    return kept


def hidden_local_ids_sql(account_dir: Path, db_path: Any, table: str, *, unreadable: Optional[str] = None) -> str:
    """` AND local_id NOT IN (...)` for the rows of one message table hidden in this app ("" when none), so a
    route that pages that table straight from SQL (`/api/biz/messages`) leaves them out before LIMIT/OFFSET and
    its `scanned` / offsets count the same rows the caller sees. Integers only (from the store).

    A store that cannot be read raises StoreUnreadable, or, when `unreadable` is given, that fragment is returned
    instead (the annual summary passes " AND 0": pick no message text at all rather than fail the page)."""

    try:
        rows = hidden_rows(account_dir)
    except StoreUnreadable:
        if unreadable is None:
            raise
        return unreadable
    stem, wanted = base_stem(Path(str(db_path)).stem), str(table).lower()
    ids = sorted({int(local_id) for (s, t, local_id) in rows if s == stem and t == wanted})
    return f" AND local_id NOT IN ({', '.join(str(i) for i in ids)})" if ids else ""


# (account dir, active hide ops or None when the store could not be read) for the computation in progress.
_HIDE_SNAPSHOT: ContextVar[Optional[tuple[str, Optional[tuple[dict[str, Any], ...]]]]] = ContextVar(
    "fork_local_edits_hide_snapshot", default=None
)


def _snapshot_key(account_dir: Path) -> str:
    return str(Path(account_dir).resolve())


@contextmanager
def hidden_snapshot(account_dir: Path) -> Iterator[None]:
    """Read the hidden set once for a whole computation (an annual-summary card or page): every SQL filter, phrase
    filter and cache key inside it then follows that one set, so what a cache entry quotes always matches the set
    its key names, however the store changes meanwhile, and the store is read once instead of once per scanned
    table. An unreadable store is kept as such (the filters then pick nothing). Nested use keeps the outer read."""

    key = _snapshot_key(account_dir)
    current = _HIDE_SNAPSHOT.get()
    if current is not None and current[0] == key:
        yield
        return
    try:
        ops: Optional[tuple[dict[str, Any], ...]] = tuple(_read_hide_ops(account_dir))
    except StoreUnreadable:
        ops = None
    token = _HIDE_SNAPSHOT.set((key, ops))
    try:
        yield
    finally:
        _HIDE_SNAPSHOT.reset(token)


def _read_hide_ops(account_dir: Path) -> list[dict[str, Any]]:
    return [op for op in active_ops(account_dir) if op["kind"] == "hide" and op["db_stem"] != LOCAL_STEM]


def _hide_ops(account_dir: Path) -> Iterable[dict[str, Any]]:
    """Active hide ops: the snapshot's inside `hidden_snapshot`, otherwise read now. StoreUnreadable propagates."""

    current = _HIDE_SNAPSHOT.get()
    if current is not None and current[0] == _snapshot_key(account_dir):
        if current[1] is None:
            raise StoreUnreadable()
        return current[1]
    return _read_hide_ops(account_dir)


def hidden_rows(account_dir: Path) -> frozenset:
    """(base stem, table lower, local id) of every message with an active hide; StoreUnreadable propagates."""

    return frozenset(target_key(op) for op in _hide_ops(account_dir))


def hidden_digest(account_dir: Path) -> str:
    """A short digest of the hidden set ("" when nothing is hidden), for cache keys of pages that quote message
    text (the annual summary): hiding or unhiding a message changes it. StoreUnreadable propagates."""

    rows = hidden_rows(account_dir)
    return hashlib.sha256(repr(sorted(rows)).encode("utf-8")).hexdigest()[:16] if rows else ""


# What the quoting filters leave out. Bump it whenever that changes: cache entries keyed by a hidden set under an
# older rule are then never read again (v2: typed phrases and sticker samples are decided by the source row).
QUOTING_RULES_VERSION = 2


def quoting_cache_tag(account_dir: Path) -> Optional[str]:
    """"" or "_q<rules>h<digest>" for the cache key of a page that quotes message text (`hidden_digest`,
    `QUOTING_RULES_VERSION`), so hiding or unhiding a message, or a change of the filtering rules, never serves
    quotes picked for another hidden set or by older rules; "" when nothing is hidden (nothing to leave out, so
    entries from before any filtering stay valid); None when the store cannot be read (the caller then neither
    reads nor writes that cache)."""

    try:
        digest = hidden_digest(account_dir)
    except StoreUnreadable:
        return None
    return f"_q{QUOTING_RULES_VERSION}h{digest}" if digest else ""


def _sql_text(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def hidden_fts_sql(account_dir: Path) -> str:
    """For a query over the search index's `message_fts` that picks message text to show (the annual summary's
    quotes, example sentences, phrases): ` AND (db_stem, table, local_id) NOT IN (...)` leaving out every message
    with an active hide, so the next eligible message is picked; " AND 0" (pick none) when the store cannot be
    read. Literals come from the store (stems and table names), quoted."""

    try:
        rows = hidden_rows(account_dir)
    except StoreUnreadable:
        return " AND 0"
    if not rows:
        return ""
    values = ", ".join(
        f"({_sql_text(db)}, {_sql_text(table)}, {int(local_id)})"
        for (stem, table, local_id) in sorted(rows) for db in (stem, stem + ARCHIVE_SUFFIX)
    )
    return f" AND (db_stem, lower(table_name), CAST(local_id AS INTEGER)) NOT IN (VALUES {values})"


def hidden_row_test(account_dir: Path) -> Callable[[Any, Any, Any], bool]:
    """For a scan that keeps counting every message but shows something taken from single ones (the annual
    summary's typed phrases and sticker samples): `test(db, table, local_id)` is True for a message with an active
    hide, decided by that source row (`db` is a database path or the search index's `db_stem`); True for every
    message when the store cannot be read, so nothing is shown."""

    try:
        rows = hidden_rows(account_dir)
    except StoreUnreadable:
        return lambda *_args: True
    if not rows:
        return lambda *_args: False

    def test(db: Any, table: Any, local_id: Any) -> bool:
        stem = Path(db).stem if isinstance(db, Path) else str(db or "")
        try:
            return (base_stem(stem), str(table or "").lower(), int(local_id or 0)) in rows
        except (TypeError, ValueError):
            return True  # an unreadable id: treat as hidden

    return test


def drop_hidden_revoke_records(account_dir: Path, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`/api/general/revokes` records of a message hidden in this app (a batch-revoke candidate names the message
    by chat and local id, an actual revoke by chat and server id; both carry or look up that message's text)."""

    hidden = HiddenIndex(account_dir)
    if not hidden:
        return items
    return [
        i for i in items
        if not (hidden.chat_local(str(i.get("sessionName") or ""), i.get("msgLocalId"))
                or hidden.chat_server(str(i.get("toUserName") or ""), i.get("svrId")))
    ]


def is_hidden(account_dir: Path, db_path: Path, table: str, row: Any) -> bool:
    """Whether `row`, as a route just read it from `table` of message database `db_path`, is hidden in this app.

    For the lookups that find a message by server id anywhere in the account (the chat window's nested
    history and app-message resolvers). Judged against the very row the route will return
    (`resolve_captured` on `rows.captured_row(row)`), not a second read of the file. A store that cannot be
    read counts as hidden: which messages are hidden is then unknown, and nothing is released.
    """

    try:
        key = (base_stem(Path(db_path).stem), str(table).lower(), int(row["local_id"] or 0))
        ops = [op for op in active_ops(account_dir) if op["kind"] == "hide" and target_key(op) == key]
    except StoreUnreadable:
        return True
    if not ops:
        return False
    return resolve_captured(ops, captured_row(row)).hide is not None


# What a hidden anchor of /api/chat/messages/around keeps: where it is and who sent it. Every value taken from
# the message itself (text, title, link, forwarded record, quote, media ids and URLs, amount, place, voice
# transcript, raw text...) is emptied, and its renderType becomes "localHidden" so that no later step derives
# a media URL for it (the window shows only a placeholder with a restore button).
HIDDEN_ANCHOR_KEEPS = frozenset({"id", "localId", "serverId", "serverIdStr", "type", "createTime", "sortSeq",
                                 "senderUsername", "isSent"})


def seal_hidden_anchor(item: dict[str, Any], hide_op: dict[str, Any]) -> None:
    for key, value in list(item.items()):
        if key in HIDDEN_ANCHOR_KEEPS:
            continue
        if isinstance(value, str):
            item[key] = ""
        elif isinstance(value, list):
            item[key] = []
        elif isinstance(value, bool):
            item[key] = False
        elif isinstance(value, (int, float)):
            item[key] = 0
        else:
            item[key] = None
    item["renderType"] = "localHidden"
    item["localHidden"] = {"opId": int(hide_op["id"]), "hiddenAt": int(hide_op["created_at"])}


# -- /api/chat/sessions -----------------------------------------------------------------------
def _newest_rows(account_dir: Path, username: str, limit: int) -> list[MessageRow]:
    from ..chat_helpers import _iter_message_db_paths

    table = chat_table(username).lower()
    found: list[tuple[tuple[int, int, int], Path, str, int]] = []
    for path in _iter_message_db_paths(Path(account_dir)):
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            continue
        try:
            actual = next((str(n) for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                           if str(n).lower() == table), None)
            if not actual:
                continue
            q = '"' + actual.replace('"', '""') + '"'
            for ct, seq, lid in conn.execute(
                f"SELECT create_time, COALESCE(sort_seq, 0), local_id FROM {q} "
                "ORDER BY create_time DESC, COALESCE(sort_seq, 0) DESC, local_id DESC LIMIT ?", (limit,),
            ):
                found.append(((int(ct or 0), int(seq or 0), int(lid)), path, actual, int(lid)))
        except sqlite3.Error:
            continue
        finally:
            conn.close()
    found.sort(key=lambda x: x[0], reverse=True)
    rows = [_read_from(path, table_name, lid, Path(account_dir)) for _k, path, table_name, lid in found[:limit]]
    return [r for r in rows if r is not None]


def overlay_session_previews(account_dir: Path, sessions: list[dict[str, Any]]) -> None:
    """Chats with local edits: the list preview shows the newest message as the fork shows it."""

    from .rows import render_rows

    chats = {op["username"] for op in active_ops(account_dir)}
    for session in sessions:
        username = str(session.get("username") or "")
        if username not in chats:
            continue
        overlay = ChatOverlay.load(account_dir, username)
        if overlay is None:
            continue
        take = overlay.hidden_count() + 1
        rows = _newest_rows(account_dir, username, take)
        items = render_rows(account_dir, username, rows)
        for item, row in zip(items, rows):
            item["id"] = row.message_id
        items.sort(key=sort_key, reverse=True)
        shown = overlay_list(account_dir, username, items, take=len(items), has_more=len(rows) >= take)
        if not shown:
            continue
        top = shown[0]
        text = re.sub(r"\s+", " ", str(top.get("content") or "")).strip()
        if top.get("localOnly"):
            text = f"[本地补录] {text}"
        elif top.get("localEdit"):
            text = f"{text} [已编辑]"
        session["lastMessage"] = text
        session["localEdited"] = True


# -- /api/chat/messages/around --------------------------------------------------------------
def local_anchor(account_dir: Path, username: str, anchor_id: str, db_paths: list[Path]) -> Optional[tuple[str, str]]:
    """For a `local:<op id>` anchor: `(real neighbour id, local id)`; None if not a local id.

    Raises LookupError when the addition does not exist (or was undone) or the chat has no rows.
    """

    if not str(anchor_id or "").startswith(f"{LOCAL_STEM}:"):
        return None
    _stem, _table, op_id = parse_message_id(anchor_id)
    op = get_op(account_dir, op_id)
    if not op or op["kind"] != "add" or op["undone_at"] is not None or op["username"] != username:
        raise LookupError("local message not found")
    create_time = int(op["payload"].get("createTime") or 0)
    seq = create_time * 1000 + ADDED_SORT_OFFSET
    table = chat_table(username)
    before: Optional[tuple[tuple[int, int, int], str]] = None
    after: Optional[tuple[tuple[int, int, int], str]] = None
    for path in db_paths:
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.Error:
            continue
        try:
            actual = next((str(n) for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                           if str(n).lower() == table.lower()), None)
            if not actual:
                continue
            q = '"' + actual.replace('"', '""') + '"'
            hit = conn.execute(
                f"SELECT create_time, COALESCE(sort_seq, 0), local_id FROM {q} WHERE create_time < ? "
                "OR (create_time = ? AND COALESCE(sort_seq, 0) <= ?) "
                "ORDER BY create_time DESC, COALESCE(sort_seq, 0) DESC, local_id DESC LIMIT 1",
                (create_time, create_time, seq),
            ).fetchone()
            if hit and (before is None or tuple(hit) > before[0]):
                before = (tuple(int(x or 0) for x in hit), f"{path.stem}:{actual}:{int(hit[2])}")
            hit = conn.execute(
                f"SELECT create_time, COALESCE(sort_seq, 0), local_id FROM {q} WHERE create_time > ? "
                "OR (create_time = ? AND COALESCE(sort_seq, 0) > ?) "
                "ORDER BY create_time ASC, COALESCE(sort_seq, 0) ASC, local_id ASC LIMIT 1",
                (create_time, create_time, seq),
            ).fetchone()
            if hit and (after is None or tuple(hit) < after[0]):
                after = (tuple(int(x or 0) for x in hit), f"{path.stem}:{actual}:{int(hit[2])}")
        except sqlite3.Error:
            continue
        finally:
            conn.close()
    neighbour = before or after
    if neighbour is None:
        raise LookupError("chat has no messages to anchor a local message")
    return neighbour[1], f"{LOCAL_STEM}:{op_id}"


def overlay_window(
    account_dir: Path,
    username: str,
    merged_asc: list[dict[str, Any]],
    anchor_id: str,
    *,
    fetched_before: int,
    fetched_after: int,
    local_anchor_id: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Oldest-first window rows with the overlay applied; returns `(rows, anchor id)`.

    Each shard was read `fetched_before` / `fetched_after` rows past the anchor,
    so that many rows on each side are complete; the result is trimmed to that
    complete span (the caller then slices its requested before/after).
    """

    overlay = ChatOverlay.load(account_dir, username)
    if overlay is None:
        return merged_asc, anchor_id
    idx = next((i for i, m in enumerate(merged_asc) if str(m.get("id") or "") == anchor_id), -1)
    if idx < 0:
        return merged_asc, anchor_id
    lo = window_key(merged_asc[idx - fetched_before]) if idx > fetched_before else None
    hi = window_key(merged_asc[idx + fetched_after]) if len(merged_asc) - idx - 1 > fetched_after else None
    states = overlay.states_for(merged_asc)
    out: list[dict[str, Any]] = []
    for item in merged_asc:
        state = states.get(id(item))
        if state is not None and state.hide is not None:
            if str(item.get("id") or "") != anchor_id or local_anchor_id:
                continue
            seal_hidden_anchor(item, state.hide)
            state.hide = None
            state.edit = state.note = None  # nothing of a hidden message is shown, local edits included
        if state is not None:
            apply_state(item, state)
        out.append(item)
    for item in overlay.addition_items():
        key = window_key(item)
        if (lo is None or key >= lo) and (hi is None or key <= hi):
            out.append(item)
    out.sort(key=window_key)
    out = [m for m in out if (lo is None or window_key(m) >= lo) and (hi is None or window_key(m) <= hi)]
    return out, (local_anchor_id or anchor_id)


# -- /api/chat/search -------------------------------------------------------------------------
def _haystack(item: dict[str, Any]) -> str:
    return "\n".join(str(item.get(k) or "") for k in ("content", "title", "url", "quoteTitle", "quoteContent", "amount")
                     if str(item.get(k) or "").strip())


def overlay_search(
    account_dir: Path,
    response: dict[str, Any],
    *,
    q: str,
    username: Optional[str],
    sender: Optional[str],
    session_type: Optional[str],
    start_time: Optional[int],
    end_time: Optional[int],
    render_types: Optional[str],
    offset: int,
    base_url: str = "",
) -> dict[str, Any]:
    from ..chat_helpers import _load_contact_rows, _make_search_tokens, _make_snippet, _match_tokens, _pick_display_name
    from .rows import read_row, render_rows

    if not isinstance(response, dict):
        return response
    succeeded = str(response.get("status") or "") == "success"
    if not succeeded and not response.get("hits"):
        return response
    tokens = _make_search_tokens(q)
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hit in list(response.get("hits") or []):
        hid = str(hit.get("id") or "")
        if hid and hid in seen:
            continue
        seen.add(hid)
        hits.append(hit)

    by_chat: dict[str, list[dict[str, Any]]] = {}
    for hit in hits:
        by_chat.setdefault(str(hit.get("username") or username or ""), []).append(hit)
    for chat, chat_hits in by_chat.items():
        try:
            attach_revoked_originals(account_dir, chat, chat_hits, base_url=base_url)
        except Exception:
            pass

    ops = active_ops(account_dir)  # always: hidden hits are dropped whatever the query's tokens
    overlays: dict[str, ChatOverlay] = {}
    for op in ops:
        overlays.setdefault(op["username"], ChatOverlay(account_dir, op["username"], []))
    for chat in list(overlays):
        overlays[chat] = ChatOverlay(account_dir, chat, [op for op in ops if op["username"] == chat])

    kept: list[dict[str, Any]] = []
    for hit in hits:
        chat = str(hit.get("username") or username or "")
        overlay = overlays.get(chat)
        state = overlay.states_for([hit]).get(id(hit)) if overlay else None
        if state is not None and state.hide is not None:
            continue
        if state is not None and not tokens:
            state.edit = state.note = None  # as before this filter ran for every query: no tokens, no edit rewrites
        if state is not None:
            apply_state(hit, state)
        matches_now = _match_tokens(_haystack(hit), tokens)
        original = original_search_text(hit)
        if hit.get("revokedOriginal") and _match_tokens(original, tokens) and not matches_now:
            hit["snippet"] = _make_snippet(original, tokens)
            hit["matchedRevokedOriginal"] = True
        elif state is not None and state.edit is not None:
            if not matches_now:
                continue  # only the WeChat text matched; the fork shows the edited text
            hit["snippet"] = _make_snippet(str(hit.get("content") or ""), tokens)
        kept.append(hit)

    extras: list[dict[str, Any]] = []
    want_types = {t.strip() for t in str(render_types or "").split(",") if t.strip()}
    if succeeded and offset == 0 and tokens and overlays:
        for chat, overlay in overlays.items():
            if username and chat != username:
                continue
            if session_type == "group" and not chat.endswith("@chatroom"):
                continue
            if session_type == "single" and chat.endswith("@chatroom"):
                continue
            candidates = overlay.addition_items()
            edited_ids = {str(op["message_id"]) for ops_ in overlay.by_key.values() for op in ops_
                          if op["kind"] == "edit" and op["db_stem"] != LOCAL_STEM}
            rows = [r for r in (read_row(account_dir, mid) for mid in sorted(edited_ids)) if r is not None]
            rendered = render_rows(account_dir, chat, rows)
            states = overlay.states_for(rendered)
            for item in rendered:
                state = states.get(id(item))
                if state is None or state.edit is None or state.hide is not None:
                    continue
                apply_state(item, state)
                candidates.append(item)
            for item in candidates:
                if str(item.get("id")) in seen:
                    continue
                if want_types and str(item.get("renderType") or "") not in want_types:
                    continue
                if sender and str(item.get("senderUsername") or "") != sender:
                    continue
                ct = int(item.get("createTime") or 0)
                if (start_time is not None and ct < int(start_time)) or (end_time is not None and ct > int(end_time)):
                    continue
                if not _match_tokens(_haystack(item), tokens):
                    continue
                item["username"] = chat
                item["snippet"] = _make_snippet(str(item.get("content") or ""), tokens)
                extras.append(item)
    if extras:
        contact_rows = _load_contact_rows(Path(account_dir) / "contact.db",
                                          sorted({str(e["username"]) for e in extras} | {str(e.get("senderUsername") or "") for e in extras}))
        names = {str(h.get("username") or ""): str(h.get("conversationName") or "") for h in kept}
        for item in extras:
            chat = str(item["username"])
            item["conversationName"] = names.get(chat) or _pick_display_name(contact_rows.get(chat), chat)
            su = str(item.get("senderUsername") or "")
            if su:
                item["senderDisplayName"] = _pick_display_name(contact_rows.get(su), su)
        kept = sorted(kept + extras, key=sort_key, reverse=True)
    response["hits"] = kept
    response["localEditHits"] = len(extras)
    return response


# -- exports ------------------------------------------------------------------------------------
def export_rows(
    account_dir: Path,
    conv_username: str,
    rows: Iterable[Any],
    *,
    start_time: Optional[int],
    end_time: Optional[int],
    local_types: Optional[set[int]],
    row_factory: Callable[..., Any],
) -> Iterator[Any]:
    """Export rows with the overlay: hidden rows skipped, edits and notes tagged, additions merged in time order."""

    overlay = ChatOverlay.load(account_dir, conv_username)
    if overlay is None:
        yield from rows
        return
    adds: list[Any] = []
    if not local_types or 1 in {int(t) for t in local_types}:
        for item in sorted(overlay.addition_items(), key=sort_key):
            ct = int(item["createTime"])
            if (start_time is not None and ct < int(start_time)) or (end_time is not None and ct > int(end_time)):
                continue
            row = row_factory(
                db_stem=LOCAL_STEM, table_name="", local_id=int(item["localAdd"]["opId"]), server_id=0, local_type=1,
                sort_seq=int(item["sortSeq"]), create_time=ct, raw_text=str(item["content"]),
                sender_username=str(item["senderUsername"] or ""), is_sent=bool(item["isSent"]),
            )
            row._fork_local = {"add": item["localAdd"], "edit": item.get("localEdit"), "note": item.get("localNote")}
            adds.append(row)

    def key(r: Any) -> tuple[int, int, int]:
        return (int(r.create_time or 0), int(r.sort_seq or 0), int(r.local_id or 0))

    try:
        yield from _merge_export(account_dir, overlay, rows, adds, key)
    finally:
        close = getattr(rows, "close", None)
        if close is not None:
            close()  # release the shard connections of the wrapped row stream


def _merge_export(account_dir: Path, overlay: ChatOverlay, rows: Iterable[Any], adds: list[Any], key) -> Iterator[Any]:
    for row in rows:
        while adds and key(adds[0]) <= key(row):
            yield adds.pop(0)
        ops = overlay.by_key.get((base_stem(row.db_stem), str(row.table_name).lower(), int(row.local_id)))
        if ops:
            # The exported text was read by the export, not by this check: an active hide always applies
            # (`ChatOverlay.states_for`), and an unreadable row applies no edit or note.
            if any(op["kind"] == "hide" for op in ops):
                continue
            try:
                current = _read_from(Path(account_dir) / f"{row.db_stem}.db", row.table_name, int(row.local_id),
                                     Path(account_dir), strict=True)
            except RowUnreadable:
                yield row
                continue
            state = resolve_state(ops, current)
            if state.edit is not None or state.note is not None:
                row._fork_local = {
                    "edit": {"kind": "edit", "opId": int(state.edit["id"]), "editedAt": int(state.edit["created_at"]),
                             "content": str(state.edit["payload"].get("content") or "")} if state.edit else None,
                    "note": {"opId": int(state.note["id"]), "text": str(state.note["payload"].get("note") or ""),
                             "notedAt": int(state.note["created_at"])} if state.note else None,
                }
        yield row
    yield from adds


def annotate_export(row: Any, message: dict[str, Any]) -> dict[str, Any]:
    """Mark an exported message that carries a local edit (exports never include the replaced text)."""

    tag = getattr(row, "_fork_local", None)
    if not tag:
        return message
    if tag.get("add"):
        message["id"] = f"{LOCAL_STEM}:{int(tag['add']['opId'])}"
        message["localId"] = 0
        message["localOnly"] = True
        message["localAdd"] = dict(tag["add"])
    edit = tag.get("edit")
    if edit:
        if "content" in edit:
            message["content"] = edit["content"]
        message["localEdit"] = {"kind": "edit", "editedAt": int(edit.get("editedAt") or 0)}
    if tag.get("note"):
        message["localNote"] = {"text": str(tag["note"].get("text") or ""), "notedAt": int(tag["note"].get("notedAt") or 0)}
    return message


def export_marker_text(message: dict[str, Any], content: str) -> str:
    """Plain-text marker for TXT / Excel exports."""

    if message.get("localOnly"):
        content = f"[本地补录·非微信消息] {content}"
    elif message.get("localEdit"):
        content = f"{content} [已编辑·仅本应用]"
    note = (message.get("localNote") or {}).get("text") if isinstance(message.get("localNote"), dict) else ""
    if note:
        content = f"{content} [备注：{note}]"
    return content


def export_marker_html(message: dict[str, Any]) -> str:
    import html

    parts = []
    if message.get("localOnly"):
        parts.append("本地补录·非微信消息")
    elif message.get("localEdit"):
        parts.append("已编辑·仅本应用")
    note = (message.get("localNote") or {}).get("text") if isinstance(message.get("localNote"), dict) else ""
    if note:
        parts.append(f"备注：{note}")
    if not parts:
        return ""
    return f'                  <div class="text-[11px] text-[#9e9e9e] mt-1">{html.escape(" · ".join(parts))}</div>\n'


def export_summary(account_dir: Path, usernames: Iterable[str], start_time: Optional[int], end_time: Optional[int]) -> dict[str, int]:
    """How many exported messages carry an active local edit (applied ones only)."""

    wanted = {str(u) for u in usernames}
    counts = {"messages": 0, "edited": 0, "hidden": 0, "noted": 0, "added": 0, "conflicts": 0}
    ops = [op for op in active_ops(account_dir) if op["username"] in wanted]
    if not ops:
        return counts
    by_target: dict[tuple[str, tuple[str, str, int]], list[dict[str, Any]]] = {}
    for op in ops:
        by_target.setdefault((op["username"], target_key(op)), []).append(op)
    for (_chat, key), target_ops in by_target.items():
        if key[0] == LOCAL_STEM:
            add = next((o for o in target_ops if o["kind"] == "add"), None)
            if add is None:
                continue
            ct = int(add["payload"].get("createTime") or 0)
            if (start_time and ct < int(start_time)) or (end_time and ct > int(end_time)):
                continue
            counts["added"] += 1
            counts["messages"] += 1
            continue
        row = None
        for candidate in (f"{key[0]}.db", f"{key[0]}_fork_archive.db"):
            row = _read_from(Path(account_dir) / candidate, key[1], key[2], Path(account_dir))
            if row is not None and op_conflict(target_ops[0], row) is None:
                break
        state = resolve_state(target_ops, row)
        ct = row.create_time if row is not None else int(target_ops[0]["create_time"] or 0)
        if (start_time and ct < int(start_time)) or (end_time and ct > int(end_time)):
            continue
        if state.empty or (not (state.hide or state.edit or state.note)):
            counts["conflicts"] += 1 if state.conflicts else 0
            continue
        counts["messages"] += 1
        counts["hidden"] += 1 if state.hide else 0
        counts["edited"] += 1 if (state.edit and not state.hide) else 0
        counts["noted"] += 1 if (state.note and not state.hide) else 0
    return counts


def export_warning(existing: str, summary: dict[str, int]) -> str:
    if not summary.get("messages"):
        return existing
    parts = [f"{label} {summary[key]} 条" for key, label in
             (("edited", "已编辑"), ("hidden", "已隐藏"), ("added", "本地补录"), ("noted", "带备注")) if summary.get(key)]
    note = f"本次导出含 {summary['messages']} 条本地修改（仅本应用，不是微信里的原样）：{'，'.join(parts)}。"
    return f"{existing} {note}".strip() if existing else note


__all__ = [
    "ChatOverlay", "TargetState", "addition_item", "annotate_export", "apply_state", "export_marker_html",
    "export_marker_text", "export_rows", "export_summary", "export_warning", "extra_scan", "finish_page",
    "local_anchor", "op_conflict", "overlay_list", "overlay_search", "overlay_session_previews", "overlay_window",
    "resolve_state", "sort_key",
]
