"""Contact and group insights from local data (fork feature, see docs/fork/insights.md).

Read-only towards WeChat: everything here is computed from the decrypted
databases and the per-account activity index (`insights/`). Acting on a list
(deleting friends, leaving groups, renaming) is not something this fork does.

GET endpoints take their filters as query parameters; `POST /export` accepts
the same filters in `filters`, so an export is exactly the list on screen.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..agent_api.registry import ToolError
from ..agent_api.timeparse import parse_time, resolve_range
from ..chat_helpers import _build_avatar_url, _resolve_account_dir
from ..insights import exports, queries, records, store
from ..insights.service import INSIGHTS
from ..local_edits import HiddenIndex

_P = "/api/insights"


def _start() -> None:
    INSIGHTS.start()


def _stop() -> None:
    INSIGHTS.stop()


router = APIRouter(on_startup=[_start], on_shutdown=[_stop])


# --------------------------------------------------------------------------- params


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=400, detail=message)


def _int(p: Mapping[str, Any], key: str, default: Optional[int] = None, lo: Optional[int] = None, hi: Optional[int] = None) -> Optional[int]:
    raw = p.get(key)
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise _bad(f"`{key}` must be an integer.")
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _bool(p: Mapping[str, Any], key: str) -> Optional[bool]:
    raw = p.get(key)
    if raw in (None, ""):
        return None
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise _bad(f"`{key}` must be true or false.")


def _str(p: Mapping[str, Any], key: str, default: str = "", allowed: Optional[set[str]] = None) -> str:
    value = str(p.get(key) or default).strip()
    if allowed is not None and value not in allowed:
        raise _bad(f"`{key}` must be one of: {', '.join(sorted(allowed))}.")
    return value


def _range(p: Mapping[str, Any], default_period: Optional[str] = None) -> tuple[Optional[int], Optional[int]]:
    args = {k: p.get(k) for k in ("since", "until", "period") if p.get(k) not in (None, "")}
    if default_period and not args:
        args["period"] = default_period
    try:
        return resolve_range(args)
    except ToolError as exc:
        raise _bad(str(exc))


def _date(p: Mapping[str, Any], key: str, *, end: bool = False) -> Optional[int]:
    raw = p.get(key)
    if raw in (None, ""):
        return None
    try:
        return parse_time(raw, end=end)
    except ToolError as exc:
        raise _bad(str(exc))


def _usernames(p: Mapping[str, Any]) -> Optional[list[str]]:
    raw = p.get("usernames")
    if raw in (None, ""):
        return None
    values = raw if isinstance(raw, list) else str(raw).split(",")
    return [str(v).strip() for v in values if str(v).strip()][: queries.MAX_EXPORT_ROWS]


def _paging(p: Mapping[str, Any], default: int = 50) -> tuple[int, int]:
    return _int(p, "limit", default, 1, queries.MAX_PAGE) or default, _int(p, "offset", 0, 0) or 0


# --------------------------------------------------------------------------- index access


def _account(account: Optional[str]):
    return _resolve_account_dir(account)


def _open(account_dir):
    """Reader connection, or 409 with build progress while the index is not ready."""

    INSIGHTS.ensure_index(account_dir)
    conn = store.connect_reader(account_dir)
    if conn is not None and store.get_meta(conn).get("built_at"):
        return conn
    if conn is not None:
        conn.close()
    state = INSIGHTS.state(account_dir)
    message = "正在建立联系人活跃度索引，首次约需半分钟，完成后自动可用。"
    if state.get("status") == "error":
        message = f"索引建立失败：{state.get('error')}"
    raise HTTPException(status_code=409, detail={"code": "index_not_ready", "message": message, "build": state})


def _with_avatars(request: Request, account_dir, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    base = str(request.base_url).rstrip("/")
    for row in rows:
        if row.get("username"):
            row["avatar"] = base + _build_avatar_url(account_dir.name, str(row["username"]))
    return rows


def _envelope(conn, account_dir, **payload: Any) -> dict[str, Any]:
    meta = store.get_meta(conn)
    return {
        "status": "success",
        "account": account_dir.name,
        "indexedAt": int(meta.get("last_refresh_at") or 0) or None,
        **payload,
    }


# --------------------------------------------------------------------------- views (shared by GET and export)


def _contacts(conn, p, *, limit, offset, usernames=None):
    return queries.find_contacts(
        conn,
        kind=_str(p, "kind", "friend", set(queries.KIND_TYPES)),
        q=_str(p, "q"),
        inactive_days=_int(p, "inactive_days", None, 0),
        active_days=_int(p, "active_days", None, 0),
        never=bool(_bool(p, "never")),
        min_messages=_int(p, "min_messages", None, 0),
        max_messages=_int(p, "max_messages", None, 0),
        has_remark=_bool(p, "has_remark"),
        label=_int(p, "label"),
        no_label=bool(_bool(p, "no_label")),
        added_after=_date(p, "added_after"),
        added_before=_date(p, "added_before", end=True),
        source_scene=_int(p, "source"),
        min_common=_int(p, "min_common", None, 0),
        max_common=_int(p, "max_common", None, 0),
        usernames=usernames,
        sort=_str(p, "sort", "last"),
        order=_str(p, "order", "desc"),
        limit=limit,
        offset=offset,
    )


def _groups(conn, p, *, limit, offset, usernames=None):
    return queries.find_groups(
        conn,
        q=_str(p, "q"),
        min_members=_int(p, "min_members", None, 0),
        max_members=_int(p, "max_members", None, 0),
        min_messages=_int(p, "min_messages", None, 0),
        max_messages=_int(p, "max_messages", None, 0),
        min_mine=_int(p, "min_mine", None, 0),
        max_mine=_int(p, "max_mine", None, 0),
        never_spoke=bool(_bool(p, "never_spoke")),
        silent_days=_int(p, "silent_days", None, 0),
        dead_days=_int(p, "dead_days", None, 0),
        active_days=_int(p, "active_days", None, 0),
        member_only=_bool(p, "member_only") is not False,
        owner_only=bool(_bool(p, "owner_only")),
        usernames=usernames,
        sort=_str(p, "sort", "last"),
        order=_str(p, "order", "desc"),
        limit=limit,
        offset=offset,
    )


def _ranking(conn, p, *, limit, offset, usernames=None):
    since, until = _range(p, "last_30_days")
    until = until if until is not None else int(time.time())
    since = since if since is not None else until - 30 * 86400
    return queries.rank_contacts(
        conn, since=since, until=until, kind=_str(p, "kind", "friend", {"friend", "group", "all"}),
        limit=limit, offset=offset, usernames=usernames,
    )


def _calls(conn, account_dir, p, *, limit, offset):
    since, until = _range(p)
    return records.list_calls(
        conn, account_dir, usernames=_usernames(p), since=since, until=until,
        status=_str(p, "status"), media=_str(p, "media"), direction=_str(p, "direction"), q=_str(p, "q"), limit=limit, offset=offset,
    )


def _revokes(conn, account_dir, p, *, limit, offset):
    since, until = _range(p)
    return records.list_revokes(
        conn, account_dir, usernames=_usernames(p), since=since, until=until,
        by=_str(p, "by", "all", {"all", "me", "others"}), q=_str(p, "q"), limit=limit, offset=offset,
    )


def _moments(conn, account_dir, p, *, limit, offset, mode=None):
    since, until = _range(p)
    return records.moments_interactions(
        conn, account_dir, mode=mode or _str(p, "mode", "people", {"people", "recent"}),
        kind=_str(p, "kind", "all", {"all", "like", "comment"}), scope=_str(p, "scope", "mine", {"mine", "others", "all"}),
        since=since, until=until, q=_str(p, "q"), limit=limit, offset=offset,
    )


def _changes(conn, p, *, limit, offset):
    since, until = _range(p)
    return queries.list_changes(
        conn, since=since, until=until, change=_str(p, "change"), kind=_str(p, "kind"), q=_str(p, "q"), limit=limit, offset=offset,
    )


def _speakers(conn, account_dir, p, *, limit, offset):
    group = _str(p, "username")
    if not group.endswith("@chatroom"):
        raise _bad("`username` must be a group (…@chatroom).")
    since, until = _range(p)
    return records.group_speakers(
        conn, account_dir, group, since=since, until=until, limit=limit, offset=offset,
        include_silent=bool(_bool(p, "include_silent")),
    )


# --------------------------------------------------------------------------- routes


@router.get(f"{_P}/status", summary="联系人洞察：索引状态")
def insights_status(account: Optional[str] = None, start: bool = False):
    account_dir = _account(account)
    if start:
        INSIGHTS.ensure_index(account_dir)
    conn = store.connect_reader(account_dir)
    index: dict[str, Any] = {"exists": conn is not None, "ready": False}
    if conn is not None:
        try:
            meta = store.get_meta(conn)
            index.update(
                ready=bool(meta.get("built_at")),
                builtAt=int(meta.get("built_at") or 0) or None,
                lastRefreshAt=int(meta.get("last_refresh_at") or 0) or None,
                lastRefreshMs=int(meta.get("last_refresh_ms") or 0) or None,
                chats=int(meta.get("chats") or 0),
                messages=int(meta.get("messages") or 0),
                systemMessages=int(meta.get("system_messages") or 0),
                shards=int(conn.execute("SELECT count(*) FROM shard").fetchone()[0]),
                calls=int(conn.execute("SELECT count(*) FROM call_event").fetchone()[0]),
                revokes=int(conn.execute("SELECT count(*) FROM revoke_event").fetchone()[0]),
                contactsTracked=int(conn.execute("SELECT count(*) FROM contact_state WHERE present = 1").fetchone()[0]),
                snapshotAt=int(meta.get("snapshot_at") or 0) or None,
                snapshots=queries.snapshot_runs(conn, 10),
                settleSeconds=int(meta.get("settle_seconds") or 0) or None,
            )
        finally:
            conn.close()
    index["diskBytes"] = store.disk_bytes(account_dir)
    return {"status": "success", "account": account_dir.name, "index": index, "build": INSIGHTS.state(account_dir)}


@router.post(f"{_P}/refresh", summary="联系人洞察：刷新或重建索引")
def insights_refresh(account: Optional[str] = None, full: bool = False):
    account_dir = _account(account)
    INSIGHTS.request(account_dir, full=full, snapshot=True, reason="rebuild" if full else "manual")
    return {"status": "success", "account": account_dir.name, "build": INSIGHTS.state(account_dir)}


@router.get(f"{_P}/contacts", summary="联系人筛选：多久没聊、消息数、备注、标签、来源、共同群")
def insights_contacts(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        total, rows = _contacts(conn, p, limit=limit, offset=offset, usernames=_usernames(p))
        queries.attach_trends(conn, rows)
        return _envelope(conn, account_dir, total=total, offset=offset, hasMore=offset + len(rows) < total, items=_with_avatars(request, account_dir, rows))
    finally:
        conn.close()


@router.get(f"{_P}/groups", summary="群聊筛选：人数、我的发言、最近活跃、沉寂")
def insights_groups(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        total, rows = _groups(conn, p, limit=limit, offset=offset, usernames=_usernames(p))
        queries.attach_trends(conn, rows)
        return _envelope(
            conn, account_dir, total=total, offset=offset, hasMore=offset + len(rows) < total,
            deadDays=queries.DEAD_GROUP_DAYS, items=_with_avatars(request, account_dir, rows),
        )
    finally:
        conn.close()


@router.get(f"{_P}/ranking", summary="一段时间内最活跃的联系人或群，以及与上一段时间的对比")
def insights_ranking(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p, 30)
        data = _ranking(conn, p, limit=limit, offset=offset, usernames=_usernames(p))
        queries.attach_trends(conn, data["items"])
        _with_avatars(request, account_dir, data["items"])
        _with_avatars(request, account_dir, data["dropped"])
        return _envelope(conn, account_dir, **data)
    finally:
        conn.close()


@router.get(f"{_P}/groups/speakers", summary="群内发言排行")
def insights_group_speakers(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        data = _speakers(conn, account_dir, p, limit=limit, offset=offset)
        _with_avatars(request, account_dir, data["items"])
        return _envelope(conn, account_dir, **data)
    finally:
        conn.close()


@router.get(f"{_P}/groups/announcement", summary="群公告")
def insights_group_announcement(account: Optional[str] = None, username: str = ""):
    account_dir = _account(account)
    if not username.endswith("@chatroom"):
        raise _bad("`username` must be a group (…@chatroom).")
    conn = _open(account_dir)
    try:
        return _envelope(conn, account_dir, **records.group_announcement(conn, account_dir, username))
    finally:
        conn.close()


@router.get(f"{_P}/chat", summary="单个联系人或群的活跃度明细（按月、按类型）")
def insights_chat(request: Request, account: Optional[str] = None, username: str = ""):
    account_dir = _account(account)
    if not username:
        raise _bad("`username` is required.")
    conn = _open(account_dir)
    try:
        kind = "group" if username.endswith("@chatroom") else "all"
        if kind == "group":
            _, rows = queries.find_groups(conn, usernames=[username], member_only=False, limit=1)
        else:
            _, rows = queries.find_contacts(conn, kind="all", usernames=[username], limit=1)
            if not rows:
                for other in ("former", "blocked", "official"):
                    _, rows = queries.find_contacts(conn, kind=other, usernames=[username], limit=1)
                    if rows:
                        break
        return _envelope(conn, account_dir, contact=(_with_avatars(request, account_dir, rows) or [None])[0], **queries.chat_detail(conn, username))
    finally:
        conn.close()


@router.get(f"{_P}/changes", summary="联系人列表的变化记录（出现、消失、改名、标签）")
def insights_changes(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        total, rows = _changes(conn, p, limit=limit, offset=offset)
        return _envelope(
            conn, account_dir, total=total, offset=offset, hasMore=offset + len(rows) < total,
            snapshots=queries.snapshot_runs(conn, 10), items=_with_avatars(request, account_dir, rows),
        )
    finally:
        conn.close()


def _visible(account_dir, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Listed calls and revoke notices minus messages hidden in this app (the counts in `summary` are left as
    they are: totals, not messages). An unreadable local-edits store fails the request."""

    hidden = HiddenIndex(account_dir)
    return [i for i in items if not hidden.message_id(str(i.get("messageId") or ""))] if hidden else items


