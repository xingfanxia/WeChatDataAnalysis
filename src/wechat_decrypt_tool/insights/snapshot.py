"""Contact-list snapshots and the change log derived from them.

Each refresh (when `contact.db` changed) records the current contact list —
the same list `/api/chat/contacts` shows, built by the same upstream code —
plus a few facts upstream does not expose: label ids (contact `extra_buffer`
field 30), groups in common, and per-group member count / whether I am still
a member. Comparing with the previous snapshot yields `contact_change` rows:

- `appeared`: a username now in the list that was not in the last snapshot.
- `disappeared`: a username in the last snapshot that is not in the list now.
  WeChat removes a row for several reasons (deleted friend, account
  cancelled, local cache trimmed), so this is a hint, never proof.
- `type`: e.g. friend -> former_friend (WeChat's own "no longer a friend" flag).
- `renamed` (field remark/nickname/alias), `labels`, `membership` (group).

The first snapshot of an index is a baseline: it records state, no changes.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from ..chat_helpers import _decode_sqlite_text
from .scan import connect_readonly

LABEL_FIELD = 30
TRACKED_FIELDS = ("remark", "nickname", "alias")


def contact_db_signature(account_dir: Path) -> str:
    try:
        st = (Path(account_dir) / "contact.db").stat()
    except OSError:
        return ""
    return f"{st.st_size}:{st.st_mtime_ns}"


def _varint(raw: bytes, pos: int) -> tuple[Optional[int], int]:
    value = shift = 0
    while pos < len(raw):
        byte = raw[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            break
    return None, len(raw)


def parse_label_ids(extra_buffer: Any) -> list[int]:
    """Label ids stored in a contact's extra_buffer (protobuf field 30, e.g. "1,3")."""

    if isinstance(extra_buffer, memoryview):
        raw = extra_buffer.tobytes()
    elif isinstance(extra_buffer, (bytes, bytearray)):
        raw = bytes(extra_buffer)
    else:
        return []
    pos = 0
    while pos < len(raw):
        tag, pos = _varint(raw, pos)
        if tag is None:
            break
        field_no, wire = tag >> 3, tag & 7
        if wire == 0:
            _, pos = _varint(raw, pos)
        elif wire == 2:
            size, pos = _varint(raw, pos)
            if size is None or pos + size > len(raw):
                break
            chunk = raw[pos : pos + size]
            pos += size
            if field_no == LABEL_FIELD:
                text = chunk.decode("utf-8", errors="ignore")
                return sorted({int(p) for p in re.split(r"[,;\s]+", text) if p.isdigit()})
        elif wire == 1:
            pos += 8
        elif wire == 5:
            pos += 4
        else:
            break
    return []


def encode_labels(ids: list[int]) -> str:
    return "," + ",".join(str(i) for i in ids) + "," if ids else ""


def decode_labels(value: str) -> list[int]:
    return [int(p) for p in str(value or "").split(",") if p.isdigit()]


