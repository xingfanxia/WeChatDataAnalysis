"""Standalone sync service.

One worker thread keeps every configured account's decrypted databases in
`output/databases/<account>/` equal to WeChat's live encrypted databases:

1. a file watcher (FSEvents through `watchfiles`) or a slow poll wakes the
   worker;
2. for each live database whose main/WAL signature changed, the private
   mirror is patched page by page (`mirror.py`);
3. changed mirrors are published into the output directory (`publish.py`),
   message databases first and `session.db` last;
4. new message rows and SessionTable changes become events (`events.py`)
   and refresh the app's session preview cache (`changes.py`).

Per-account work lives in `account.py`. Nothing here writes to WeChat's
directory or loads upstream's native core.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..account_source_policy import load_account_source_metadata, source_metadata_prefers_decrypted_snapshot
from ..app_paths import get_output_dir
from ..logging_config import get_logger
from ..standalone import is_standalone
from . import runtime
from .account import ERROR_TEXT, AccountConfig, AccountSync
from .events import EventHub
from .search_index import SearchIndexFollower

logger = get_logger(__name__)


def _env_float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(str(os.environ.get(name, "") or "").strip() or default)
    except ValueError:
        value = default
    return max(low, min(high, value))


def _enabled() -> bool:
    return str(os.environ.get("WECHAT_TOOL_STANDALONE_SYNC", "1") or "").strip().lower() not in {"0", "false", "off", "no"}


def _is_source_change(_change: Any, path: str) -> bool:
    name = os.path.basename(path).lower()
    return (name.endswith(".db") or name.endswith(".db-wal")) and "_fts.db" not in name


@dataclass
class _Request:
    account: Optional[str]
    full: bool
    done: threading.Event = field(default_factory=threading.Event)


class StandaloneSyncService:
    def __init__(self) -> None:
        self.events = EventHub()
        self._mu = threading.RLock()
        self._cycle_lock = threading.Lock()
        self._accounts: dict[str, AccountSync] = {}
        self._requests: list[_Request] = []
        self._trigger = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._watchers: dict[str, threading.Thread] = {}
        self._watch_failed = False
        self._retry_soon = False
        self._disabled = False
        self._index = SearchIndexFollower(self._stop)

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if not is_standalone():
            return
        runtime.set_active(True)
        if not _enabled():
            self._disabled = True
            logger.info(
                "[standalone-sync] disabled by WECHAT_TOOL_STANDALONE_SYNC=0: this backend will not sync or write "
                "the output databases; reads use the existing sqlite"
            )
            return
        with self._mu:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._worker, name="standalone-sync", daemon=True)
            self._thread.start()
        logger.info("[standalone-sync] started")

    def stop(self) -> None:
        self._stop.set()
        self._trigger.set()
        with self._mu:
            threads = [t for t in (self._thread, *self._watchers.values()) if t is not None]
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5.0)
        with self._mu:
            self._thread = None
            self._watchers.clear()
            pending, self._requests = self._requests, []
            accounts = list(self._accounts.values())
        for request in pending:
            request.done.set()
        for acct in accounts:
            acct.release()
        runtime.set_active(False)

    def subscribe(self, callback, *, account: Optional[str] = None, types=None) -> str:
        return self.events.subscribe(callback, account=account, types=types)

    def unsubscribe(self, token: str) -> None:
        self.events.unsubscribe(token)

    # -- requests and the worker -----------------------------------------
    @property
    def disabled(self) -> bool:
        """True after `start()` on a backend started with WECHAT_TOOL_STANDALONE_SYNC=0."""
        return self._disabled

    def run_now(self, account: Optional[str] = None, *, full: bool = False, wait: bool = True, timeout: float = 120.0) -> bool:
        """Sync now. Returns False when `wait` timed out.

        A backend started with WECHAT_TOOL_STANDALONE_SYNC=0 never syncs or writes
        the output databases, so this returns at once without a cycle.
        """

        if self._disabled:
            return True
        request = _Request(account=str(account or "").strip() or None, full=bool(full))
        with self._mu:
            worker_alive = self._thread is not None and self._thread.is_alive()
            if worker_alive:
                self._requests.append(request)
        if not worker_alive:
            self._run_cycle("manual", [request])
            return True
        self._trigger.set()
        return request.done.wait(timeout) if wait else True

    def _worker(self) -> None:
        try:
            self._run_cycle("startup", [])
            while not self._stop.is_set():
                fired = self._trigger.wait(timeout=self._poll_interval())
                if self._stop.is_set():
                    break
                self._trigger.clear()
                with self._mu:
                    requests, self._requests = self._requests, []
                trigger = "manual" if requests else ("watch" if fired else "poll")
                self._run_cycle(trigger, requests)
        except Exception:
            logger.exception("[standalone-sync] worker crashed")

    def _poll_interval(self) -> float:
        if self._retry_soon:
            return 1.0
        if self._watch_failed or not self._watchers:
            return _env_float("WECHAT_TOOL_STANDALONE_SYNC_POLL_FALLBACK_SECONDS", 2.0, 0.5, 60.0)
        return _env_float("WECHAT_TOOL_STANDALONE_SYNC_POLL_SECONDS", 30.0, 2.0, 3600.0)

    def _run_cycle(self, trigger: str, requests: list[_Request]) -> None:
        with self._cycle_lock:
            retry = False
            configs = self._safe_configs()
            if threading.current_thread() is self._thread:  # inline `run_now` calls do not start watchers
                self._ensure_watchers(configs)
            for config in configs:
                if self._stop.is_set():
                    break
                wanted = [r for r in requests if r.account in (None, config.name)]
                acct = self._account(config.name)
                try:
                    retry = acct.sync(config, trigger, force_full=any(r.full for r in wanted), manual=bool(wanted)) or retry
                except Exception as exc:
                    logger.exception("[standalone-sync] account sync failed account=%s", config.name)
                    retry = acct.fail("sync_failed", type(exc).__name__) or retry
            self._retry_soon = retry
        for request in requests:
            request.done.set()

    # -- watching --------------------------------------------------------
    def _ensure_watchers(self, configs: list[AccountConfig]) -> None:
        roots = {str(c.db_storage) for c in configs if c.db_storage is not None and not c.error_code}
        with self._mu:
            for root in roots - set(self._watchers):
                thread = threading.Thread(target=self._watch, args=(root,), name="standalone-sync-watch", daemon=True)
                self._watchers[root] = thread
                thread.start()

    def _watch(self, root: str) -> None:
        try:
            from watchfiles import watch

            for _changes in watch(
                root,
                watch_filter=_is_source_change,
                debounce=2000,
                step=300,
                stop_event=self._stop,
                recursive=True,
                raise_interrupt=False,
            ):
                if self._stop.is_set():
                    return
                self._trigger.set()
        except Exception as exc:
            if not self._stop.is_set():
                self._watch_failed = True
                logger.warning("[standalone-sync] file watcher unavailable, polling instead: %s", type(exc).__name__)

    # -- configuration ---------------------------------------------------
    def _resolve_configs(self) -> list[AccountConfig]:
        from ..chat_accounts import list_chat_account_contexts
        from ..key_store import get_account_keys_from_store

        configs: list[AccountConfig] = []
        roots: set[str] = set()
        for ctx in list_chat_account_contexts():
            if ctx.has_decrypted_dbs and source_metadata_prefers_decrypted_snapshot(
                load_account_source_metadata(ctx.account_dir)
            ):
                continue  # imported archive: never overwrite it with this computer's WeChat data
            storage_text = ctx.db_storage_path
            if not storage_text:
                continue
            storage = Path(storage_text).expanduser()
            if str(storage) in roots:
                continue
            roots.add(str(storage))
            key = str((get_account_keys_from_store(ctx.name) or {}).get("db_key") or "").strip()
            code = ""
            if not key:
                code = "missing_key"
            elif len(key) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in key):
                code = "invalid_key_format"
            elif not storage.is_dir():
                code = "db_storage_missing"
            configs.append(AccountConfig(ctx.name, Path(ctx.account_dir), storage, key, code))
        return configs

    def _safe_configs(self) -> list[AccountConfig]:
        try:
            return self._resolve_configs()
        except Exception:
            logger.exception("[standalone-sync] account discovery failed")
            return []

    def _account(self, name: str) -> AccountSync:
        with self._mu:
            acct = self._accounts.get(name)
            if acct is None:
                acct = AccountSync(
                    name, get_output_dir() / "standalone_sync" / name, self.events, self._stop, index=self._index
                )
                self._accounts[name] = acct
            return acct

    # -- status ----------------------------------------------------------
    def _configured(self, name: str) -> Optional[AccountSync]:
        with self._mu:
            acct = self._accounts.get(name)
        return acct if acct is not None and acct.config is not None else None

    def health_reason(self, account: Optional[str] = None) -> str:
        """Empty when reads are fresh (or nothing is configured); else why not."""

        if self._disabled:
            return ERROR_TEXT["disabled"]
        with self._mu:
            if account:
                accounts = [self._accounts[account]] if account in self._accounts else []
            else:
                accounts = list(self._accounts.values())
        return next((reason for reason in (a.health_reason() for a in accounts) if reason), "")

    def account_status(self, name: str) -> dict[str, Any]:
        acct = self._configured(name)
        if acct is None:
            return {"account": name, "configured": False, "state": "disabled" if self._disabled else "unconfigured"}
        return acct.status()

    def status(self) -> dict[str, Any]:
        with self._mu:
            names = sorted(self._accounts)
            worker = bool(self._thread is not None and self._thread.is_alive())
        return {
            "standalone": is_standalone(),
            "active": runtime.sync_owns_reads(),
            "enabled": not self._disabled,
            "running": worker,
            "watcher": "polling" if (self._watch_failed or not self._watchers) else "fsevents",
            "accounts": [self.account_status(n) for n in names],
        }

    def realtime_status(self, account_dir: Path) -> dict[str, Any]:
        """`/api/chat/realtime/status` payload in standalone mode."""

        name = Path(account_dir).name
        status = self.account_status(name)
        reason = self.health_reason(name)
        if not status.get("configured") and not self._disabled:
            # Asked before the first cycle registered the account: decide from config.
            config = next((c for c in self._safe_configs() if c.name == name), None)
            if config is not None:
                status = {**status, "configured": True, "state": "starting", "keyPresent": bool(config.key_hex),
                          "dbStoragePath": str(config.db_storage or "")}
                reason = ERROR_TEXT.get(config.error_code, "") if config.error_code else ""
        if not status.get("configured"):
            reason = reason or "当前账号没有可同步的微信数据目录，显示已解密数据"
        available = bool(status.get("configured") and not reason)
        return {
            "status": "success",
            "account": name,
            "available": available,
            "realtime": {
                "account": name,
                "mode": "standalone_sync",
                "standalone": True,
                "connected": available,
                "probe_attempted": False,
                "probe_succeeded": available,
                "probe_error": "",
                "error": reason,
                "key_present": bool(status.get("keyPresent")),
                "db_storage_dir": str(status.get("dbStoragePath") or ""),
                "sync": status,
            },
        }
