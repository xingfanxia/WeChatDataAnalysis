"""Background refresh of the activity index: one worker thread for all accounts.

- The first build of an account starts on first use (any insights request or
  agent tool), never at startup, so people who do not use this page pay
  nothing.
- Accounts that already have an index are refreshed shortly after startup,
  after standalone sync reports new data (debounced), and every
  `PERIODIC_SECONDS` (which also folds the day-old tail; see `builder.py`).
- Sync events come from `standalone_sync.STANDALONE_SYNC`. If that hook is
  missing or its API differs, the service falls back to polling.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..app_paths import get_output_databases_dir
from ..logging_config import get_logger
from . import store
from .builder import refresh_account

logger = get_logger(__name__)


def _env_seconds(name: str, default: float) -> float:
    try:
        return max(1.0, float(str(os.environ.get(name, "") or "").strip() or default))
    except ValueError:
        return default


DEBOUNCE_SECONDS = _env_seconds("WECHAT_TOOL_INSIGHTS_DEBOUNCE_S", 20.0)
STARTUP_DELAY_SECONDS = _env_seconds("WECHAT_TOOL_INSIGHTS_STARTUP_DELAY_S", 45.0)
PERIODIC_SECONDS = _env_seconds("WECHAT_TOOL_INSIGHTS_PERIODIC_S", 30 * 60.0)
POLL_SECONDS = _env_seconds("WECHAT_TOOL_INSIGHTS_POLL_S", 10 * 60.0)


@dataclass
class _Account:
    account_dir: Path
    running: bool = False
    phase: str = ""
    done: int = 0
    total: int = 0
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: str = ""
    last: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    # Scheduling.
    pending: bool = False
    pending_full: bool = False
    pending_snapshot: bool = False
    due_at: Optional[float] = None
    events_seen: int = 0


class InsightsService:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._accounts: dict[str, _Account] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop = False
        self._hook_token: Optional[str] = None
        self._hook = "not started"

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._worker, name="insights-index", daemon=True)
            self._thread.start()
        self._subscribe()
        self._schedule_existing()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=10.0)
        with self._cond:
            self._thread = None
        if self._hook_token:
            try:
                from ..standalone_sync import STANDALONE_SYNC

                STANDALONE_SYNC.unsubscribe(self._hook_token)
            except Exception:
                pass
            self._hook_token = None

    def _subscribe(self) -> None:
        if self._hook_token:
            return
        try:
            from ..standalone_sync import STANDALONE_SYNC

            self._hook_token = STANDALONE_SYNC.subscribe(self._on_sync_event, types={"messages", "databases"})
            self._hook = "sync events"
        except Exception as exc:  # hook absent or changed: poll instead
            self._hook = f"polling every {int(POLL_SECONDS)}s (sync events unavailable: {type(exc).__name__})"
            logger.info("[insights] sync event hook unavailable, polling instead: %s", exc)

    def _schedule_existing(self) -> None:
        try:
            dirs = [p for p in get_output_databases_dir().iterdir() if p.is_dir() and store.index_exists(p)]
        except OSError:
            dirs = []
        due = time.time() + STARTUP_DELAY_SECONDS
        with self._cond:
            for account_dir in dirs:
                acct = self._account(account_dir)
                acct.pending = True
                acct.reason = "startup"
                acct.due_at = due if acct.due_at is None else min(acct.due_at, due)
            self._cond.notify_all()

    # -- requests ------------------------------------------------------------
    def _account(self, account_dir: Path) -> _Account:
        key = str(Path(account_dir).resolve())
        acct = self._accounts.get(key)
        if acct is None:
            acct = _Account(account_dir=Path(account_dir))
            self._accounts[key] = acct
        return acct

    def request(self, account_dir: Path, *, full: bool = False, snapshot: bool = False, reason: str = "manual", delay: float = 0.0) -> None:
        self.start()
        due = time.time() + max(0.0, delay)
        with self._cond:
            acct = self._account(account_dir)
            acct.pending = True
            acct.pending_full = acct.pending_full or full
            acct.pending_snapshot = acct.pending_snapshot or snapshot
            acct.reason = reason
            acct.due_at = due if acct.due_at is None else min(acct.due_at, due)
            self._cond.notify_all()

    def ensure_index(self, account_dir: Path) -> None:
        """Start the first build if this account has no index yet."""

        if store.index_exists(account_dir) and store.get_meta_value(account_dir, "built_at"):
            self.start()
            return
        with self._cond:
            acct = self._account(account_dir)
            busy = acct.running or acct.pending
        if not busy:
            self.request(account_dir, reason="first use")

    def _on_sync_event(self, event: dict[str, Any]) -> None:
        account = str(event.get("account") or "").strip()
        if not account:
            return
        account_dir = get_output_databases_dir() / account
        if not store.index_exists(account_dir):
            return
        snapshot = event.get("type") == "databases" and any(
            str(name).lower().startswith("contact") for name in (event.get("databases") or [])
        )
        due = time.time() + DEBOUNCE_SECONDS
        with self._cond:
            acct = self._account(account_dir)
            acct.events_seen += 1
            acct.pending = True
            acct.pending_snapshot = acct.pending_snapshot or snapshot
            acct.due_at = due if acct.due_at is None else min(acct.due_at, due)
            acct.reason = "sync"
            self._cond.notify_all()

    # -- status --------------------------------------------------------------
    def state(self, account_dir: Path) -> dict[str, Any]:
        with self._cond:
            acct = self._accounts.get(str(Path(account_dir).resolve()))
            if acct is None:
                return {"status": "idle", "hook": self._hook}
            elapsed = time.time() - acct.started_at if acct.running and acct.started_at else None
            return {
                "status": "running" if acct.running else ("scheduled" if acct.pending else ("error" if acct.error else "idle")),
                "phase": acct.phase,
                "done": acct.done,
                "total": acct.total,
                "reason": acct.reason,
                "startedAt": int(acct.started_at) if acct.started_at else None,
                "finishedAt": int(acct.finished_at) if acct.finished_at else None,
                "elapsedSeconds": round(elapsed, 1) if elapsed is not None else None,
                "error": acct.error,
                "last": dict(acct.last),
                "dueInSeconds": max(0, int(acct.due_at - time.time())) if acct.pending and acct.due_at else None,
                "syncEventsSeen": acct.events_seen,
                "hook": self._hook,
            }

    # -- worker --------------------------------------------------------------
    def _next_job(self) -> tuple[Optional[_Account], float]:
        now = time.time()
        wait = POLL_SECONDS if self._hook_token is None else PERIODIC_SECONDS
        for acct in self._accounts.values():
            if acct.pending and acct.due_at is not None:
                if acct.due_at <= now:
                    return acct, 0.0
                wait = min(wait, acct.due_at - now)
            elif store.index_exists(acct.account_dir) and acct.finished_at:
                interval = POLL_SECONDS if self._hook_token is None else PERIODIC_SECONDS
                next_at = acct.finished_at + interval
                if next_at <= now:
                    acct.pending, acct.reason, acct.due_at = True, "periodic", now
                    return acct, 0.0
                wait = min(wait, next_at - now)
        return None, max(0.5, wait)

    def _worker(self) -> None:
        while True:
            with self._cond:
                if self._stop:
                    return
                acct, wait = self._next_job()
                if acct is None:
                    self._cond.wait(timeout=wait)
                    continue
                full, snapshot = acct.pending_full, acct.pending_snapshot
                acct.pending = acct.pending_full = acct.pending_snapshot = False
                acct.due_at = None
                acct.running, acct.error = True, ""
                acct.started_at, acct.phase, acct.done, acct.total = time.time(), "starting", 0, 0

            def progress(phase: str, done: int, total: int, _acct: _Account = acct) -> None:
                with self._cond:
                    _acct.phase, _acct.done, _acct.total = phase, done, total

            try:
                result = refresh_account(acct.account_dir, full=full, snapshot=True if snapshot else None, progress=progress)
                error = ""
            except Exception as exc:
                logger.exception("[insights] refresh failed account_dir=%s", acct.account_dir.name)
                result, error = {}, f"{type(exc).__name__}: {exc}"[:500]
            with self._cond:
                acct.running = False
                acct.finished_at = time.time()
                acct.error = error
                acct.last = {k: v for k, v in result.items() if k != "snapshot"} | (
                    {"snapshot": result["snapshot"]} if result.get("snapshot") else {}
                )
                acct.phase = "done" if not error else "error"


INSIGHTS = InsightsService()