def _read_contact_facts(account_dir: Path, self_username: str) -> dict[str, Any]:
    out: dict[str, Any] = {"labels": {}, "label_names": [], "common": {}, "members": {}, "in_group": {}, "owner": {}}
    path = Path(account_dir) / "contact.db"
    if not path.is_file():
        return out
    conn = connect_readonly(path)
    try:
        for username, buf in conn.execute("SELECT username, extra_buffer FROM contact"):
            ids = parse_label_ids(buf)
            if ids:
                out["labels"][_decode_sqlite_text(username)] = ids
        try:
            out["label_names"] = [
                (int(r[0]), _decode_sqlite_text(r[1]), int(r[2] or 0))
                for r in conn.execute("SELECT label_id_, label_name_, sort_order_ FROM contact_label")
            ]
        except sqlite3.Error:
            pass
        try:
            self_row = conn.execute("SELECT rowid FROM name2id WHERE username = ?", (self_username,)).fetchone()
            my_id = int(self_row[0]) if self_row else None
            rooms_with_me: set[int] = set()
            if my_id is not None:
                rooms_with_me = {int(r[0]) for r in conn.execute("SELECT room_id FROM chatroom_member WHERE member_id = ?", (my_id,))}
            for room_id, username, owner, members in conn.execute(
                "SELECT cr.id, cr.username, cr.owner, (SELECT count(*) FROM chatroom_member cm WHERE cm.room_id = cr.id) FROM chat_room cr"
            ):
                name = _decode_sqlite_text(username)
                out["members"][name] = int(members or 0)
                out["in_group"][name] = 1 if int(room_id) in rooms_with_me else 0
                out["owner"][name] = 1 if self_username and _decode_sqlite_text(owner) == self_username else 0
            if rooms_with_me:
                marks = ",".join("?" * len(rooms_with_me))
                for username, n in conn.execute(
                    f"SELECT n.username, count(DISTINCT cm.room_id) FROM chatroom_member cm JOIN name2id n ON n.rowid = cm.member_id "
                    f"WHERE cm.room_id IN ({marks}) GROUP BY cm.member_id",
                    tuple(rooms_with_me),
                ):
                    out["common"][_decode_sqlite_text(username)] = int(n or 0)
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    return out


def collect_state(account_dir: Path, self_username: str) -> tuple[dict[str, dict[str, Any]], list[tuple[int, str, int]]]:
    """Current contact list as {username: state} and the label list [(id, name, sort)]."""

    from ..routers.chat_contacts import _collect_contacts_for_account

    contacts = _collect_contacts_for_account(
        account_dir=Path(account_dir),
        base_url="",
        keyword=None,
        include_friends=True,
        include_groups=True,
        include_officials=True,
        include_enterprise_friends=True,
        include_enterprise_groups=True,
        include_official_subscriptions=True,
        include_official_services=True,
        include_former_friends=True,
        include_blocked=True,
        source="decrypted",
    )
    facts = _read_contact_facts(account_dir, self_username)
    state: dict[str, dict[str, Any]] = {}
    for item in contacts:
        username = str(item.get("username") or "").strip()
        if not username or username == self_username:
            continue
        is_group = username.endswith("@chatroom")
        state[username] = {
            "type": str(item.get("type") or ""),
            "display_name": str(item.get("displayName") or username),
            "remark": str(item.get("remark") or ""),
            "nickname": str(item.get("nickname") or ""),
            "alias": str(item.get("alias") or ""),
            "pinyin": f"{item.get('pinyinKey') or ''} {item.get('pinyinInitial') or ''}".strip(),
            "labels": encode_labels(facts["labels"].get(username, [])),
            "source_scene": item.get("sourceScene"),
            "source": str(item.get("source") or ""),
            "add_time": item.get("addTime"),
            "gender": int(item.get("gender") or 0),
            "region": str(item.get("region") or ""),
            "common_groups": 0 if is_group else int(facts["common"].get(username, 0)),
            "member_count": facts["members"].get(username) if is_group else None,
            "in_group": facts["in_group"].get(username) if is_group else None,
            "is_owner": facts["owner"].get(username) if is_group else None,
        }
    return state, facts["label_names"]


