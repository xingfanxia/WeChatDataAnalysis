"""Keep an existing semantic index current after syncs (background, low priority).

Triggers:
- standalone-sync `messages` events in this backend (`standalone_sync/events.py`),
  which name the chats that received rows;
- when this backend gets no events (sync disabled here, or another backend
  leads the sync), a slow poll of the on-disk sync journal (also names chats)
  and of the message databases' mtimes (any other rewrite: a full incremental
  pass over all chats).

Rules: changes are debounced (quiet for `debounce`, or at most `max_delay`
after the first one), at most one update per account per `min_interval`,
never while another build of that account runs, and only for an existing,
compatible index: a first build or a full rebuild stays an explicit user
action. Updates run with 2 threads and longer pauses and lease the model with
`touch=False`, so they never keep it loaded (see `models.use_embedder`).
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..chat_helpers import _iter_message_db_paths, _list_decrypted_accounts, _resolve_account_dir, _should_keep_session
from ..logging_config import get_logger
from . import builder, models

logger = get_logger(__name__)

ENV_ENABLED = "WECHAT_TOOL_SEMANTIC_AUTO_UPDATE"
DEBOUNCE_SECONDS = 60.0
MAX_DELAY_SECONDS = 600.0
MIN_INTERVAL_SECONDS = 300.0
POLL_SECONDS = 300.0
AUTO_THREADS = 2
AUTO_PAUSE_SECONDS = 0.2
_JOURNAL_READ_LIMIT = 5000


@dataclass
class _Pending:
    first: float
    last: float
    usernames: Optional[set[str]] = field(default_factory=set)  # None: all chats
    trigger: str = "events"


def _ready(account_dir: Path) -> bool:
    spec = models.active_model()
    return models.is_downloaded(spec) and builder.index_compatible(account_dir, spec.key)


def _db_mtime(account_dir: Path) -> int:
    best = 0
    for path in _iter_message_db_paths(account_dir):
        try:
            best = max(best, path.stat().st_mtime_ns)
        except FileNotFoundError:
            continue
    return best


def _journal_head(account: str) -> tuple[str, int]:
    from ..standalone_sync import journal

    return journal.head(account)


def _journal_usernames(account: str, from_seq: int) -> Optional[set[str]]:
    from ..standalone_sync import journal

    rows = journal.read_from(account, from_seq, limit=_JOURNAL_READ_LIMIT)
    if len(rows) >= _JOURNAL_READ_LIMIT:
        return None  # too much happened: do a full incremental pass
    return {str(r.get("username") or "") for r in rows} - {""}


class AutoUpdater:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        debounce: float = DEBOUNCE_SECONDS,
        max_delay: float = MAX_DELAY_SECONDS,
        min_interval: float = MIN_INTERVAL_SECONDS,
        poll: float = POLL_SECONDS,
        accounts: Callable[[], list[str]] = _list_decrypted_accounts,
        resolve: Callable[[Optional[str]], Path] = _resolve_account_dir,
        ready: Callable[[Path], bool] = _ready,
        is_building: Callable[[Path], bool] = builder.is_building,
        start_build: Callable[[Path, builder.BuildOptions], Any] = builder.start_build,
        journal_head: Callable[[str], tuple[str, int]] = _journal_head,
        journal_usernames: Callable[[str, int], Optional[set[str]]] = _journal_usernames,
        db_mtime: Callable[[Path], int] = _db_mtime,
    ):
        self.clock = clock
        self.debounce, self.max_delay, self.min_interval, self.poll = debounce, max_delay, min_interval, poll
        self._accounts, self._resolve, self._ready = accounts, resolve, ready
        self._is_building, self._start_build = is_building, start_build
        self._journal_head, self._journal_usernames, self._db_mtime = journal_head, journal_usernames, db_mtime
        self._mu = threading.Lock()
        self._pending: dict[str, _Pending] = {}
        self._last_run: dict[str, float] = {}
        self._seen: dict[str, tuple[tuple[str, int], int]] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._token: Optional[str] = None

    # -- inputs -------------------------------------------------------------

    def notify(self, account: str, usernames: Optional[set[str]], *, trigger: str = "events") -> None:
        account = str(account or "").strip()
        if not account:
            return
        now = self.clock()
        with self._mu:
            item = self._pending.get(account)
            if item is None:
                item = self._pending[account] = _Pending(first=now, last=now, trigger=trigger)
            item.last = now
            if usernames is None or item.usernames is None:
                item.usernames = None
            else:
                item.usernames |= set(usernames)
        self._wake.set()

    def on_event(self, event: dict[str, Any]) -> None:
        """standalone-sync subscriber (runs on the sync thread: keep it short)."""

        if event.get("type") == "messages" and event.get("username"):
            self.notify(str(event.get("account") or ""), {str(event["username"])})

    def _signature(self, account: str, account_dir: Path) -> tuple[tuple[str, int], int]:
        return self._journal_head(account), self._db_mtime(account_dir)

    def check_sources(self) -> list[str]:
        """Fallback poll: notify accounts whose journal or databases changed."""

        changed: list[str] = []
        for account in self._accounts():
            try:
                account_dir = self._resolve(account)
                if not self._ready(account_dir):
                    continue
                current = self._signature(account, account_dir)
            except Exception:
                continue
            with self._mu:
                previous = self._seen.get(account)
                self._seen[account] = current
            if previous is None or previous == current:
                continue  # first sight is the baseline
            (old_epoch, old_seq), (epoch, seq) = previous[0], current[0]
            if seq != old_seq or epoch != old_epoch:
                start_seq = old_seq + 1 if epoch == old_epoch and seq > old_seq else 1
                names = self._journal_usernames(account, start_seq)
            else:
                names = None  # databases rewritten without journal rows
            self.notify(account, names, trigger="poll")
            changed.append(account)
        return changed

    # -- decisions ----------------------------------------------------------

    def tick(self) -> list[str]:
        """Start the updates that are due; returns their accounts."""

        now = self.clock()
        with self._mu:
            due = [
                (account, item)
                for account, item in self._pending.items()
                if (now - item.last >= self.debounce or now - item.first >= self.max_delay)
                and now - self._last_run.get(account, float("-inf")) >= self.min_interval
            ]
        started: list[str] = []
        for account, item in due:
            try:
                account_dir = self._resolve(account)
                ready = self._ready(account_dir)
            except Exception:
                ready = False
            if not ready:  # no index (first build is the user's call) or it needs a rebuild
                self._drop(account, item, skipped="no compatible index")
                continue
            if self._is_building(account_dir):
                continue  # retried on the next tick
            names = None
            if item.usernames is not None:
                names = tuple(sorted(u for u in item.usernames if _should_keep_session(u, include_official=False)))
                if not names:
                    self._drop(account, item, skipped="only excluded chats changed")
                    continue
            options = builder.BuildOptions(
                only_usernames=names, threads=AUTO_THREADS, pause_seconds=AUTO_PAUSE_SECONDS, auto=True
            )
            try:
                signature = self._signature(account, account_dir)
            except Exception:
                signature = None
            self._start_build(account_dir, options)
            with self._mu:
                if self._pending.get(account) is item:
                    del self._pending[account]
                if signature is not None:
                    self._seen[account] = signature  # the poll must not re-trigger this change
                self._last_run[account] = now
                self._status[account] = {
                    "lastRunAt": now,
                    "lastTrigger": item.trigger,
                    "lastChats": len(names) if names is not None else None,
                    "skipped": "",
                }
            started.append(account)
            logger.info("[semantic-search] auto update started trigger=%s chats=%s", item.trigger, len(names or ()) or "all")
        return started

    def _drop(self, account: str, item: _Pending, *, skipped: str) -> None:
        with self._mu:
            if self._pending.get(account) is item:
                del self._pending[account]
            self._status.setdefault(account, {})["skipped"] = skipped

    def status(self, account: str) -> dict[str, Any]:
        with self._mu:
            item = self._pending.get(account)
            info = dict(self._status.get(account) or {})
        return {
            "enabled": self.enabled(),
            "running": bool(self._thread and self._thread.is_alive()),
            "pending": item is not None,
            "pendingChats": None if item is None or item.usernames is None else len(item.usernames),
            "minIntervalSeconds": self.min_interval,
            **info,
        }

    # -- thread -------------------------------------------------------------

    @staticmethod
    def enabled() -> bool:
        return str(os.environ.get(ENV_ENABLED, "1")).strip().lower() not in {"0", "false", "no", "off"}

    def start(self) -> None:
        if not self.enabled() or (self._thread and self._thread.is_alive()):
            return
        from ..standalone_sync import STANDALONE_SYNC

        self._stop.clear()
        self._token = STANDALONE_SYNC.subscribe(self.on_event, types={"messages"})
        self._thread = threading.Thread(target=self._run, daemon=True, name="semantic-auto-update")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._token:
            from ..standalone_sync import STANDALONE_SYNC

            STANDALONE_SYNC.unsubscribe(self._token)
            self._token = None

    def _run(self) -> None:
        next_poll = self.clock()  # first pass records the baseline
        while not self._stop.is_set():
            try:
                if self.clock() >= next_poll:
                    self.check_sources()
                    next_poll = self.clock() + self.poll
                self.tick()
            except Exception:
                logger.exception("[semantic-search] auto update pass failed")
            with self._mu:
                waiting = bool(self._pending)
            self._wake.wait(timeout=5.0 if waiting else max(1.0, next_poll - self.clock()))
            self._wake.clear()


AUTO_UPDATER = AutoUpdater()
