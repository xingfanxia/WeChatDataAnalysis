"""Contact, group and ranking queries over the activity index.

All functions take an open index connection (`store.connect_reader`) and
plain values (epoch seconds, ints); parsing user input is the caller's job.
"Messages" means non-system rows; times are epoch seconds.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from .snapshot import decode_labels

FRIEND_TYPES = ("friend", "enterprise_friend")
GROUP_TYPES = ("group", "enterprise_group")
KIND_TYPES = {
    "friend": FRIEND_TYPES,
    "group": GROUP_TYPES,
    "former": ("former_friend",),
    "blocked": ("blocked",),
    "official": ("official",),
    "all": FRIEND_TYPES + GROUP_TYPES,
}
DEAD_GROUP_DAYS = 180
MAX_PAGE = 500
MAX_EXPORT_ROWS = 50_000

_PEOPLE_SELECT = """
SELECT c.username, c.type, c.display_name, c.remark, c.nickname, c.alias, c.labels, c.source_scene, c.source,
       c.add_time, c.gender, c.region, c.common_groups, c.member_count, c.in_group, c.is_owner,
       COALESCE(h.total, 0) AS total, COALESCE(h.sent, 0) AS sent, COALESCE(h.received, 0) AS received,
       h.first_ts, h.last_ts, h.last_sent_ts, h.last_recv_ts, COALESCE(h.active_days, 0) AS active_days,
       COALESCE(h.calls, 0) AS calls