def diff_states(old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """Changes between two snapshots. `old` holds only usernames present last time."""

    changes: list[dict[str, str]] = []
    for username in sorted(set(new) - set(old)):
        changes.append({"username": username, "change": "appeared", "field": "type", "old": "", "new": new[username]["type"]})
    for username in sorted(set(old) - set(new)):
        changes.append({"username": username, "change": "disappeared", "field": "type", "old": old[username]["type"], "new": ""})
    for username in sorted(set(old) & set(new)):
        before, after = old[username], new[username]
        if before.get("type") != after.get("type"):
            changes.append({"username": username, "change": "type", "field": "type", "old": str(before.get("type") or ""), "new": str(after.get("type") or "")})
        for key in TRACKED_FIELDS:
            if str(before.get(key) or "") != str(after.get(key) or ""):
                changes.append({"username": username, "change": "renamed", "field": key, "old": str(before.get(key) or ""), "new": str(after.get(key) or "")})
        if str(before.get("labels") or "") != str(after.get("labels") or ""):
            changes.append({"username": username, "change": "labels", "field": "labels", "old": str(before.get("labels") or ""), "new": str(after.get("labels") or "")})
        if before.get("in_group") is not None and after.get("in_group") is not None and int(before["in_group"]) != int(after["in_group"]):
            changes.append({"username": username, "change": "membership", "field": "in_group", "old": str(before["in_group"]), "new": str(after["in_group"])})
    return changes


_STATE_COLUMNS = (
    "type", "display_name", "remark", "nickname", "alias", "pinyin", "labels", "source_scene", "source", "add_time",
    "gender", "region", "common_groups", "member_count", "in_group", "is_owner",
)


def apply_snapshot(
    conn: sqlite3.Connection,
    new: dict[str, dict[str, Any]],
    labels: list[tuple[int, str, int]],
    *,
    now: Optional[int] = None,
) -> dict[str, int]:
    """Store `new` as the current state and log changes. Caller commits."""

    now = int(now or time.time())
    baseline = conn.execute("SELECT count(*) FROM snapshot_run").fetchone()[0] == 0
    cols = ", ".join(_STATE_COLUMNS)
    old: dict[str, dict[str, Any]] = {}
    for row in conn.execute(f"SELECT username, {cols} FROM contact_state WHERE present = 1"):
        old[row[0]] = dict(zip(_STATE_COLUMNS, row[1:]))
    changes = [] if baseline else diff_states(old, new)
    run_id = conn.execute(
        "INSERT INTO snapshot_run(ts, total, appeared, disappeared, changed, baseline) VALUES(?, ?, ?, ?, ?, ?)",
        (
            now,
            len(new),
            sum(1 for c in changes if c["change"] == "appeared"),
            sum(1 for c in changes if c["change"] == "disappeared"),
            sum(1 for c in changes if c["change"] not in {"appeared", "disappeared"}),
            1 if baseline else 0,
        ),
    ).lastrowid
    conn.executemany(
        "INSERT INTO contact_change(run_id, ts, username, change, field, old, new) VALUES(?, ?, ?, ?, ?, ?, ?)",
        [(run_id, now, c["username"], c["change"], c["field"], c["old"], c["new"]) for c in changes],
    )
    placeholders = ", ".join("?" * len(_STATE_COLUMNS))
    updates = ", ".join(f"{c} = excluded.{c}" for c in _STATE_COLUMNS)
    conn.executemany(
        f"INSERT INTO contact_state(username, {cols}, present, first_seen, last_seen, missing_since) "
        f"VALUES(?, {placeholders}, 1, ?, ?, NULL) "
        f"ON CONFLICT(username) DO UPDATE SET {updates}, present = 1, last_seen = excluded.last_seen, missing_since = NULL",
        [(u, *[s.get(c) for c in _STATE_COLUMNS], now, now) for u, s in new.items()],
    )
    gone = [u for u in old if u not in new]
    conn.executemany("UPDATE contact_state SET present = 0, missing_since = ? WHERE username = ?", [(now, u) for u in gone])
    conn.execute("DELETE FROM label")
    conn.executemany("INSERT OR REPLACE INTO label(id, name, sort) VALUES(?, ?, ?)", labels)
    return {"run_id": int(run_id), "total": len(new), "changes": len(changes), "baseline": int(baseline)}


def self_username_for(account_dir: Path) -> str:
    from ..account_identity import resolve_account_self_username

    return str(resolve_account_self_username(Path(account_dir)) or Path(account_dir).name)
