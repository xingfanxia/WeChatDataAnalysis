"""Shared helpers for the local write-back experiment (throwaway clones only):
paths and write guards, the key store, snapshots/clones, and the sqlcipher engine.
Verification lives in lwexp_verify.py, the sandbox self-test in lwexp_sandbox.py.

The experiment (see experiment.py) asks one question: can a real SQLCipher
engine apply one in-place edit to a WeChat message database such that an
independent reader finds everything else untouched?

Rules enforced in this module:
- every file this code writes must resolve under scratch/data/local-write-exp/
  or scratch/reports/local-write-exp/ (`assert_scratch`);
- the database key reaches sqlcipher on stdin only (never argv) and is never
  printed; error text is redacted before it is shown;
- reports carry numbers, booleans and hashes only.

Importing this module points the app's data/output dirs at scratch before the
repo's package is imported, because importing `wechat_decrypt_tool.standalone_sync`
would otherwise create a log file under the repo's output/.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
SCRATCH_DATA = REPO / "scratch" / "data" / "local-write-exp"
SCRATCH_REPORTS = REPO / "scratch" / "reports" / "local-write-exp"
APP_SCRATCH = SCRATCH_DATA / "tmp" / "app-data"
SQLCIPHER = os.environ.get("LWEXP_SQLCIPHER", "/opt/homebrew/bin/sqlcipher")

os.environ["WECHAT_TOOL_DATA_DIR"] = str(APP_SCRATCH)
os.environ["WECHAT_TOOL_OUTPUT_DIR"] = str(APP_SCRATCH / "output")
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from wechat_decrypt_tool.logging_config import WeChatLogger  # noqa: E402

WeChatLogger._initialized = True  # no log files from library imports

from wechat_decrypt_tool.standalone_sync.mirror import clone_file  # noqa: E402
from wechat_decrypt_tool.standalone_sync.sqlcipher import KeyCache  # noqa: E402
from wechat_decrypt_tool.wechat_decrypt import PAGE_SIZE, SALT_SIZE  # noqa: E402


# -- guards ------------------------------------------------------------------
class ExperimentError(RuntimeError):
    pass


def _resolved(path: Path) -> Path:
    """Normalise '..' lexically, then resolve symlinks of the longest existing prefix."""

    path = Path(os.path.normpath(Path(path).absolute()))
    existing = path
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    return existing.resolve() / path.relative_to(existing)


def assert_scratch(path: Path) -> Path:
    """Refuse any write target outside the experiment's scratch dirs."""

    resolved = _resolved(Path(path))
    for root in (SCRATCH_DATA.resolve(), SCRATCH_REPORTS.resolve()):
        if resolved == root or root in resolved.parents:
            return Path(path)
    raise ExperimentError(f"refusing to write outside the experiment scratch dirs (path hash {short_hash(str(path))})")


def short_hash(value: Any, n: int = 12) -> str:
    data = value if isinstance(value, bytes) else str(value).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:n]


_HEX_RUN = re.compile(r"[0-9a-fA-F]{32,}")
_CHAT_TABLE = re.compile(r"Msg_[0-9a-fA-F]{32}")


def redact(text: str) -> str:
    """Strip key-like hex runs and chat table names from engine error text."""

    text = _CHAT_TABLE.sub(lambda m: "Msg_<" + short_hash(m.group(0), 8) + ">", str(text or ""))
    return _HEX_RUN.sub("<hex>", text)[:500]


def table_label(name: str) -> str:
    """Chat table names are md5s of usernames: report them hashed."""

    return "Msg_<" + short_hash(name, 8) + ">" if _CHAT_TABLE.fullmatch(name) else name


