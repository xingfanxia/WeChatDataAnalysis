"""Keeps decrypted sqlite fresh without upstream's closed native core.

Placeholder service; the real implementation replaces this object and keeps
the `start()` / `stop()` entry points that `api.py` calls.
"""

from __future__ import annotations


class _StandaloneSync:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


STANDALONE_SYNC = _StandaloneSync()
