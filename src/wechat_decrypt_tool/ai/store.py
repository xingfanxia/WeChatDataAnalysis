"""SQLite store under `<output dir>/ai/assistant.db`: conversations, tasks, task runs."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from .settings import ai_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT '',
    scope_json TEXT NOT NULL DEFAULT '{}',
    provider_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL DEFAULT '',
    model_content TEXT NOT NULL DEFAULT '',
    scope_json TEXT NOT NULL DEFAULT '{}',
    citations_json TEXT NOT NULL DEFAULT '[]',
    activity_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, seq);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    account TEXT NOT NULL DEFAULT '',
    scope_json TEXT NOT NULL DEFAULT '{}',
    provider_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    schedule_kind TEXT NOT NULL CHECK (schedule_kind IN ('daily', 'interval', 'manual')),
    daily_time TEXT NOT NULL DEFAULT '09:00',
    interval_hours INTEGER NOT NULL DEFAULT 24,
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at INTEGER,
    last_run_at INTEGER,
    last_status TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS task_runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    trigger TEXT NOT NULL DEFAULT 'schedule',
    status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error', 'cancelled')),
    answer TEXT NOT NULL DEFAULT '',
    citations_json TEXT NOT NULL DEFAULT '[]',
    activity_json TEXT NOT NULL DEFAULT '[]',
    error TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    started_at INTEGER NOT NULL,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_task_runs_task ON task_runs(task_id, started_at DESC);
"""

TASK_RUNS_KEPT = 50


