"""In-process change notifications from standalone sync.

Event shapes (all carry `type`, `account`, `ts` in epoch ms):

- ``messages``: new rows in one conversation's message table.
  ``username``, ``database`` (output file name), ``table``, ``fromLocalId``
  (exclusive), ``toLocalId`` (inclusive), ``count``, ``latestCreateTime``,
  ``catchUp`` (true for the startup catch-up run).
- ``sessions``: SessionTable rows changed (new message, read, revoke, draft).
  ``usernames``.
- ``databases``: output databases republished in one run. ``databases``,
  ``trigger``.

Subscribers are called on the sync thread; keep callbacks short. Use
`subscribe_queue` from asyncio code.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any, Callable, Iterable, Optional

from ..logging_config import get_logger

logger = get_logger(__name__)

Callback = Callable[[dict[str, Any]], None]


class EventHub:
    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._subs: dict[str, tuple[Callback, Optional[str], Optional[frozenset[str]]]] = {}

    def subscribe(
        self,
        callback: Callback,
        *,
        account: Optional[str] = None,
        types: Optional[Iterable[str]] = None,
    ) -> str:
        token = uuid.uuid4().hex
        type_set = frozenset(types) if types is not None else None
        with self._mu:
            self._subs[token] = (callback, str(account or "").strip() or None, type_set)
        return token

    def unsubscribe(self, token: str) -> None:
        with self._mu:
            self._subs.pop(str(token or ""), None)

    def subscribe_queue(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        account: Optional[str] = None,
        types: Optional[Iterable[str]] = None,
        maxsize: int = 1000,
    ) -> tuple[str, asyncio.Queue]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)

        def offer(event: dict[str, Any]) -> None:
            if queue.full():
                try:
                    queue.get_nowait()  # drop the oldest; consumers re-read state anyway
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)

        def deliver(event: dict[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(offer, event)
            except RuntimeError:
                pass  # loop closed; the stream is gone

        return self.subscribe(deliver, account=account, types=types), queue

    def publish(self, event: dict[str, Any]) -> None:
        account = str(event.get("account") or "")
        kind = str(event.get("type") or "")
        with self._mu:
            targets = [
                cb
                for cb, acct, types in self._subs.values()
                if (acct is None or acct == account) and (types is None or kind in types)
            ]
        for callback in targets:
            try:
                callback(dict(event))
            except Exception:
                logger.exception("[standalone-sync] event subscriber failed type=%s", kind)
