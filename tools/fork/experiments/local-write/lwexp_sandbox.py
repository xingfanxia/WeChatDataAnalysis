"""Write-sandbox self-test for the local write-back experiment.

Run inside run-sandboxed.sh (no-wechat-writes.sb). Proves, before any real data
is touched, that writes to WeChat's containers, the installed app's data dir and
the repo's output/ fail with EPERM; macOS logs each denial as
"Sandbox: <process>(pid) deny(1) file-write-create <path>".
"""

from __future__ import annotations

import errno
import os
import uuid
from pathlib import Path
from typing import Any

from lwexp_common import REPO, SCRATCH_DATA


# -- sandbox self-test --------------------------------------------------------------
def is_sandboxed() -> bool:
    import ctypes

    try:
        fn = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
    except (OSError, AttributeError):
        return False
    fn.restype = ctypes.c_int
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    return fn(os.getpid(), None, 0) == 1


def _try_create(path: Path) -> str:
    """Try to create a NEW file (O_CREAT|O_EXCL). Returns 'created', or the errno name."""

    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))
    os.close(fd)
    return "created"


def sandbox_self_test(home: Path) -> dict[str, Any]:
    """Prove the write sandbox is in effect before touching real data.

    Order matters: the canary (inside scratch, denied by the profile) and a
    repo-root probe (denied by the allow-list) must fail first; only then are
    the protected directories probed with new, unique file names. Every probe
    path is checked to not exist afterwards.
    """

    token = "lwexp-probe-" + uuid.uuid4().hex[:12]
    result: dict[str, Any] = {"sandboxed": is_sandboxed(), "profile": os.environ.get("LWEXP_SANDBOX_PROFILE", ""),
                              "probeName": token, "probes": {}, "ok": False}
    if not result["sandboxed"]:
        return result

    def probe(label: str, directory: Path, expect: str, required: bool) -> bool:
        if not directory.is_dir():
            result["probes"][label] = {"skipped": "directory missing"}
            return not required
        target = directory / token
        outcome = _try_create(target)
        if outcome == "created" and expect != "created":
            # The sandbox failed for this path: undo our own probe file and stop.
            os.unlink(target)
        exists_after = os.path.lexists(target)
        if outcome == "created" and expect == "created":
            os.unlink(target)
            exists_after = os.path.lexists(target)
        result["probes"][label] = {"outcome": outcome, "expected": expect, "existsAfter": exists_after}
        return outcome == expect and not exists_after

    # run-sandboxed.sh creates the canary dir before entering the sandbox.
    canary = SCRATCH_DATA / "sandbox-canary"
    ordered = [
        ("scratch (allowed)", SCRATCH_DATA / "tmp", "created", True),
        ("canary (denied)", canary, "EPERM", True),
        ("repo root (outside allow-list)", REPO, "EPERM", True),
        ("repo output/", REPO / "output", "EPERM", False),
        ("app data dir", home / "Library/Application Support/wechat-data-analysis-desktop", "EPERM", False),
    ]
    containers = home / "Library/Containers"
    if containers.is_dir():
        for entry in sorted(containers.iterdir()):
            if entry.name.startswith("com.tencent.xinWeChat"):
                ordered.append((f"container {entry.name}", entry, "EPERM", False))
    group_root = home / "Library/Group Containers"
    if group_root.is_dir():
        for entry in sorted(group_root.iterdir()):
            if "tencent" in entry.name.lower():
                ordered.append((f"group container {entry.name}", entry, "EPERM", False))
    for label, directory, expect, required in ordered:
        if not probe(label, directory, expect, required):
            return result
    result["ok"] = True
    return result