def _now() -> int:
    return int(time.time())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Store:
    def __init__(self, path: Optional[Path] = None):
        self._path = path
        self._lock = threading.RLock()
        self._ready_for: Optional[Path] = None

    @property
    def path(self) -> Path:
        return self._path or (ai_dir() / "assistant.db")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        path = self.path
        with self._lock:
            conn = sqlite3.connect(str(path), timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            try:
                if self._ready_for != path:
                    conn.execute("PRAGMA journal_mode = WAL")
                    conn.executescript(SCHEMA)
                    self._ready_for = path
                yield conn
                conn.commit()
            finally:
                conn.close()

    # -- conversations -------------------------------------------------------

    @staticmethod
    def _conversation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "account": row["account"],
            "scope": _loads(row["scope_json"], {}),
            "provider_id": row["provider_id"],
            "model": row["model"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_conversation(self, *, title: str, account: str, scope: dict[str, Any], provider_id: str, model: str) -> dict[str, Any]:
        now = _now()
        cid = _new_id("c")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO conversations (id, title, account, scope_json, provider_id, model, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, title[:80] or "新对话", account, _dumps(scope), provider_id, model, now, now),
            )
        return self.get_conversation(cid) or {}

    def get_conversation(self, conversation_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return self._conversation(row) if row else None

    def list_conversations(self, query: str = "", limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM conversations"
        params: list[Any] = []
        if query.strip():
            sql += " WHERE title LIKE ? ESCAPE '\\'"
            escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._conversation(r) for r in rows]

    def update_conversation(self, conversation_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        allowed = {"title": "title", "scope": "scope_json", "provider_id": "provider_id", "model": "model", "account": "account"}
        sets, params = [], []
        for key, column in allowed.items():
            if key in fields and fields[key] is not None:
                value = fields[key]
                if key == "scope":
                    value = _dumps(value)
                if key == "title":
                    value = str(value).strip()[:80] or "新对话"
                sets.append(f"{column} = ?")
                params.append(value)
        sets.append("updated_at = ?")
        params.extend([_now(), conversation_id])
        with self._conn() as conn:
            conn.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_conversation(conversation_id)

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._conn() as conn:
            cursor = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        return cursor.rowcount > 0

    # -- messages ------------------------------------------------------------

    @staticmethod
    def _message(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "conversation_id": row["conversation_id"],
            "role": row["role"],
            "content": row["content"],
            "model_content": row["model_content"],
            "scope": _loads(row["scope_json"], {}),
            "citations": _loads(row["citations_json"], []),
            "activity": _loads(row["activity_json"], []),
            "status": row["status"],
            "error": row["error"],
            "model": row["model"],
            "meta": _loads(row["meta_json"], {}),
            "created_at": row["created_at"],
        }

    def add_message(self, conversation_id: str, *, role: str, content: str, model_content: str = "", scope: Optional[dict[str, Any]] = None,
                    citations: Optional[list[Any]] = None, activity: Optional[list[Any]] = None, status: str = "ok",
                    error: str = "", model: str = "", meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        mid = _new_id("m")
        now = _now()
        with self._conn() as conn:
            seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE conversation_id = ?", (conversation_id,)).fetchone()[0]
            conn.execute(
                "INSERT INTO messages (id, conversation_id, seq, role, content, model_content, scope_json, citations_json,"
                " activity_json, status, error, model, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, conversation_id, seq, role, content, model_content, _dumps(scope or {}), _dumps(citations or []),
                 _dumps(activity or []), status, error, model, _dumps(meta or {}), now),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        return self._message(row)

    def list_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq", (conversation_id,)).fetchall()
        return [self._message(r) for r in rows]

    # -- tasks ---------------------------------------------------------------

    @staticmethod
    def _task(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "prompt": row["prompt"],
            "account": row["account"],
            "scope": _loads(row["scope_json"], {}),
            "provider_id": row["provider_id"],
            "model": row["model"],
            "schedule_kind": row["schedule_kind"],
            "daily_time": row["daily_time"],
            "interval_hours": row["interval_hours"],
            "enabled": bool(row["enabled"]),
            "next_run_at": row["next_run_at"],
            "last_run_at": row["last_run_at"],
            "last_status": row["last_status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    _TASK_COLUMNS = {
        "name": "name", "prompt": "prompt", "account": "account", "scope": "scope_json", "provider_id": "provider_id",
        "model": "model", "schedule_kind": "schedule_kind", "daily_time": "daily_time", "interval_hours": "interval_hours",
        "enabled": "enabled", "next_run_at": "next_run_at", "last_run_at": "last_run_at", "last_status": "last_status",
    }

    @staticmethod
    def _task_value(key: str, value: Any) -> Any:
        if key == "scope":
            return _dumps(value or {})
        if key == "enabled":
            return 1 if value else 0
        return value

    def create_task(self, fields: dict[str, Any]) -> dict[str, Any]:
        tid = _new_id("t")
        now = _now()
        columns = ["id", "created_at", "updated_at"]
        values: list[Any] = [tid, now, now]
        for key, column in self._TASK_COLUMNS.items():
            if key in fields:
                columns.append(column)
                values.append(self._task_value(key, fields[key]))
        with self._conn() as conn:
            conn.execute(
                f"INSERT INTO tasks ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", values
            )
        return self.get_task(tid) or {}

    def update_task(self, task_id: str, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
        sets, params = [], []
        for key, column in self._TASK_COLUMNS.items():
            if key in fields:
                sets.append(f"{column} = ?")
                params.append(self._task_value(key, fields[key]))
        if not sets:
            return self.get_task(task_id)
        sets.append("updated_at = ?")
        params.extend([_now(), task_id])
        with self._conn() as conn:
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._task(row) if row else None

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC").fetchall()
        return [self._task(r) for r in rows]

    def delete_task(self, task_id: str) -> bool:
        with self._conn() as conn:
            cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cursor.rowcount > 0

    def due_tasks(self, now: int) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE enabled = 1 AND schedule_kind != 'manual'"
                " AND next_run_at IS NOT NULL AND next_run_at <= ? ORDER BY next_run_at",
                (now,),
            ).fetchall()
        return [self._task(r) for r in rows]

    # -- task runs -----------------------------------------------------------

    @staticmethod
    def _run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "trigger": row["trigger"],
            "status": row["status"],
            "answer": row["answer"],
            "citations": _loads(row["citations_json"], []),
            "activity": _loads(row["activity_json"], []),
            "error": row["error"],
            "model": row["model"],
            "meta": _loads(row["meta_json"], {}),
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def start_run(self, task_id: str, trigger: str) -> dict[str, Any]:
        rid = _new_id("r")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO task_runs (id, task_id, trigger, status, started_at) VALUES (?, ?, ?, 'running', ?)",
                (rid, task_id, trigger, _now()),
            )
        return self.get_run(rid) or {}

    def finish_run(self, run_id: str, *, status: str, answer: str = "", citations: Optional[list[Any]] = None,
                   activity: Optional[list[Any]] = None, error: str = "", model: str = "", meta: Optional[dict[str, Any]] = None) -> None:
        now = _now()
        with self._conn() as conn:
            conn.execute(
                "UPDATE task_runs SET status = ?, answer = ?, citations_json = ?, activity_json = ?, error = ?, model = ?,"
                " meta_json = ?, finished_at = ? WHERE id = ?",
                (status, answer, _dumps(citations or []), _dumps(activity or []), error, model, _dumps(meta or {}), now, run_id),
            )
            row = conn.execute("SELECT task_id FROM task_runs WHERE id = ?", (run_id,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE tasks SET last_run_at = ?, last_status = ? WHERE id = ?", (now, status, row["task_id"])
                )
                # Keep the history bounded.
                conn.execute(
                    "DELETE FROM task_runs WHERE task_id = ? AND id NOT IN ("
                    " SELECT id FROM task_runs WHERE task_id = ? ORDER BY started_at DESC LIMIT ?)",
                    (row["task_id"], row["task_id"], TASK_RUNS_KEPT),
                )

    def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone()
        return self._run(row) if row else None

    def list_runs(self, task_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM task_runs WHERE task_id = ? ORDER BY started_at DESC, rowid DESC LIMIT ?", (task_id, limit)
            ).fetchall()
        return [self._run(r) for r in rows]

    def mark_stale_runs(self) -> int:
        """Runs left 'running' by a previous process are recorded as interrupted."""

        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE task_runs SET status = 'error', error = '应用在运行中途退出，本次未完成。', finished_at = ?"
                " WHERE status = 'running'",
                (_now(),),
            )
        return cursor.rowcount


STORE = Store()
