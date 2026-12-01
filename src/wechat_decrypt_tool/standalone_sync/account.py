"""One account's sync: mirrors, publishing, change events and health.

`StandaloneSyncService` (service.py) owns threads, watching and requests and
calls `AccountSync.sync()` once per cycle for each configured account.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no flock; one backend per data dir there
    fcntl = None  # type: ignore[assignment]

from ..database_filters import should_skip_source_database
from ..logging_config import get_logger
from .changes import (
    changed_sessions,
    is_message_db,
    message_events,
    message_table_maxima,
    refresh_session_last_message,
    session_snapshot,
)
from . import journal
from .archive import retention_enabled
from .events import EventHub
from .mirror import DatabaseMirror, SourceBusyError, SourceNotReadyError, source_signature
from .publish import OutputBusyError, publish_mirror
from .retention import RetentionBook, flag_retained_previews
from .search_index import IndexChange, SearchIndexFollower
from .sqlcipher import KeyCache, KeyMismatchError

logger = get_logger(__name__)

ERROR_TEXT = {
    "missing_key": "当前账号缺少数据库密钥，请先获取密钥",
    "invalid_key_format": "数据库密钥格式无效（应为 64 位十六进制）",
    "db_storage_missing": "找不到微信数据目录 db_storage",
    "key_mismatch": "数据库密钥与微信数据库不匹配（微信重新登录后需要重新获取密钥）",
    "source_busy": "微信正在写入数据库，稍后自动重试",
    "output_busy": "已解密数据库正被其他操作占用，稍后自动重试",
    "sync_failed": "同步失败",
    "disabled": "实时同步已关闭（WECHAT_TOOL_STANDALONE_SYNC=0）",
}
CONFIG_ERRORS = {"missing_key", "invalid_key_format", "db_storage_missing", "key_mismatch"}
_KEY_RECHECK_SECONDS = 600.0
# Transient failures (WeChat mid-write, output locked) only count as unhealthy
# when they persist; a single busy read is retried a second later.
_UNHEALTHY_AFTER_FAILURES = 5
_UNHEALTHY_AFTER_SECONDS = 60.0


def discover_sources(db_storage: Path) -> dict[str, Path]:
    """Live databases by output file name (flat, like the decrypt flow)."""

    out: dict[str, Path] = {}
    for path in sorted(Path(db_storage).rglob("*.db")):
        if should_skip_source_database(path.name) or not path.is_file():
            continue
        if path.name in out:
            logger.warning("[standalone-sync] duplicate database name skipped: %s", path.name)
            continue
        out[path.name] = path
    return out


def _output_stat(output: Path) -> Optional[list[int]]:
    try:
        st = output.stat()
    except FileNotFoundError:
        return None
    return [int(st.st_size), int(st.st_mtime_ns), int(st.st_ino)]


@dataclass
class AccountConfig:
    name: str
    account_dir: Path
    db_storage: Optional[Path]
    key_hex: str
    error_code: str = ""


class AccountSync:
    def __init__(
        self, name: str, state_dir: Path, events: EventHub, stop: threading.Event,
        index: Optional[SearchIndexFollower] = None,
    ) -> None:
        self.name = name
        self.state_dir = Path(state_dir)
        self.events = events
        self._stop = stop
        self.index = index
        self.retention = RetentionBook(self.state_dir)
        self.config: Optional[AccountConfig] = None
        self.keys: Optional[KeyCache] = None
        self.key_fp = ""
        self.key_invalid_at = 0.0
        self.mirrors: dict[str, DatabaseMirror] = {}
        self.published: dict[str, dict] = self._load_published()
        self.table_max: dict[str, dict[str, int]] = {}
        self.sessions: Optional[dict[str, tuple]] = None
        self.running = False
        self.last_run_at = 0
        self.last_success_at = 0
        self.last_error = ""
        self.last_error_code = ""
        self.consecutive_failures = 0
        self.catch_up_done = False
        self.last_run: dict[str, Any] = {}
        self.lock_fd: Optional[int] = None
        self.follower = False

    # -- leadership --------------------------------------------------------
    def _load_published(self) -> dict[str, dict]:
        try:
            raw = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8")).get("published", {})
        except Exception:
            return {}
        return {k: v for k, v in raw.items() if isinstance(v, dict)}

    def lead(self) -> bool:
        """One syncer per account and data dir; other backends just read."""

        if self.lock_fd is not None or fcntl is None:
            return True
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.state_dir / "sync.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            if not self.follower:
                logger.info("[standalone-sync] another backend is syncing account=%s; following", self.name)
            self.follower = True
            return False
        self.lock_fd = fd
        if self.follower:
            # The previous leader changed mirrors and outputs: start from disk.
            self.mirrors.clear()
            self.table_max.clear()
            self.retention.reset()
            self.sessions = None
            self.published = self._load_published()
            self.follower = False
        return True

    def release(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    # -- one cycle -----------------------------------------------------------
    def fail(self, code: str, detail: str = "") -> bool:
        """Record a failure. Returns True when it is transient and worth a quick retry."""

        self.last_error_code = code
        text = ERROR_TEXT.get(code, ERROR_TEXT["sync_failed"])
        self.last_error = f"{text}：{detail}" if detail and code == "sync_failed" else text
        self.consecutive_failures += 1
        return code not in CONFIG_ERRORS

    def sync(self, config: AccountConfig, trigger: str, *, force_full: bool, manual: bool) -> bool:
        """Sync once. Returns True when a quick retry is wanted."""

        self.config = config
        now = time.time()
        if config.error_code:
            return self.fail(config.error_code)
        if not self.lead():
            return False
        key_fp = hashlib.sha256(config.key_hex.lower().encode()).hexdigest()[:16]
        if self.key_fp != key_fp or self.keys is None:
            self.keys = KeyCache(config.key_hex)
            self.key_fp = key_fp
            self.key_invalid_at = 0.0
        elif self.key_invalid_at and not manual and now - self.key_invalid_at < _KEY_RECHECK_SECONDS:
            return False  # same wrong key: do not retry on every file event
        elif self.key_invalid_at:
            self.keys = KeyCache(config.key_hex)

        self.running = True
        self.last_run_at = int(now * 1000)
        try:
            return self._sync(config, trigger, force_full=force_full, started=time.perf_counter())
        finally:
            self.running = False

    def _sync(self, config: AccountConfig, trigger: str, *, force_full: bool, started: float) -> bool:
        assert config.db_storage is not None and self.keys is not None
        mirror_dir = self.state_dir / "mirror"
        tmp_dir = self.state_dir / "tmp"
        mirror_dir.mkdir(parents=True, exist_ok=True)
        account_dir = config.account_dir
        if not account_dir.exists():
            account_dir.mkdir(parents=True, exist_ok=True)
            (account_dir / "_source.json").write_text(
                json.dumps({"db_storage_path": str(config.db_storage), "wxid_dir": str(config.db_storage.parent)},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        to_publish: list[str] = []
        transient: list[str] = []
        pages = rebuilt = 0
        details: list[dict[str, Any]] = []
        for name, source in discover_sources(config.db_storage).items():
            if self._stop.is_set():
                return False
            mirror = self.mirrors.get(name)
            if mirror is None or mirror.source != source:
                mirror = self.mirrors[name] = DatabaseMirror(name, source, mirror_dir, tmp_dir)
            try:
                if force_full or not mirror.is_current():
                    track = is_message_db(name) and retention_enabled()
                    update = mirror.update(self.keys, force_full=force_full, track_rows=track)
                    self.retention.note_touched(name, update.touched_rows)
                    pages += update.changed_pages
                    rebuilt += int(update.rebuilt)
                    if update.changed:
                        details.append({"name": name, "pages": update.changed_pages, "walFrames": update.wal_frames,
                                        "rebuilt": update.rebuilt, "ms": update.elapsed_ms})
                if self._needs_publish(mirror, account_dir / name):
                    to_publish.append(name)
            except KeyMismatchError:
                self.key_invalid_at = time.time()
                logger.warning("[standalone-sync] db key does not match account=%s db=%s", self.name, name)
                return self.fail("key_mismatch")
            except SourceNotReadyError:
                continue
            except (SourceBusyError, ValueError, OSError) as exc:
                transient.append(name)
                logger.info("[standalone-sync] source not stable, will retry db=%s error=%s", name, type(exc).__name__)

        mirror_ms = (time.perf_counter() - started) * 1000.0
        busy_outputs: list[str] = []
        published, new_messages = self._publish(config, to_publish, trigger, busy_outputs)
        transient.extend(busy_outputs)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        self.last_run = {
            "trigger": trigger,
            "elapsedMs": elapsed_ms,
            "mirrorMs": round(mirror_ms, 1),
            "publishMs": round(elapsed_ms - mirror_ms, 1),
            "changedDatabases": len(to_publish),
            "publishedDatabases": len(published),
            "changedPages": pages,
            "rebuiltDatabases": rebuilt,
            "newMessages": new_messages,
            "retrying": sorted(transient),
            "catchUp": not self.catch_up_done,
            "databases": details[:40],
        }
        if published or rebuilt:
            logger.info(
                "[standalone-sync] account=%s trigger=%s published=%s pages=%s rebuilt=%s new_messages=%s "
                "elapsed_ms=%s mirror_ms=%s publish_ms=%s",
                self.name, trigger, len(published), pages, rebuilt, new_messages, elapsed_ms,
                self.last_run["mirrorMs"], self.last_run["publishMs"],
            )
        if self.index is not None and not self.catch_up_done:
            self.index.submit(config.account_dir, [])  # first cycle: let the index reconcile what it misses
        if transient:
            return self.fail("output_busy" if busy_outputs else "source_busy")
        self.consecutive_failures = 0
        self.last_error = ""
        self.last_error_code = ""
        self.last_success_at = int(time.time() * 1000)
        self.catch_up_done = True
        return False

    def _needs_publish(self, mirror: DatabaseMirror, output: Path) -> bool:
        """Mirror content not yet published, or the output was replaced/edited by someone else."""

        if not mirror.is_valid():
            return False
        record = self.published.get(mirror.name) or {}
        current = _output_stat(output)
        return current is None or record.get("generation") != mirror.generation or record.get("output") != current

    # -- publish + events ------------------------------------------------------
    def _publish(self, config: AccountConfig, names: list[str], trigger: str, busy: list[str]) -> tuple[list[str], int]:
        if not names:
            return [], 0
        account_dir = config.account_dir
        order = sorted(names, key=lambda n: (0 if is_message_db(n) else 2 if n == "session.db" else 1, n))
        before_max = {
            n: self.table_max[n] if n in self.table_max else message_table_maxima(account_dir / n)
            for n in order
            if is_message_db(n)
        }
        if "session.db" in order and self.sessions is None:
            self.sessions = session_snapshot(account_dir / "session.db")
        published: list[str] = []
        archived = 0
        retain = retention_enabled()
        index_changes: list[IndexChange] = []
        for name in order:
            mirror = self.mirrors[name]
            kept = self.retention.archive(account_dir, name, mirror.path) if retain and is_message_db(name) else None
            keep_sessions = (
                self.retention.sessions_to_keep(account_dir, self.sessions or {}, mirror.path)
                if retain and name == "session.db" else None
            )
            try:
                result = publish_mirror(mirror.path, account_dir / name, retention=retain, retain_sessions=keep_sessions)
            except OutputBusyError as exc:
                busy.append(name)
                logger.info("[standalone-sync] output busy, will retry db=%s: %s", name, exc)
                continue
            archived += result.archived_rows if name == "sns.db" else 0
            if name == "session.db":
                self.retention.retained_sessions = result.retained_sessions
            if kept is not None:
                index_changes += self.retention.published(account_dir, name, *kept)
                if kept[0].archive:
                    self.events.publish({"type": "archived", "account": self.name, "database": name,
                                         "rows": sum(len(v) for v in kept[0].archived_rows.values()),
                                         "droppedTables": len(kept[0].dropped_tables),
                                         "edits": sum(len(v) for v in kept[0].history_rows.values()),
                                         "ts": int(time.time() * 1000)})
            published.append(name)

        catch_up = not self.catch_up_done
        sessions_changed: list[str] = []
        if "session.db" in published:
            after_sessions = session_snapshot(account_dir / "session.db")
            sessions_changed = changed_sessions(self.sessions or {}, after_sessions)
            self.sessions = after_sessions
        events: list[dict[str, Any]] = []
        for name in published:
            if not is_message_db(name):
                continue
            after = message_table_maxima(account_dir / name)
            events.extend(
                message_events(
                    account=self.name,
                    db_name=name,
                    db_path=account_dir / name,
                    before=before_max.get(name, {}),
                    after=after,
                    known_usernames=(self.sessions or {}).keys(),
                    catch_up=catch_up,
                )
            )
            self.table_max[name] = after
        affected = {e["username"] for e in events if e.get("username")} | set(sessions_changed)
        if affected:
            try:
                refresh_session_last_message(account_dir, affected)
                flag_retained_previews(account_dir / "session.db")
            except Exception:
                logger.exception("[standalone-sync] session preview refresh failed account=%s", self.name)
        self._record_published(account_dir, published, preview_written=bool(affected))

        # Journal first: a waiter woken by the in-process event reads it.
        if events:
            journal.append(self.name, events)
        if self.index is not None:
            index_changes += [
                IndexChange("add", e["database"], e["table"], e["username"], after_id=e["fromLocalId"], to_id=e["toLocalId"])
                for e in events if e.get("username")
            ]
            self.index.submit(account_dir, index_changes)
        now_ms = int(time.time() * 1000)
        for event in events:
            self.events.publish(event)
        if sessions_changed:
            self.events.publish({"type": "sessions", "account": self.name, "usernames": sessions_changed,
                                 "catchUp": catch_up, "ts": now_ms})
        if published:
            self.events.publish({"type": "databases", "account": self.name, "databases": published,
                                 "trigger": trigger, "catchUp": catch_up, "ts": now_ms})
        if "sns.db" in published:
            self._notify_sns(account_dir, archived)
        return published, sum(int(e.get("count") or 0) for e in events)

    def _record_published(self, account_dir: Path, published: list[str], *, preview_written: bool) -> None:
        # Stats are taken after our own preview write, so it is not mistaken
        # for an external change.
        for name in {*published, *(["session.db"] if preview_written else [])}:
            mirror = self.mirrors.get(name)
            current = _output_stat(account_dir / name)
            if mirror is None or current is None:
                continue
            if name in published:
                self.published[name] = {"generation": mirror.generation, "output": current}
            elif name in self.published:  # in-place preview write only; content generation unchanged
                self.published[name] = {**self.published[name], "output": current}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / "state.json"
        tmp = path.with_name(".state.json.tmp")
        tmp.write_text(json.dumps({"published": self.published}), encoding="utf-8")
        os.replace(tmp, path)

    def _notify_sns(self, account_dir: Path, archived: int) -> None:
        try:
            from ..routers.sns import _build_sns_snapshot_status
            from ..sns_realtime_autosync import SNS_REALTIME_AUTOSYNC

            SNS_REALTIME_AUTOSYNC.publish_external_event(self.name, {
                "type": "change", "account": self.name, "sourceRevision": 0, "reason": "standalone_sync",
                "status": "ok", "snapshotVersion": str(_build_sns_snapshot_status(account_dir).get("version") or ""),
                "snapshotChanged": True, "changed": 0, "highwaterAdvanced": False, "scanned": 0,
                "archivedRows": int(archived), "timestamp": int(time.time() * 1000),
            })
        except Exception:
            logger.exception("[standalone-sync] SNS change notification failed account=%s", self.name)

    # -- health ------------------------------------------------------------------
    def health_reason(self) -> str:
        if self.config is None:
            return ""
        if self.last_error_code in CONFIG_ERRORS:
            return self.last_error
        now_ms = time.time() * 1000
        stale_ms = now_ms - (self.last_success_at or self.last_run_at or now_ms)
        if self.consecutive_failures >= _UNHEALTHY_AFTER_FAILURES and stale_ms > _UNHEALTHY_AFTER_SECONDS * 1000:
            return self.last_error or ERROR_TEXT["sync_failed"]
        return ""

    def status(self) -> dict[str, Any]:
        config = self.config
        assert config is not None
        databases = []
        pending_since = 0.0
        for db_name, mirror in sorted(self.mirrors.items()):
            current = source_signature(mirror.source)
            synced = mirror.synced_signature
            if synced != current:
                mtimes = [part[1] for part in current if part]
                if mtimes:
                    oldest = min(mtimes) / 1e9
                    pending_since = oldest if not pending_since else min(pending_since, oldest)
            databases.append({"name": db_name, "pages": mirror.page_count, "current": synced == current})
        reason = self.health_reason()
        state = "running" if self.running else ("error" if reason else ("follower" if self.follower else "idle"))
        return {
            "account": self.name,
            "configured": True,
            "state": state,
            "dbStoragePath": str(config.db_storage or ""),
            "keyPresent": bool(config.key_hex),
            "keyValid": False if self.key_invalid_at else (True if self.last_success_at else None),
            "lastRunAt": self.last_run_at,
            "lastSuccessAt": self.last_success_at,
            "lastError": self.last_error,
            "lastErrorCode": self.last_error_code,
            "consecutiveFailures": self.consecutive_failures,
            "healthy": not reason,
            "catchUpDone": self.catch_up_done,
            "pendingChanges": bool(pending_since),
            "lagSeconds": round(max(0.0, time.time() - pending_since), 1) if pending_since else 0.0,
            "databasesSynced": sum(1 for d in databases if d["current"]),
            "databasesTotal": len(databases),
            "databases": databases,
            "lastRun": dict(self.last_run),
            "retention": self.retention.status(config.account_dir, enabled=retention_enabled()),
            "searchIndex": self.index.status(self.name) if self.index is not None else {"state": "off"},
            "journal": dict(zip(("epoch", "lastSeq"), journal.head(self.name))),
        }
