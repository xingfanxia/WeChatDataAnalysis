"""Write an insights selection to CSV / XLSX / JSON.

Same rules as the agent chat exports (`agent_api/tools/actions.py`): each
export gets a fresh server-generated directory `<output dir>/insights_exports/<id>/`
with a server-generated file name; callers never choose a path and read the
file back only by export id.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..app_paths import get_output_dir
from ..xlsx_export import build_xlsx_workbook

EXPORT_DIRNAME = "insights_exports"
FORMATS = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "json": "application/json"}
_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_NAME_RE = re.compile(r"^insights-[a-z]+\.(csv|xlsx|json)$")
MANIFEST = "export.json"


def _ts(value: Any) -> str:
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(v)) if v > 0 else ""


def _date(value: Any) -> str:
    return _ts(value)[:10]


_TYPE_LABELS = {
    "friend": "好友", "enterprise_friend": "企业微信联系人", "group": "群聊", "enterprise_group": "企业微信群",
    "former_friend": "曾经的好友", "blocked": "已拉黑", "official": "公众号",
}
_CHANGE_LABELS = {"appeared": "新出现", "disappeared": "从列表消失", "type": "类型变化", "renamed": "改名", "labels": "标签变化", "membership": "群成员身份变化"}
_STATUS_LABELS = {"answered": "已接通", "answered_elsewhere": "在其他设备接听", "cancelled": "已取消", "declined": "已拒绝", "missed": "未接通", "busy": "忙线", "other": "其他"}


def _labels(row: dict[str, Any]) -> str:
    return "、".join(str(x.get("name")) for x in row.get("labels") or [])


Column = tuple[str, Callable[[dict[str, Any]], Any]]

COLUMNS: dict[str, list[Column]] = {
    "contacts": [
        ("名称", lambda r: r.get("name")), ("备注", lambda r: r.get("remark")), ("昵称", lambda r: r.get("nickname")),
        ("微信号", lambda r: r.get("alias")), ("类型", lambda r: _TYPE_LABELS.get(r.get("type"), r.get("type"))),
        ("标签", _labels), ("来源", lambda r: r.get("source")), ("添加时间", lambda r: _date(r.get("addTime"))),
        ("共同群聊", lambda r: r.get("commonGroups")), ("消息总数", lambda r: r.get("total")), ("我发出", lambda r: r.get("sent")),
        ("对方发出", lambda r: r.get("received")), ("首次消息", lambda r: _ts(r.get("firstTs"))), ("最近消息", lambda r: _ts(r.get("lastTs"))),
        ("距今天数", lambda r: r.get("daysSinceLast")), ("通话次数", lambda r: r.get("calls")), ("username", lambda r: r.get("username")),
    ],
    "groups": [
        ("群名称", lambda r: r.get("name")), ("成员数", lambda r: r.get("memberCount")), ("消息总数", lambda r: r.get("total")),
        ("我的发言", lambda r: r.get("sent")), ("我的占比", lambda r: r.get("myShare")), ("最近活跃", lambda r: _ts(r.get("lastTs"))),
        ("我最近发言", lambda r: _ts(r.get("lastSentTs"))), ("首条消息", lambda r: _ts(r.get("firstTs"))),
        ("我在群内", lambda r: "" if r.get("inGroup") is None else ("是" if r.get("inGroup") else "否")),
        ("我是群主", lambda r: "是" if r.get("isOwner") else ""), ("username", lambda r: r.get("username")),
    ],
    "ranking": [
        ("排名", lambda r: r.get("rank")), ("名称", lambda r: r.get("name")), ("本期消息", lambda r: r.get("periodTotal")),
        ("我发出", lambda r: r.get("periodSent")), ("对方发出", lambda r: r.get("periodReceived")),
        ("上期消息", lambda r: r.get("previousTotal")), ("上期排名", lambda r: r.get("previousRank")), ("变化", lambda r: r.get("delta")),
        ("username", lambda r: r.get("username")),
    ],
    "speakers": [
        ("排名", lambda r: r.get("rank")), ("成员", lambda r: r.get("name")), ("发言数", lambda r: r.get("messages")),
        ("占比", lambda r: r.get("share")), ("首次发言", lambda r: _ts(r.get("firstTs"))), ("最近发言", lambda r: _ts(r.get("lastTs"))),
        ("username", lambda r: r.get("username")),
    ],
    "changes": [
        ("时间", lambda r: _ts(r.get("ts"))), ("名称", lambda r: r.get("name")), ("变化", lambda r: _CHANGE_LABELS.get(r.get("change"), r.get("change"))),
        ("字段", lambda r: r.get("field")), ("原值", lambda r: r.get("old")), ("新值", lambda r: r.get("new")), ("username", lambda r: r.get("username")),
    ],
    "calls": [
        ("时间", lambda r: _ts(r.get("ts"))), ("联系人", lambda r: r.get("name")), ("方向", lambda r: "呼出" if r.get("direction") == "out" else "呼入"),
        ("类型", lambda r: {"video": "视频", "voice": "语音"}.get(r.get("media"), "未知")),
        ("结果", lambda r: _STATUS_LABELS.get(r.get("status"), r.get("status"))), ("时长（秒）", lambda r: r.get("durationSeconds")),
        ("username", lambda r: r.get("username")),
    ],
    "revokes": [
        ("时间", lambda r: _ts(r.get("ts"))), ("会话", lambda r: r.get("name")),
        ("撤回人", lambda r: "我" if r.get("byMe") else (r.get("actor") or "对方")), ("username", lambda r: r.get("username")),
    ],
    "moments": [
        ("名称", lambda r: r.get("name")), ("点赞", lambda r: r.get("likes")), ("评论", lambda r: r.get("comments")),
        ("涉及动态", lambda r: r.get("posts")), ("最近互动", lambda r: _ts(r.get("lastTs"))), ("username", lambda r: r.get("username")),
    ],
}


def export_root() -> Path:
    return get_output_dir() / EXPORT_DIRNAME


def _new_file(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    return os.open(str(path), flags, 0o600)


def render(view: str, rows: list[dict[str, Any]], fmt: str) -> bytes:
    columns = COLUMNS[view]
    if fmt == "json":
        return json.dumps(rows, ensure_ascii=False, indent=1).encode("utf-8")
    table = [[getter(r) for _, getter in columns] for r in rows]
    headers = [name for name, _ in columns]
    if fmt == "xlsx":
        return build_xlsx_workbook([(view, headers, table)])
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(["" if v is None else v for v in row] for row in table)
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def write_export(view: str, rows: list[dict[str, Any]], fmt: str, *, account: str = "") -> dict[str, Any]:
    if view not in COLUMNS:
        raise ValueError(f"Unknown view {view!r}")
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format {fmt!r}")
    root = export_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink():
        raise ValueError("The export root is a symlink; refusing to write there.")
    export_id = secrets.token_hex(8)
    task_dir = root / export_id
    os.mkdir(task_dir, 0o700)
    name = f"insights-{view}.{fmt}"
    data = render(view, rows, fmt)
    with os.fdopen(_new_file(task_dir / name), "wb") as handle:
        handle.write(data)
    manifest = {"exportId": export_id, "view": view, "format": fmt, "file": name, "rows": len(rows), "bytes": len(data),
                "account": account, "createdAt": int(time.time())}
    with os.fdopen(_new_file(task_dir / MANIFEST), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False)
    return manifest


def export_file(export_id: Any) -> tuple[Path, dict[str, Any]]:
    """The file of an existing export; refuses symlinks and anything outside the root."""

    value = str(export_id or "").strip().lower()
    if not _ID_RE.match(value):
        raise LookupError("Invalid export id.")
    root = export_root()
    task_dir = root / value
    manifest_path = task_dir / MANIFEST
    if root.is_symlink() or task_dir.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():
        raise LookupError("Unknown export.")
    if task_dir.resolve().parent != root.resolve():
        raise LookupError("Export directory escapes the export root.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    name = str(manifest.get("file") or "")
    path = task_dir / name
    if not _NAME_RE.match(name) or path.is_symlink() or not path.is_file() or path.resolve().parent != task_dir.resolve():
        raise LookupError("Export file missing.")
    return path, manifest


def media_type(fmt: Optional[str]) -> str:
    return FORMATS.get(str(fmt or ""), "application/octet-stream")
