"""Leaf switch shared by the read paths: does standalone sync own data freshness?

Kept free of package imports so source-selection code can ask cheaply and
without import cycles.
"""

from __future__ import annotations

import threading

from ..standalone import is_standalone

_lock = threading.Lock()
_active = False


def set_active(value: bool) -> None:
    global _active
    with _lock:
        _active = bool(value)


def sync_owns_reads() -> bool:
    """True when the closed core is off and standalone sync keeps sqlite fresh.

    Read endpoints then use the synced sqlite for `source=auto|realtime` and
    never touch the native broker.  Only the running service sets this, so
    code paths exercised without the app (upstream unit tests, scripts) keep
    their original behaviour.
    """

    return _active and is_standalone()
