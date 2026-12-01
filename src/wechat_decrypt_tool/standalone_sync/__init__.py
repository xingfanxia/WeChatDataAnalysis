"""Keeps decrypted sqlite fresh from WeChat's live encrypted databases.

Fork component (see docs/fork/standalone-sync.md). `api.py` calls
`STANDALONE_SYNC.start()` / `.stop()` in standalone mode.

Other code can subscribe to change events::

    token = STANDALONE_SYNC.subscribe(callback, account="wxid_x", types={"messages"})
    STANDALONE_SYNC.unsubscribe(token)

or, from asyncio code, ``STANDALONE_SYNC.events.subscribe_queue(loop, ...)``.
Event shapes are documented in `events.py`.
"""

from __future__ import annotations

from .runtime import sync_owns_reads
from .service import StandaloneSyncService

STANDALONE_SYNC = StandaloneSyncService()

__all__ = ["STANDALONE_SYNC", "StandaloneSyncService", "sync_owns_reads"]