@router.get(f"{_P}/calls", summary="通话记录（来自聊天里的通话消息）")
def insights_calls(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        data = _calls(conn, account_dir, p, limit=limit, offset=offset)
        data["items"] = _visible(account_dir, data["items"])
        _with_avatars(request, account_dir, data["items"])
        _with_avatars(request, account_dir, data["summary"]["topContacts"])
        return _envelope(conn, account_dir, offset=offset, hasMore=offset + len(data["items"]) < data["total"], **data)
    finally:
        conn.close()


@router.get(f"{_P}/revokes", summary="撤回记录（聊天里的撤回提示）")
def insights_revokes(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        data = _revokes(conn, account_dir, p, limit=limit, offset=offset)
        data["items"] = _visible(account_dir, data["items"])
        _with_avatars(request, account_dir, data["items"])
        return _envelope(conn, account_dir, offset=offset, hasMore=offset + len(data["items"]) < data["total"], **data)
    finally:
        conn.close()


@router.get(f"{_P}/moments", summary="朋友圈互动：谁给我点赞、评论")
def insights_moments(request: Request, account: Optional[str] = None):
    p = request.query_params
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        limit, offset = _paging(p)
        data = _moments(conn, account_dir, p, limit=limit, offset=offset)
        _with_avatars(request, account_dir, data["items"])
        return _envelope(conn, account_dir, offset=offset, hasMore=offset + len(data["items"]) < data["total"], **data)
    finally:
        conn.close()


@router.get(f"{_P}/labels", summary="标签和人数；好友来源分布")
def insights_labels(account: Optional[str] = None):
    account_dir = _account(account)
    conn = _open(account_dir)
    try:
        return _envelope(conn, account_dir, labels=queries.list_labels(conn), sources=queries.list_sources(conn))
    finally:
        conn.close()


class InsightsExportRequest(BaseModel):
    account: Optional[str] = None
    view: str
    format: str = "xlsx"
    usernames: Optional[list[str]] = Field(default=None, max_length=queries.MAX_EXPORT_ROWS)
    filters: dict[str, Any] = Field(default_factory=dict)


@router.post(f"{_P}/export", summary="把选中的行（或当前筛选的全部结果）导出为 CSV / XLSX / JSON")
def insights_export(req: InsightsExportRequest):
    if req.view not in exports.COLUMNS:
        raise _bad(f"`view` must be one of: {', '.join(sorted(exports.COLUMNS))}.")
    if req.format not in exports.FORMATS:
        raise _bad("`format` must be csv, xlsx or json.")
    account_dir = _account(req.account)
    p = {k: v for k, v in (req.filters or {}).items() if not isinstance(v, (dict, list))}
    usernames = [str(u) for u in req.usernames] if req.usernames is not None else None
    cap = queries.MAX_EXPORT_ROWS
    conn = _open(account_dir)
    try:
        if req.view == "contacts":
            rows = _contacts(conn, p, limit=cap, offset=0, usernames=usernames)[1]
        elif req.view == "groups":
            rows = _groups(conn, {**p, "member_only": p.get("member_only", "false" if usernames else None)}, limit=cap, offset=0, usernames=usernames)[1]
        elif req.view == "ranking":
            rows = _ranking(conn, p, limit=cap, offset=0, usernames=usernames)["items"]
        elif req.view == "speakers":
            rows = _speakers(conn, account_dir, p, limit=cap, offset=0)["items"]
        elif req.view == "changes":
            rows = _changes(conn, p, limit=cap, offset=0)[1]
        elif req.view == "calls":
            rows = _calls(conn, account_dir, {**p, "usernames": usernames} if usernames else p, limit=cap, offset=0)["items"]
        elif req.view == "revokes":
            rows = _revokes(conn, account_dir, {**p, "usernames": usernames} if usernames else p, limit=cap, offset=0)["items"]
        else:
            rows = _moments(conn, account_dir, p, limit=cap, offset=0, mode="people")["items"]
            if usernames is not None:
                wanted = set(usernames)
                rows = [r for r in rows if r.get("username") in wanted]
    finally:
        conn.close()
    manifest = exports.write_export(req.view, rows, req.format, account=account_dir.name)
    return {
        "status": "success",
        "exportId": manifest["exportId"],
        "fileName": manifest["file"],
        "rows": manifest["rows"],
        "bytes": manifest["bytes"],
        "downloadUrl": f"{_P}/exports/{manifest['exportId']}",
    }


@router.get(f"{_P}/exports/{{export_id}}", summary="下载导出文件")
def insights_export_download(export_id: str):
    try:
        path, manifest = exports.export_file(export_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return FileResponse(str(path), media_type=exports.media_type(manifest.get("format")), filename=manifest.get("file"))