FROM contact_state c LEFT JOIN chat h ON h.username = c.username
"""

_CONTACT_SORTS = {
    "last": "COALESCE(h.last_ts, 0)",
    "messages": "COALESCE(h.total, 0)",
    "sent": "COALESCE(h.sent, 0)",
    "received": "COALESCE(h.received, 0)",
    "first": "COALESCE(h.first_ts, 0)",
    "added": "COALESCE(c.add_time, 0)",
    "common": "c.common_groups",
    "days": "COALESCE(h.active_days, 0)",
    "calls": "COALESCE(h.calls, 0)",
    "name": "c.pinyin",
}
_GROUP_SORTS = {
    "members": "COALESCE(c.member_count, 0)",
    "messages": "COALESCE(h.total, 0)",
    "mine": "COALESCE(h.sent, 0)",
    "share": "CAST(COALESCE(h.sent, 0) AS REAL) / MAX(COALESCE(h.total, 0), 1)",
    "last": "COALESCE(h.last_ts, 0)",
    "last_mine": "COALESCE(h.last_sent_ts, 0)",
    "first": "COALESCE(h.first_ts, 0)",
    "name": "c.pinyin",
}


class IndexNotReady(Exception):
    pass


def day_int(ts: int) -> int:
    return int(time.strftime("%Y%m%d", time.localtime(int(ts))))


def label_names(conn: sqlite3.Connection) -> dict[int, str]:
    return {int(r[0]): str(r[1]) for r in conn.execute("SELECT id, name FROM label")}


def person_row(row: sqlite3.Row, labels: dict[int, str], now: int) -> dict[str, Any]:
    ids = decode_labels(row["labels"])
    last = row["last_ts"]
    return {
        "username": row["username"],
        "name": row["display_name"],
        "type": row["type"],
        "remark": row["remark"],
        "nickname": row["nickname"],
        "alias": row["alias"],
        "labels": [{"id": i, "name": labels.get(i, str(i))} for i in ids],
        "source": row["source"],
        "sourceScene": row["source_scene"],
        "addTime": row["add_time"],
        "gender": row["gender"],
        "region": row["region"],
        "commonGroups": row["common_groups"],
        "memberCount": row["member_count"],
        "inGroup": None if row["in_group"] is None else bool(row["in_group"]),
        "isOwner": None if row["is_owner"] is None else bool(row["is_owner"]),
        "total": row["total"],
        "sent": row["sent"],
        "received": row["received"],
        "firstTs": row["first_ts"],
        "lastTs": last,
        "lastSentTs": row["last_sent_ts"],
        "lastRecvTs": row["last_recv_ts"],
        "activeDays": row["active_days"],
        "calls": row["calls"],
        "daysSinceLast": (now - int(last)) // 86400 if last else None,
        "daysSinceMine": (now - int(row["last_sent_ts"])) // 86400 if row["last_sent_ts"] else None,
    }


def _in(column: str, values: Iterable[Any], where: list[str], params: list[Any]) -> None:
    values = list(values)
    where.append(f"{column} IN ({','.join('?' * len(values))})" if values else "0")
    params.extend(values)


def _name_filter(q: str, where: list[str], params: list[Any]) -> None:
    text = str(q or "").strip().lower()
    if not text:
        return
    like = f"%{text}%"
    where.append(
        "(lower(c.display_name) LIKE ? OR lower(c.remark) LIKE ? OR lower(c.nickname) LIKE ? "
        "OR lower(c.alias) LIKE ? OR lower(c.username) LIKE ? OR c.pinyin LIKE ?)"
    )
    params.extend([like] * 6)


def _range(column: str, lo: Optional[int], hi: Optional[int], where: list[str], params: list[Any]) -> None:
    if lo is not None:
        where.append(f"{column} >= ?")
        params.append(int(lo))
    if hi is not None:
        where.append(f"{column} <= ?")
        params.append(int(hi))


def _page(
    conn: sqlite3.Connection, where: list[str], params: list[Any], order_sql: str, limit: int, offset: int, now: int
) -> tuple[int, list[dict[str, Any]]]:
    clause = " WHERE " + " AND ".join(where) if where else ""
    total = int(conn.execute(f"SELECT count(*) FROM contact_state c LEFT JOIN chat h ON h.username = c.username{clause}", params).fetchone()[0])
    rows = conn.execute(f"{_PEOPLE_SELECT}{clause} ORDER BY {order_sql} LIMIT ? OFFSET ?", [*params, int(limit), int(offset)]).fetchall()
    labels = label_names(conn)
    return total, [person_row(r, labels, now) for r in rows]


def find_contacts(
    conn: sqlite3.Connection,
    *,
    kind: str = "friend",
    q: str = "",
    inactive_days: Optional[int] = None,
    active_days: Optional[int] = None,
    never: bool = False,
    min_messages: Optional[int] = None,
    max_messages: Optional[int] = None,
    has_remark: Optional[bool] = None,
    label: Optional[int] = None,
    no_label: bool = False,
    added_after: Optional[int] = None,
    added_before: Optional[int] = None,
    source_scene: Optional[int] = None,
    min_common: Optional[int] = None,
    max_common: Optional[int] = None,
    usernames: Optional[list[str]] = None,
    sort: str = "last",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    now: Optional[int] = None,
) -> tuple[int, list[dict[str, Any]]]:
    now = int(now or time.time())
    where, params = ["c.present = 1"], []
    _in("c.type", KIND_TYPES.get(kind, FRIEND_TYPES), where, params)
    if usernames is not None:
        _in("c.username", usernames, where, params)
    _name_filter(q, where, params)
    if never:
        where.append("COALESCE(h.total, 0) = 0")
    if inactive_days is not None:
        where.append("COALESCE(h.last_ts, 0) < ?")
        params.append(now - int(inactive_days) * 86400)
    if active_days is not None:
        where.append("COALESCE(h.last_ts, 0) >= ?")
        params.append(now - int(active_days) * 86400)
    _range("COALESCE(h.total, 0)", min_messages, max_messages, where, params)
    if has_remark is not None:
        where.append("c.remark <> ''" if has_remark else "c.remark = ''")
    if label is not None:
        where.append("c.labels LIKE ?")
        params.append(f"%,{int(label)},%")
    if no_label:
        where.append("c.labels = ''")
    _range("COALESCE(c.add_time, 0)", added_after, added_before, where, params)
    if source_scene is not None:
        where.append("c.source_scene = ?")
        params.append(int(source_scene))
    _range("c.common_groups", min_common, max_common, where, params)
    key = _CONTACT_SORTS.get(sort, _CONTACT_SORTS["last"])
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    return _page(conn, where, params, f"{key} {direction}, c.pinyin ASC, c.username ASC", limit, offset, now)


def find_groups(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    min_members: Optional[int] = None,
    max_members: Optional[int] = None,
    min_messages: Optional[int] = None,
    max_messages: Optional[int] = None,
    min_mine: Optional[int] = None,
    max_mine: Optional[int] = None,
    never_spoke: bool = False,
    silent_days: Optional[int] = None,
    dead_days: Optional[int] = None,
    active_days: Optional[int] = None,
    member_only: bool = True,
    owner_only: bool = False,
    usernames: Optional[list[str]] = None,
    sort: str = "last",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    now: Optional[int] = None,
) -> tuple[int, list[dict[str, Any]]]:
    now = int(now or time.time())
    where, params = ["c.present = 1"], []
    _in("c.type", GROUP_TYPES, where, params)
    if usernames is not None:
        _in("c.username", usernames, where, params)
    _name_filter(q, where, params)
    _range("COALESCE(c.member_count, 0)", min_members, max_members, where, params)
    _range("COALESCE(h.total, 0)", min_messages, max_messages, where, params)
    _range("COALESCE(h.sent, 0)", min_mine, max_mine, where, params)
    if never_spoke:
        where.append("COALESCE(h.sent, 0) = 0")
    if silent_days is not None:
        where.append("COALESCE(h.last_sent_ts, 0) < ?")
        params.append(now - int(silent_days) * 86400)
    if dead_days is not None:
        where.append("COALESCE(h.last_ts, 0) < ?")
        params.append(now - int(dead_days) * 86400)
    if active_days is not None:
        where.append("COALESCE(h.last_ts, 0) >= ?")
        params.append(now - int(active_days) * 86400)
    if member_only:
        where.append("COALESCE(c.in_group, 1) = 1")
    if owner_only:
        where.append("c.is_owner = 1")
    key = _GROUP_SORTS.get(sort, _GROUP_SORTS["last"])
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    total, rows = _page(conn, where, params, f"{key} {direction}, c.pinyin ASC, c.username ASC", limit, offset, now)
    dead_cutoff = now - DEAD_GROUP_DAYS * 86400
    for row in rows:
        row["dead"] = not row["lastTs"] or int(row["lastTs"]) < dead_cutoff
        row["neverSpoke"] = not row["sent"]
        row["myShare"] = round(row["sent"] / row["total"], 4) if row["total"] else 0.0
    return total, rows


def _period_days(since: int, until: int) -> tuple[date, date]:
    start = datetime.fromtimestamp(int(since)).date()
    end = datetime.fromtimestamp(int(until)).date()
    return (start, end) if start <= end else (end, start)


def _ymd(d: date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def _period_counts(conn: sqlite3.Connection, start: date, end: date) -> dict[str, tuple[int, int]]:
    rows = conn.execute(
        "SELECT s.username, SUM(a.n), SUM(CASE WHEN a.mine = 1 THEN a.n ELSE 0 END) FROM agg_day a JOIN shard s ON s.sid = a.sid "
        "WHERE a.day BETWEEN ? AND ? GROUP BY s.username",
        (_ymd(start), _ymd(end)),
    ).fetchall()
    return {str(u): (int(n or 0), int(m or 0)) for u, n, m in rows}


def _chat_kind_filter(conn: sqlite3.Connection, kind: str) -> dict[str, sqlite3.Row]:
    types = KIND_TYPES.get(kind, KIND_TYPES["all"])
    marks = ",".join("?" * len(types))
    rows = conn.execute(f"{_PEOPLE_SELECT} WHERE c.present = 1 AND c.type IN ({marks})", types).fetchall()
    return {r["username"]: r for r in rows}


def rank_contacts(
    conn: sqlite3.Connection,
    *,
    since: int,
    until: int,
    kind: str = "friend",
    limit: int = 30,
    offset: int = 0,
    usernames: Optional[list[str]] = None,
    now: Optional[int] = None,
) -> dict[str, Any]:
    """Most active chats in [since, until] (local days) vs the previous period of equal length."""

    now = int(now or time.time())
    start, end = _period_days(since, until)
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=length - 1)
    current = _period_counts(conn, start, end)
    previous = _period_counts(conn, prev_start, prev_end)
    people = _chat_kind_filter(conn, kind)
    if usernames is not None:
        wanted = set(usernames)
        people = {u: r for u, r in people.items() if u in wanted}

    def ranked(counts: dict[str, tuple[int, int]]) -> list[tuple[str, int, int]]:
        items = [(u, n, m) for u, (n, m) in counts.items() if u in people and n > 0]
        items.sort(key=lambda x: (-x[1], x[0]))
        return items

    cur_ranked, prev_ranked = ranked(current), ranked(previous)
    prev_rank = {u: i + 1 for i, (u, _, _) in enumerate(prev_ranked)}
    labels = label_names(conn)
    items = []
    for index, (username, n, mine) in enumerate(cur_ranked[offset : offset + limit], start=offset + 1):
        row = person_row(people[username], labels, now)
        before = previous.get(username, (0, 0))[0]
        row.update(
            rank=index,
            periodTotal=n,
            periodSent=mine,
            periodReceived=n - mine,
            previousTotal=before,
            previousRank=prev_rank.get(username),
            delta=n - before,
            change=round((n - before) / before, 4) if before else None,
        )
        items.append(row)
    # "Dropped": in the previous period's top N but not in this period's top N.
    top_n = max(limit, 10)
    current_top = {u for u, _, _ in cur_ranked[:top_n]}
    dropped = []
    for username, n, _mine in prev_ranked[:top_n]:
        if username in current_top:
            continue
        row = person_row(people[username], labels, now)
        row.update(previousRank=prev_rank[username], previousTotal=n, periodTotal=current.get(username, (0, 0))[0])
        dropped.append(row)
    return {
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": length},
        "previous": {"start": prev_start.isoformat(), "end": prev_end.isoformat(), "days": length},
        "total": len(cur_ranked),
        "periodMessages": sum(n for _, n, _ in cur_ranked),
        "previousMessages": sum(n for _, n, _ in prev_ranked),
        "items": items,
        "dropped": dropped[:20],
    }


def list_changes(
    conn: sqlite3.Connection,
    *,
    since: Optional[int] = None,
    until: Optional[int] = None,
    change: str = "",
    kind: str = "",
    q: str = "",
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    where, params = ["1"], []
    _range("x.ts", since, until, where, params)
    if change:
        where.append("x.change = ?")
        params.append(change)
    if kind in KIND_TYPES:
        types = KIND_TYPES[kind]
        where.append(
            f"(c.type IN ({','.join('?' * len(types))}) OR x.old IN ({','.join('?' * len(types))}) OR x.new IN ({','.join('?' * len(types))}))"
        )
        params.extend([*types, *types, *types])
    _name_filter(q, where, params)
    clause = " AND ".join(where)
    base = f"FROM contact_change x LEFT JOIN contact_state c ON c.username = x.username WHERE {clause}"
    total = int(conn.execute(f"SELECT count(*) {base}", params).fetchone()[0])
    rows = conn.execute(
        f"SELECT x.id, x.ts, x.username, x.change, x.field, x.old, x.new, c.display_name, c.type, c.present {base} "
        "ORDER BY x.ts DESC, x.id DESC LIMIT ? OFFSET ?",
        [*params, int(limit), int(offset)],
    ).fetchall()
    labels = label_names(conn)

    def show(field: str, value: str) -> str:
        if field == "labels":
            return "、".join(labels.get(i, str(i)) for i in decode_labels(value))
        return value

    items = [
        {
            "id": r["id"],
            "ts": r["ts"],
            "username": r["username"],
            "name": r["display_name"] or r["username"],
            "type": r["type"] or "",
            "present": bool(r["present"]) if r["present"] is not None else False,
            "change": r["change"],
            "field": r["field"],
            "old": show(r["field"], r["old"]),
            "new": show(r["field"], r["new"]),
        }
        for r in rows
    ]
    return total, items


def snapshot_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, ts, total, appeared, disappeared, changed, baseline FROM snapshot_run ORDER BY id DESC LIMIT ?", (limit,)
        )
    ]


def list_labels(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    counts: dict[int, int] = {}
    for (value,) in conn.execute(
        f"SELECT labels FROM contact_state WHERE present = 1 AND labels <> '' AND type IN ({','.join('?' * len(FRIEND_TYPES))})",
        FRIEND_TYPES,
    ):
        for i in decode_labels(value):
            counts[i] = counts.get(i, 0) + 1
    out = [{"id": int(r[0]), "name": str(r[1]), "count": counts.pop(int(r[0]), 0)} for r in conn.execute("SELECT id, name FROM label ORDER BY sort, id")]
    out.extend({"id": i, "name": str(i), "count": n} for i, n in sorted(counts.items()))
    return out


def list_sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT source_scene, MAX(source), count(*) FROM contact_state WHERE present = 1 AND type IN ({','.join('?' * len(FRIEND_TYPES))}) "
        "GROUP BY source_scene ORDER BY count(*) DESC",
        FRIEND_TYPES,
    ).fetchall()
    return [{"scene": r[0], "label": r[1] or ("未记录" if r[0] is None else f"场景码 {r[0]}"), "count": int(r[2])} for r in rows]


def attach_trends(conn: sqlite3.Connection, rows: list[dict[str, Any]], *, months: int = 12, now: Optional[int] = None) -> list[dict[str, Any]]:
    """Add `trend`: messages per calendar month for the last `months` months, oldest first."""

    usernames = [r["username"] for r in rows if r.get("username")]
    if not usernames:
        return rows
    today = datetime.fromtimestamp(int(now or time.time())).date()
    keys = []
    year, month = today.year, today.month
    for _ in range(months):
        keys.append(year * 100 + month)
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    keys.reverse()
    position = {k: i for i, k in enumerate(keys)}
    counts: dict[str, list[int]] = {u: [0] * months for u in usernames}
    marks = ",".join("?" * len(usernames))
    for username, ym, n in conn.execute(
        f"SELECT s.username, a.day / 100, SUM(a.n) FROM agg_day a JOIN shard s ON s.sid = a.sid "
        f"WHERE s.username IN ({marks}) AND a.day >= ? GROUP BY s.username, a.day / 100",
        [*usernames, keys[0] * 100],
    ):
        index = position.get(int(ym))
        if index is not None:
            counts[username][index] = int(n or 0)
    for row in rows:
        if row.get("username") in counts:
            row["trend"] = counts[row["username"]]
    return rows


def chat_detail(conn: sqlite3.Connection, username: str) -> dict[str, Any]:
    """Per-month and per-type counts for one chat."""

    months: dict[str, list[int]] = {}
    for day, mine, n in conn.execute(
        "SELECT a.day, a.mine, SUM(a.n) FROM agg_day a JOIN shard s ON s.sid = a.sid WHERE s.username = ? GROUP BY a.day, a.mine",
        (username,),
    ):
        key = f"{int(day) // 10000:04d}-{int(day) // 100 % 100:02d}"
        bucket = months.setdefault(key, [0, 0])
        bucket[0] += int(n)
        if mine:
            bucket[1] += int(n)
    types: dict[int, list[int]] = {}
    for lt, cls, n in conn.execute(
        "SELECT a.lt, a.cls, SUM(a.n) FROM agg_type a JOIN shard s ON s.sid = a.sid WHERE s.username = ? GROUP BY a.lt, a.cls",
        (username,),
    ):
        bucket = types.setdefault(int(lt), [0, 0])
        bucket[0] += int(n)
        if int(cls) == 1:
            bucket[1] += int(n)
    return {
        "months": [{"month": m, "total": v[0], "sent": v[1]} for m, v in sorted(months.items())],
        "types": [{"type": t, "total": v[0], "sent": v[1]} for t, v in sorted(types.items(), key=lambda kv: -kv[1][0])],
    }
