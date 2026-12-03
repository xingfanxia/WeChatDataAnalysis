"""Calls, revoke notices, group speakers, group announcements and Moments interactions.

Calls and revokes come from the index (`call_event`, `revoke_event`). Speakers
come from the index for all time, or from a direct read-only scan of the
group's own message tables when a time range is given. Announcements and
Moments notifications are read from `contact.db` / `sns.db` on request.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional

from ..standalone_sync.archive import ARCHIVE_SUFFIX
from ..chat_helpers import _decode_sqlite_text, _load_contact_rows, _load_group_nickname_map_from_contact_db, _pick_display_name
from .scan import CALL_STATUSES, SourceDb, connect_readonly
from .snapshot import self_username_for

LIKE, COMMENT = 1, 2


def names_for(conn: sqlite3.Connection, account_dir: Path, usernames: list[str]) -> dict[str, str]:
    """Display names from the snapshot, then contact.db (contact + stranger)."""

    wanted = [u for u in dict.fromkeys(usernames) if u]
    out: dict[str, str] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        rows = conn.execute(
            f"SELECT username, display_name FROM contact_state WHERE username IN ({','.join('?' * len(chunk))})", chunk
        ).fetchall()
        out.update({str(r[0]): str(r[1]) for r in rows if r[1]})
    missing = [u for u in wanted if u not in out]
    if missing:
        try:
            rows = _load_contact_rows(Path(account_dir) / "contact.db", missing)
        except Exception:
            rows = {}
        for username, row in rows.items():
            name = _pick_display_name(row, username)
            if name:
                out[username] = name
    return out


def _chat_scope(usernames: Optional[list[str]], where: list[str], params: list[Any]) -> None:
    if usernames is not None:
        where.append(f"s.username IN ({','.join('?' * len(usernames))})" if usernames else "0")
        params.extend(usernames)


def _name_scope(q: str, where: list[str], params: list[Any]) -> None:
    text = str(q or "").strip().lower()
    if not text:
        return
    where.append(
        "s.username IN (SELECT username FROM contact_state WHERE lower(display_name) LIKE ? OR lower(remark) LIKE ? "
        "OR lower(nickname) LIKE ? OR lower(alias) LIKE ? OR pinyin LIKE ? OR lower(username) LIKE ?)"
    )
    params.extend([f"%{text}%"] * 6)


def _exclude(exclude: Optional[Iterable[tuple[str, str, int]]], where: list[str], params: list[Any]) -> None:
    """Leave out events of messages hidden in this app (`local_edits.HiddenIndex.rows`: base stem, table lower,
    local id) before counting and paging, so offsets, totals and exports all see the same visible rows."""

    keys = sorted(set(exclude or ()))
    if not keys:
        return
    values = []
    for stem, table, local_id in keys:
        for db in (stem, stem + ARCHIVE_SUFFIX):  # an archived copy keeps its row's identity
            values.append("(?, ?, ?)")
            params.extend([db, table, int(local_id)])
    where.append(f"(s.db, lower(s.tbl), e.local_id) NOT IN (VALUES {', '.join(values)})")


def _time(column: str, since: Optional[int], until: Optional[int], where: list[str], params: list[Any]) -> None:
    if since is not None:
        where.append(f"{column} >= ?")
        params.append(int(since))
    if until is not None:
        where.append(f"{column} <= ?")
        params.append(int(until))


def list_calls(
    conn: sqlite3.Connection,
    account_dir: Path,
    *,
    usernames: Optional[list[str]] = None,
    since: Optional[int] = None,
    until: Optional[int] = None,
    status: str = "",
    media: str = "",
    direction: str = "",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    exclude: Optional[Iterable[tuple[str, str, int]]] = None,
) -> dict[str, Any]:
    where, params = ["1"], []
    _chat_scope(usernames, where, params)
    _name_scope(q, where, params)
    _time("e.ts", since, until, where, params)
    base_where, base_params = list(where), list(params)  # the summary: all calls, hidden ones included
    _exclude(exclude, where, params)
    if status in CALL_STATUSES:
        where.append("e.status = ?")
        params.append(status)
    if media in {"voice", "video"}:
        where.append("e.media = ?")
        params.append(media)
    if direction in {"in", "out"}:
        where.append("e.outgoing = ?")
        params.append(1 if direction == "out" else 0)
    sql_from = f"FROM call_event e JOIN shard s ON s.sid = e.sid WHERE {' AND '.join(where)}"
    total = int(conn.execute(f"SELECT count(*) {sql_from}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT s.username, s.db, s.tbl, e.local_id, e.ts, e.outgoing, e.media, e.status, e.duration {sql_from} "
        "ORDER BY e.ts DESC, e.local_id DESC LIMIT ? OFFSET ?",
        [*params, int(limit), int(offset)],
    ).fetchall()
    scope = f"FROM call_event e JOIN shard s ON s.sid = e.sid WHERE {' AND '.join(base_where)}"
    by_status = {str(k): int(n) for k, n in conn.execute(f"SELECT e.status, count(*) {scope} GROUP BY e.status", base_params)}
    by_media = {str(k): int(n) for k, n in conn.execute(f"SELECT e.media, count(*) {scope} GROUP BY e.media", base_params)}
    agg = conn.execute(f"SELECT count(*), COALESCE(SUM(e.duration), 0), COALESCE(SUM(e.outgoing), 0) {scope}", base_params).fetchone()
    top = conn.execute(
        f"SELECT s.username, count(*) AS n, COALESCE(SUM(e.duration), 0) AS secs, MAX(e.ts) {scope} "
        "GROUP BY s.username ORDER BY n DESC, secs DESC LIMIT 10",
        base_params,
    ).fetchall()
    names = names_for(conn, account_dir, [r[0] for r in rows] + [r[0] for r in top])
    return {
        "total": total,
        "summary": {
            "calls": int(agg[0]),
            "outgoing": int(agg[2]),
            "incoming": int(agg[0]) - int(agg[2]),
            "durationSeconds": int(agg[1]),
            "byStatus": by_status,
            "byMedia": by_media,
            "topContacts": [
                {"username": r[0], "name": names.get(r[0], r[0]), "calls": int(r[1]), "durationSeconds": int(r[2]), "lastTs": r[3]}
                for r in top
            ],
        },
        "items": [
            {
                "username": r["username"],
                "name": names.get(r["username"], r["username"]),
                "messageId": f"{r['db']}:{r['tbl']}:{r['local_id']}",
                "ts": r["ts"],
                "direction": "out" if r["outgoing"] else "in",
                "media": r["media"],
                "status": r["status"],
                "durationSeconds": r["duration"],
            }
            for r in rows
        ],
    }


def list_revokes(
    conn: sqlite3.Connection,
    account_dir: Path,
    *,
    usernames: Optional[list[str]] = None,
    since: Optional[int] = None,
    until: Optional[int] = None,
    by: str = "all",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    exclude: Optional[Iterable[tuple[str, str, int]]] = None,
) -> dict[str, Any]:
    where, params = ["1"], []
    _chat_scope(usernames, where, params)
    _name_scope(q, where, params)
    _time("e.ts", since, until, where, params)
    base_where, base_params = list(where), list(params)  # the summary: all notices, hidden ones included
    _exclude(exclude, where, params)
    if by in {"me", "others"}:
        where.append("e.by_me = ?")
        params.append(1 if by == "me" else 0)
    sql_from = f"FROM revoke_event e JOIN shard s ON s.sid = e.sid WHERE {' AND '.join(where)}"
    total = int(conn.execute(f"SELECT count(*) {sql_from}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT s.username, s.db, s.tbl, e.local_id, e.ts, e.by_me, e.actor {sql_from} ORDER BY e.ts DESC, e.local_id DESC LIMIT ? OFFSET ?",
        [*params, int(limit), int(offset)],
    ).fetchall()
    scope = f"FROM revoke_event e JOIN shard s ON s.sid = e.sid WHERE {' AND '.join(base_where)}"
    agg = conn.execute(f"SELECT count(*), COALESCE(SUM(e.by_me), 0) {scope}", base_params).fetchone()
    top = conn.execute(
        f"SELECT s.username, count(*) AS n, SUM(e.by_me) {scope} GROUP BY s.username ORDER BY n DESC LIMIT 10", base_params
    ).fetchall()
    names = names_for(conn, account_dir, [r[0] for r in rows] + [r[0] for r in top])
    return {
        "total": total,
        "summary": {
            "revokes": int(agg[0]),
            "byMe": int(agg[1]),
            "byOthers": int(agg[0]) - int(agg[1]),
            "topChats": [{"username": r[0], "name": names.get(r[0], r[0]), "revokes": int(r[1]), "byMe": int(r[2] or 0)} for r in top],
        },
        "items": [
            {
                "username": r["username"],
                "name": names.get(r["username"], r["username"]),
                "messageId": f"{r['db']}:{r['tbl']}:{r['local_id']}",
                "ts": r["ts"],
                "byMe": bool(r["by_me"]),
                "actor": r["actor"] if not r["by_me"] else "",
            }
            for r in rows
        ],
    }


def group_speakers(
    conn: sqlite3.Connection,
    account_dir: Path,
    group: str,
    *,
    since: Optional[int] = None,
    until: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
    include_silent: bool = False,
) -> dict[str, Any]:
    shards = conn.execute("SELECT sid, db, tbl FROM shard WHERE username = ?", (group,)).fetchall()
    counts: dict[str, list[int]] = {}

    def merge(sender: str, n: int, first: Optional[int], last: Optional[int]) -> None:
        cur = counts.setdefault(sender, [0, 0, 0])
        cur[0] += int(n or 0)
        if first and (not cur[1] or first < cur[1]):
            cur[1] = int(first)
        cur[2] = max(cur[2], int(last or 0))

    if since is None and until is None:
        sids = [r["sid"] for r in shards]
        if sids:
            for sender, n, first, last in conn.execute(
                f"SELECT sender, SUM(n), MIN(NULLIF(first_ts, 0)), MAX(last_ts) FROM agg_sender WHERE sid IN ({','.join('?' * len(sids))}) GROUP BY sender",
                sids,
            ):
                merge(str(sender), n, first, last)
    else:
        by_db: dict[str, list[str]] = {}
        for r in shards:
            by_db.setdefault(r["db"], []).append(r["tbl"])
        for stem, tables in by_db.items():
            path = Path(account_dir) / f"{stem}.db"
            if not path.is_file():
                continue
            src = SourceDb(path, account_dir)
            try:
                for table in tables:
                    for sender, (n, first, last) in src.senders_in_range(table, since, until).items():
                        merge(sender, n, first, last)
            finally:
                src.close()

    self_name = self_username_for(account_dir)
    members = group_member_usernames(account_dir, group)
    if include_silent:
        for member in members:
            counts.setdefault(member, [0, 0, 0])
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1][0], -kv[1][2], kv[0]))
    page = ordered[offset : offset + limit]
    senders = [u for u, _ in page if u]
    nick = _load_group_nickname_map_from_contact_db(Path(account_dir) / "contact.db", group, senders) if senders else {}
    names = names_for(conn, account_dir, [u for u in senders if u not in nick])
    total_messages = sum(v[0] for v in counts.values())
    member_set = set(members)
    spoke = {u for u, v in counts.items() if v[0] > 0}
    return {
        "group": group,
        "messages": total_messages,
        "speakers": len(spoke),
        "members": len(members),
        "silentMembers": len(member_set - spoke),
        "total": len(ordered),
        "items": [
            {
                "rank": offset + i + 1,
                "username": u,
                "name": "我" if u == self_name else (nick.get(u) or names.get(u) or (u or "未知发送人")),
                "isMe": u == self_name,
                "isMember": u in member_set if u else None,
                "messages": v[0],
                "share": round(v[0] / total_messages, 4) if total_messages else 0.0,
                "firstTs": v[1] or None,
                "lastTs": v[2] or None,
            }
            for i, (u, v) in enumerate(page)
        ],
    }


def group_member_usernames(account_dir: Path, group: str) -> list[str]:
    path = Path(account_dir) / "contact.db"
    if not path.is_file():
        return []
    conn = connect_readonly(path)
    try:
        rows = conn.execute(
            "SELECT n.username FROM chat_room cr JOIN chatroom_member cm ON cm.room_id = cr.id JOIN name2id n ON n.rowid = cm.member_id "
            "WHERE cr.username = ?",
            (group,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [_decode_sqlite_text(r[0]) for r in rows if r and r[0]]


def group_announcement(conn: sqlite3.Connection, account_dir: Path, group: str) -> dict[str, Any]:
    path = Path(account_dir) / "contact.db"
    out = {"group": group, "announcement": "", "editor": "", "editorName": "", "publishedAt": None}
    if not path.is_file():
        return out
    src = connect_readonly(path)
    try:
        row = src.execute(
            "SELECT announcement_, announcement_editor_, announcement_publish_time_ FROM chat_room_info_detail WHERE username_ = ?",
            (group,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        src.close()
    if row:
        editor = _decode_sqlite_text(row[1]).strip()
        out.update(
            announcement=_decode_sqlite_text(row[0]).strip(),
            editor=editor,
            editorName=names_for(conn, account_dir, [editor]).get(editor, editor) if editor else "",
            publishedAt=int(row[2]) if row[2] else None,
        )
    return out


def moments_interactions(
    conn: sqlite3.Connection,
    account_dir: Path,
    *,
    mode: str = "people",
    kind: str = "all",
    scope: str = "mine",
    since: Optional[int] = None,
    until: Optional[int] = None,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Likes and comments from Moments notifications (`SnsMessage_tmp3`).

    scope `mine`: on posts the local timeline shows as mine; `others`: on other
    people's posts (replies to my comments etc.); `all`: every notification,
    including posts no longer in the local timeline cache (owner unknown).
    """

    path = Path(account_dir) / "sns.db"
    empty = {"total": 0, "summary": {"likes": 0, "comments": 0, "people": 0, "myPosts": 0}, "items": [], "available": path.is_file()}
    if not path.is_file():
        return empty
    me = self_username_for(account_dir)
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    src.row_factory = sqlite3.Row
    try:
        where, params = ["COALESCE(m.del_status, 0) <> 1", "m.from_username <> ?"], [me]
        if kind == "like":
            where.append(f"m.type = {LIKE}")
        elif kind == "comment":
            where.append(f"m.type = {COMMENT}")
        else:
            where.append(f"m.type IN ({LIKE}, {COMMENT})")
        if scope == "mine":
            where.append("t.user_name = ?")
            params.append(me)
        elif scope == "others":
            where.append("t.user_name IS NOT NULL AND t.user_name <> ?")
            params.append(me)
        _time("m.create_time", since, until, where, params)
        text = str(q or "").strip().lower()
        if text:
            where.append("(lower(m.from_nickname) LIKE ? OR lower(m.from_username) LIKE ? OR lower(m.content) LIKE ?)")
            params.extend([f"%{text}%"] * 3)
        base = f"FROM SnsMessage_tmp3 m LEFT JOIN SnsTimeLine t ON t.tid = m.feed_id WHERE {' AND '.join(where)}"
        agg = src.execute(
            f"SELECT SUM(m.type = {LIKE}), SUM(m.type = {COMMENT}), COUNT(DISTINCT m.from_username) {base}", params
        ).fetchone()
        my_posts_sql = "SELECT count(*) FROM SnsTimeLine WHERE user_name = ?"
        my_posts = int(src.execute(my_posts_sql, (me,)).fetchone()[0])
        summary = {"likes": int(agg[0] or 0), "comments": int(agg[1] or 0), "people": int(agg[2] or 0), "myPosts": my_posts}
        if mode == "recent":
            total = int(src.execute(f"SELECT count(*) {base}", params).fetchone()[0])
            rows = src.execute(
                f"SELECT m.create_time, m.type, m.feed_id, m.from_username, m.from_nickname, m.content, t.user_name AS owner {base} "
                "ORDER BY m.create_time DESC, m.local_id DESC LIMIT ? OFFSET ?",
                [*params, int(limit), int(offset)],
            ).fetchall()
            names = names_for(conn, account_dir, [r["from_username"] for r in rows])
            items = [
                {
                    "ts": r["create_time"],
                    "kind": "like" if r["type"] == LIKE else "comment",
                    "username": r["from_username"],
                    "name": names.get(r["from_username"]) or r["from_nickname"] or r["from_username"],
                    "comment": (r["content"] or "") if r["type"] == COMMENT else "",
                    "postId": str(r["feed_id"]),
                    "onMyPost": None if r["owner"] is None else r["owner"] == me,
                }
                for r in rows
            ]
        else:
            total = int(agg[2] or 0)
            rows = src.execute(
                f"SELECT m.from_username, MAX(m.from_nickname) AS nick, SUM(m.type = {LIKE}) AS likes, SUM(m.type = {COMMENT}) AS comments, "
                f"COUNT(DISTINCT m.feed_id) AS posts, MAX(m.create_time) AS last_ts, MIN(m.create_time) AS first_ts {base} "
                "GROUP BY m.from_username ORDER BY (likes + comments) DESC, last_ts DESC LIMIT ? OFFSET ?",
                [*params, int(limit), int(offset)],
            ).fetchall()
            names = names_for(conn, account_dir, [r["from_username"] for r in rows])
            items = [
                {
                    "username": r["from_username"],
                    "name": names.get(r["from_username"]) or r["nick"] or r["from_username"],
                    "likes": int(r["likes"] or 0),
                    "comments": int(r["comments"] or 0),
                    "posts": int(r["posts"] or 0),
                    "firstTs": r["first_ts"],
                    "lastTs": r["last_ts"],
                }
                for r in rows
            ]
    except sqlite3.Error as exc:
        return {**empty, "error": f"sns.db: {exc}"}
    finally:
        src.close()
    return {"total": total, "summary": summary, "items": items, "available": True}