def write_json(path: Path, data: Any) -> None:
    assert_scratch(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def remove_tree(path: Path) -> None:
    assert_scratch(path)
    if path.exists():
        shutil.rmtree(path)


# -- account -------------------------------------------------------------------
@dataclass(frozen=True)
class Account:
    """Private values: never print or report any of these fields."""

    owner: str
    key_hex: str
    db_storage: Path


def load_account(key_store: Path, *, account_index: Optional[int] = None) -> Account:
    """Pick the key-store entry whose name has an output/databases/ folder.

    The key may be overridden with LWEXP_DB_KEY (hex). Only the key store is
    read from output/; the databases folder is only stat'ed.
    """

    store = json.loads(Path(key_store).read_text(encoding="utf-8"))
    entries = [
        (name, item)
        for name, item in store.items()
        if isinstance(item, dict) and item.get("db_key") and item.get("db_key_source_db_storage_path")
    ]
    if account_index is not None:
        chosen = entries[account_index]
    else:
        databases = Path(key_store).parent / "databases"
        matching = [entry for entry in entries if (databases / entry[0]).is_dir()]
        if len(matching) != 1:
            raise ExperimentError(f"expected exactly one key-store entry with an output folder, found {len(matching)}")
        chosen = matching[0]
    name, item = chosen
    key_hex = (os.environ.get("LWEXP_DB_KEY") or str(item["db_key"])).strip().lower()
    if len(bytes.fromhex(key_hex)) != 32:
        raise ExperimentError("db key must be 64 hex characters")
    return Account(owner=name, key_hex=key_hex, db_storage=Path(item["db_key_source_db_storage_path"]))


# -- files -----------------------------------------------------------------------
SIDE_FILES = ("", "-wal", "-shm")


def _stat(path: Path) -> Optional[tuple[int, int, int]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return (int(st.st_size), int(st.st_mtime_ns), int(st.st_ino))


def snapshot(source_main: Path, dest_dir: Path, *, attempts: int = 8) -> dict[str, Any]:
    """APFS-clone main, -wal and -shm of a live database into dest_dir.

    Accepted only if size/mtime/inode of main and -wal are the same before and
    after the copy (as standalone_sync.mirror.capture_source does); the source
    is never opened for writing.
    """

    assert_scratch(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = source_main.name
    for attempt in range(1, attempts + 1):
        before = {suffix: _stat(Path(str(source_main) + suffix)) for suffix in SIDE_FILES}
        if before[""] is None or before[""][0] < PAGE_SIZE:
            raise ExperimentError("source database missing or empty")
        method = "clonefile"
        for suffix in SIDE_FILES:
            target = dest_dir / (name + suffix)
            if target.exists():
                target.unlink()
            if before[suffix] is None:
                continue
            if not clone_file(Path(str(source_main) + suffix), target):
                method = "read-copy"
                target.write_bytes(Path(str(source_main) + suffix).read_bytes())
        after = {suffix: _stat(Path(str(source_main) + suffix)) for suffix in SIDE_FILES}
        if after[""] == before[""] and after["-wal"] == before["-wal"]:
            return {
                "attempts": attempt,
                "method": method,
                "shmChangedDuringCopy": after["-shm"] != before["-shm"],
                "files": {suffix or "main": file_state(dest_dir / (name + suffix)) for suffix in SIDE_FILES},
            }
        time.sleep(0.05 * attempt)
    raise ExperimentError("live database kept changing while it was copied")


def clone_set(src_dir: Path, name: str, dest_dir: Path) -> None:
    """Clone a db + side files from one scratch dir into a fresh scratch dir."""

    assert_scratch(dest_dir)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True)
    for suffix in SIDE_FILES:
        src = src_dir / (name + suffix)
        if src.exists():
            dst = dest_dir / (name + suffix)
            if not clone_file(src, dst):
                shutil.copy2(src, dst)


def file_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False}
    data = path.read_bytes()
    return {"exists": True, "size": len(data), "sha256": short_hash(data, 16)}


# -- engine (sqlcipher CLI) -------------------------------------------------------
_MARK = "@@LWEXP@@"


def sqlcipher_available() -> bool:
    return Path(SQLCIPHER).is_file() and os.access(SQLCIPHER, os.X_OK)


def sqlcipher_version() -> str:
    out = subprocess.run([SQLCIPHER, "-version"], capture_output=True, text=True, timeout=30).stdout
    return out.strip().split(" (64-bit)")[-1].strip() or out.strip()[:60]


def key_mode(key_hex: str, page1: bytes) -> str:
    return KeyCache(key_hex).resolve(page1).mode


def key_preamble(key_hex: str, page1: bytes) -> str:
    """sqlcipher statements that key a WeChat 4.x database (output suppressed).

    raw_enc_key: the account key is the AES key itself; SQLCipher's raw-key
    syntax with the file's salt appended. sqlcipher_passphrase: the key bytes
    are a passphrase (PBKDF2-HMAC-SHA512, 256000 iterations) -> PRAGMA hexkey.
    """

    mode = key_mode(key_hex, page1)
    if mode == "raw_enc_key":
        key = f"PRAGMA key = \"x'{key_hex}{bytes(page1[:SALT_SIZE]).hex()}'\";"
    elif mode == "sqlcipher_passphrase":
        key = f"PRAGMA hexkey = '{key_hex}';"
    else:  # pragma: no cover - KeyCache only returns the two modes above
        raise ExperimentError(f"unknown key mode {mode}")
    return "\n".join(
        [
            ".output /dev/null",
            key,
            "PRAGMA cipher_page_size = 4096;",
            "PRAGMA kdf_iter = 256000;",
            "PRAGMA cipher_hmac_algorithm = HMAC_SHA512;",
            "PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512;",
            ".output",
        ]
    )


def _argv(db: Path) -> list[str]:
    return [SQLCIPHER, "-batch", "-bail", "-init", "/dev/null", str(db)]


def run_sql(db: Path, preamble: str, statements: list[str], *, timeout: int = 900) -> list[list[dict[str, Any]]]:
    """Run statements with sqlcipher; return one JSON row list per statement."""

    assert_scratch(db)
    parts = [preamble, ".mode json"]
    for statement in statements:
        parts.append(f".print {_MARK}")
        parts.append(statement.rstrip().rstrip(";") + ";")
    parts.append(f".print {_MARK}")
    proc = subprocess.run(_argv(db), input="\n".join(parts) + "\n", capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 or proc.stderr.strip():
        raise ExperimentError(f"sqlcipher failed (rc={proc.returncode}): {redact(proc.stderr)}")
    chunks = proc.stdout.split(_MARK + "\n")
    if len(chunks) != len(statements) + 2:
        raise ExperimentError("sqlcipher output did not contain every statement result")
    out: list[list[dict[str, Any]]] = []
    for chunk in chunks[1:-1]:
        chunk = chunk.strip()
        out.append(json.loads(chunk) if chunk else [])
    return out


class EngineSession:
    """A sqlcipher process fed line by line, so it can be killed at a known point."""

    def __init__(self, db: Path, preamble: str) -> None:
        assert_scratch(db)
        self.db = db
        self.proc = subprocess.Popen(
            _argv(db), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
        )
        self.send(preamble)

    def send(self, text: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(text.rstrip("\n") + "\n")
        self.proc.stdin.flush()

    def checkpoint_marker(self, marker: Path, timeout: float = 300.0) -> None:
        """Block until every statement sent so far has run (the engine touches `marker`)."""

        assert_scratch(marker)
        if marker.exists():
            marker.unlink()
        self.send(f".system touch '{marker}'")
        deadline = time.monotonic() + timeout
        while not marker.exists():
            if self.proc.poll() is not None:
                err = self.proc.stderr.read() if self.proc.stderr else ""
                raise ExperimentError(f"sqlcipher exited early (rc={self.proc.returncode}): {redact(err)}")
            if time.monotonic() > deadline:
                self.kill()
                raise ExperimentError("sqlcipher did not reach the marker in time")
            time.sleep(0.01)
        marker.unlink()

    def kill(self) -> None:
        """SIGKILL: no rollback, no checkpoint, no close."""

        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=30)
        for stream in (self.proc.stdin, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except BrokenPipeError:
                pass
