"""State-changing tools: trigger a data sync, export chats.

Agent exports are written by this module from the message API rather than
through the UI's export jobs (those take a caller-chosen target and include
media; see docs/fork/exports.md). They
never include the account archive (it holds key files) and never write to a
caller-chosen place: each export gets a fresh server-generated task directory
under `<output dir>/agent_exports/<export id>/` with server-generated file
names, and is read back by export id through `wechat_read_export_file`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from ...app_paths import get_output_dir
from ...logging_config import get_logger
from ..internal_api import InternalApiError
from ..registry import ToolContext, ToolError, ToolResult, tool
from ..render import compact_item, render_messages
from ..resolve import Chat, account_arg, resolve_chat
from ..timeparse import TIME_ARG_HELP, format_ts, local_tz_label, resolve_range
from ._util import ACCOUNT_PROP, clip_text, int_arg

logger = get_logger(__name__)

EXPORT_DIRNAME = "agent_exports"
MANIFEST_NAME = "task.json"
MAX_EXPORT_CHATS = 50
MAX_MESSAGES_PER_CHAT = 200_000
_EXPORT_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_FILE_NAME_RE = re.compile(r"^chat-\d{2}\.(txt|jsonl)$")
# Strong references to running export tasks (and which ids are live in this process).
_RUNNING: dict[str, "asyncio.Task[None]"] = {}


# --------------------------------------------------------------------------- sync


@tool(
    name="wechat_sync_now",
    title="Refresh data from WeChat",
    description=(
        "Ask the backend to pull the newest messages from the running WeChat into its local copy now, then "
        "report the sync status. Use when the user says data looks out of date. Read-only towards WeChat."
    ),
    input_schema={"type": "object", "properties": {"account": ACCOUNT_PROP}},
    read_only=False,
    category="admin",
)
async def sync_now(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    try:
        result = await context.api.post("/api/standalone-sync/run", params={"account": account})
    except InternalApiError as exc:
        if exc.status_code in {404, 405}:
            return ToolResult(
                text="Sync is not available in this backend build (no /api/standalone-sync/run route).",
                structured={"status": "unavailable"},
                is_error=True,
            )
        raise
    summary = {k: v for k, v in dict(result or {}).items() if isinstance(v, (str, int, float, bool)) or v is None}
    text = "Sync requested: " + (", ".join(f"{k}={v}" for k, v in summary.items()) or "ok")
    return ToolResult(text=clip_text(text), structured={"status": "requested", "result": result})

# --------------------------------------------------------------------------- exports


def export_root() -> Path:
    return get_output_dir() / EXPORT_DIRNAME


def _check_export_id(export_id: Any) -> str:
    value = str(export_id or "").strip().lower()
    if not _EXPORT_ID_RE.match(value):
        raise ToolError("Invalid export id.")
    return value


def task_dir_for(export_id: str) -> Path:
    """The task directory of an existing export; refuses symlinks and anything outside the root."""

    root = export_root()
    task_dir = root / _check_export_id(export_id)
    if root.is_symlink() or task_dir.is_symlink() or not (task_dir / MANIFEST_NAME).is_file():
        raise ToolError(f"Unknown export {export_id!r} (start one with wechat_start_export).")
    if task_dir.resolve().parent != root.resolve():
        raise ToolError("Export directory escapes the export root; refusing it.")
    return task_dir


def _create_file(task_dir: Path, name: str) -> int:
    """Open a new file inside `task_dir` for writing; never follows symlinks or overwrites."""

    if not _FILE_NAME_RE.match(name) and name != MANIFEST_NAME:
        raise ToolError("Invalid export file name.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    return os.open(str(task_dir / name), flags, 0o600)


def _write_manifest(task_dir: Path, data: dict[str, Any]) -> None:
    tmp_name = f".{MANIFEST_NAME}.{secrets.token_hex(4)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(task_dir / tmp_name), flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(task_dir / tmp_name, task_dir / MANIFEST_NAME)


def _read_manifest(task_dir: Path) -> dict[str, Any]:
    path = task_dir / MANIFEST_NAME
    if path.is_symlink():
        raise ToolError("Export manifest is a symlink; refusing it.")
    return json.loads(path.read_text(encoding="utf-8"))


def safe_export_file(task_dir: Path, name: str) -> Path:
    """A file listed in the export, as a regular file directly inside `task_dir`."""

    if not _FILE_NAME_RE.match(str(name or "")):
        raise ToolError("Unknown file name; use a name listed by wechat_export_status.")
    path = task_dir / name
    if path.is_symlink() or not path.is_file() or path.resolve().parent != task_dir.resolve():
        raise ToolError("That export file is missing or not a regular file inside its export.")
    return path


async def _export_chat(context: ToolContext, account: Optional[str], chat: Chat, fd: int, fmt: str,
                       since: Optional[int], until: Optional[int]) -> int:
    from .messages import _Filter, _day_anchor, _find_day, _first_message_ts, _walk_forward

    flt = _Filter(since=since, until=until, types=None, sender=None, sender_is_me=False)
    end = until if until is not None else int(time.time())
    start = since if since is not None else (await _first_message_ts(context, chat.username, account) or end)
    written = 0
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        if fmt == "txt":
            handle.write(f"# {chat.describe()} — times {local_tz_label()}\n")
        day = await _find_day(context, chat.username, account, start, end, forward=True) if start <= end else None
        anchor = await _day_anchor(context, chat.username, account, day) if day else None
        include = True
        while anchor and written < MAX_MESSAGES_PER_CHAT:
            batch, more, last_id = await _walk_forward(
                context, chat, account, anchor, include_anchor=include, flt=flt, limit=1000
            )
            include = False
            if fmt == "txt":
                if batch:
                    handle.write(render_messages(batch, chat.username, chat_name=chat.name) + "\n")
            else:
                for m in batch:
                    handle.write(json.dumps(compact_item(m), ensure_ascii=False) + "\n")
            written += len(batch)
            if not more or not last_id or last_id == anchor:
                break
            anchor = last_id
    return written


async def _run_export(context: ToolContext, account: Optional[str], task_dir: Path, manifest: dict[str, Any],
                      chats: list[Chat], since: Optional[int], until: Optional[int]) -> None:
    export_id = manifest["exportId"]
    try:
        for index, chat in enumerate(chats):
            name = f"chat-{index + 1:02d}.{manifest['format']}"
            fd = _create_file(task_dir, name)
            count = await _export_chat(context, account, chat, fd, manifest["format"], since, until)
            manifest["files"].append(
                {"name": name, "chat": chat.to_dict(), "messages": count, "bytes": (task_dir / name).stat().st_size}
            )
            manifest["progress"] = {"done": index + 1, "total": len(chats)}
            _write_manifest(task_dir, manifest)
        manifest["status"] = "done"
    except Exception as exc:  # recorded for wechat_export_status
        logger.exception("[agent-export] failed export_id=%s", export_id)
        manifest["status"] = "error"
        manifest["error"] = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        manifest["finishedAt"] = int(time.time())
        try:
            _write_manifest(task_dir, manifest)
        except Exception:
            logger.exception("[agent-export] cannot write manifest export_id=%s", export_id)
        _RUNNING.pop(export_id, None)


@tool(
    name="wechat_start_export",
    title="Export chats to files",
    description=(
        "Export the full history (or a time range) of one or more conversations to text files on this "
        "computer, one file per chat: `txt` (one line per message with citation tags, like "
        "wechat_get_messages) or `jsonl` (one parsed message object per line). Runs in the background; "
        "returns an export id. Poll wechat_export_status, then read with wechat_read_export_file. The server "
        "chooses where files go. For a few hundred messages, wechat_get_messages is simpler."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "chats": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_EXPORT_CHATS,
                      "description": "Contacts/groups to export (names or usernames)."},
            "format": {"type": "string", "enum": ["txt", "jsonl"], "default": "txt"},
            "since": {"type": "string", "description": TIME_ARG_HELP},
            "until": {"type": "string", "description": TIME_ARG_HELP},
            "account": ACCOUNT_PROP,
        },
        "required": ["chats"],
    },
    read_only=False,
    category="export",
)
async def start_export(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    account = account_arg(context, arguments)
    raw_chats = arguments.get("chats")
    if isinstance(raw_chats, str):
        raw_chats = [raw_chats]
    if not isinstance(raw_chats, list) or not raw_chats:
        raise ToolError("`chats` must be a non-empty list.")
    if len(raw_chats) > MAX_EXPORT_CHATS:
        raise ToolError(f"At most {MAX_EXPORT_CHATS} chats per export.")
    chats = [await resolve_chat(context, value, account=account) for value in raw_chats]
    since, until = resolve_range(arguments)
    fmt = str(arguments.get("format") or "txt")
    if fmt not in {"txt", "jsonl"}:
        raise ToolError("`format` must be txt or jsonl.")

    root = export_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink():
        raise ToolError("The export root is a symlink; refusing to write there.")
    export_id = secrets.token_hex(8)
    task_dir = root / export_id
    os.mkdir(task_dir, 0o700)  # raises if it exists: an export never reuses a directory
    manifest: dict[str, Any] = {
        "version": 1,
        "exportId": export_id,
        "status": "running",
        "format": fmt,
        "createdAt": int(time.time()),
        "since": since,
        "until": until,
        "chats": [c.to_dict() for c in chats],
        "files": [],
        "progress": {"done": 0, "total": len(chats)},
    }
    _write_manifest(task_dir, manifest)
    task = asyncio.get_running_loop().create_task(
        _run_export(context, account, task_dir, manifest, chats, since, until), name=f"agent-export-{export_id}"
    )
    _RUNNING[export_id] = task
    names = ", ".join(c.name for c in chats)
    return ToolResult(
        text=f"Export {export_id} started ({fmt}, {len(chats)} chats: {names}). Check it with wechat_export_status.",
        structured={"export_id": export_id, "status": "running", "format": fmt, "chats": [c.to_dict() for c in chats]},
    )


@tool(
    name="wechat_export_status",
    title="Export progress and files",
    description="Status of an export started with wechat_start_export, and the files it produced (name, chat, message count, size).",
    input_schema={
        "type": "object",
        "properties": {"export_id": {"type": "string"}},
        "required": ["export_id"],
    },
)
async def export_status(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    export_id = _check_export_id(arguments.get("export_id"))
    task_dir = task_dir_for(export_id)
    manifest = _read_manifest(task_dir)
    status = str(manifest.get("status") or "unknown")
    if status == "running" and export_id not in _RUNNING:
        status = "interrupted (the backend stopped before it finished; start a new export)"
    progress = dict(manifest.get("progress") or {})
    lines = [f"Export {export_id}: {status} — {progress.get('done', 0)}/{progress.get('total', '?')} chats"]
    if manifest.get("error"):
        lines.append(f"Error: {manifest['error']}")
    files = list(manifest.get("files") or [])
    for f in files:
        chat = dict(f.get("chat") or {})
        lines.append(f"- {f.get('name')}: {chat.get('name') or chat.get('username')} — {f.get('messages')} messages, {f.get('bytes')} bytes")
    if files:
        lines.append("Read a file with wechat_read_export_file(export_id, file).")
    return ToolResult(
        text=clip_text("\n".join(lines)),
        structured={
            "export_id": export_id,
            "status": status,
            "progress": progress,
            "files": files,
            "finished_at": format_ts(manifest.get("finishedAt"), seconds=True) or None,
        },
    )


@tool(
    name="wechat_read_export_file",
    title="Read a file from an export",
    description=(
        "Read part of a file produced by wechat_start_export, by export id and file name (from "
        "wechat_export_status). Returns up to `max_chars` characters from `offset`; page with offset."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "export_id": {"type": "string"},
            "file": {"type": "string", "description": "File name from wechat_export_status, e.g. chat-01.txt."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "max_chars": {"type": "integer", "minimum": 1000, "maximum": 50000, "default": 20000},
        },
        "required": ["export_id", "file"],
    },
)
async def read_export_file(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    export_id = _check_export_id(arguments.get("export_id"))
    task_dir = task_dir_for(export_id)
    name = str(arguments.get("file") or "")
    listed = {f.get("name") for f in _read_manifest(task_dir).get("files") or []}
    if name not in listed:
        raise ToolError(f"No file {name!r} in export {export_id}; see wechat_export_status for names.")
    path = safe_export_file(task_dir, name)
    offset = int_arg(arguments, "offset", 0, 0, 10**10)
    max_chars = int_arg(arguments, "max_chars", 20000, 1000, 50000)
    text = path.read_text(encoding="utf-8", errors="replace")
    chunk = text[offset : offset + max_chars]
    more = offset + len(chunk) < len(text)
    footer = f"\n(more: call again with offset={offset + len(chunk)}; {len(text)} characters in total)" if more else ""
    return ToolResult(
        text=chunk + footer,
        structured={"export_id": export_id, "file": name, "offset": offset, "length": len(text), "has_more": more},
    )
