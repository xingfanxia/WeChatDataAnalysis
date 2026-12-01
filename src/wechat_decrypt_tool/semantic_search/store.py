"""Per-account index storage under `<account>/semantic_index/`.

Layout:
  index.sqlite            durable build state (WAL): chats, chunks + their
                          float16 vectors, chunk senders, meta
  vectors-<gen>.npy       published float16 matrix (rows L2-normalised)
  rows-<gen>.npz          published row arrays: chunk ids, times, chat index

Crash safety: a build only ever *adds* chunk rows and flips superseded rows to
`live = 0`; nothing the published generation references is deleted until a
newer generation is fully written, fsynced, renamed into place and recorded
in `meta.current_gen`. A crash at any point leaves the previous generation
queryable, and per-chat commits let the next build resume where it stopped.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Sequence

import numpy as np

try:
    import fcntl
except ImportError:  # Windows: no cross-process build lock
    fcntl = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
INDEX_DIRNAME = "semantic_index"
DB_NAME = "index.sqlite"


def index_dir(account_dir: Path) -> Path:
    return Path(account_dir) / INDEX_DIRNAME


@dataclass(frozen=True)
class ChunkRecord:
    username: str
    msg_ids: list[str]
    first_time: int
    last_time: int
    text: str
    text_hash: str
    senders: list[str]

    @property
    def key(self) -> tuple[str, str]:
        return (self.text_hash, self.msg_ids[0])


def encode_msg_ids(msg_ids: Sequence[str]) -> str:
    """Compact JSON: consecutive ids sharing `<db>:<table>` are grouped."""

    groups: list[list[Any]] = []
    for msg_id in msg_ids:
        prefix, _, local_id = str(msg_id).rpartition(":")
        if groups and groups[-1][0] == prefix:
            groups[-1][1].append(int(local_id))
        else:
            groups.append([prefix, [int(local_id)]])
    return json.dumps(groups, separators=(",", ":"))


def decode_msg_ids(raw: str) -> list[str]:
    out: list[str] = []
    for prefix, local_ids in json.loads(raw or "[]"):
        out.extend(f"{prefix}:{local_id}" for local_id in local_ids)
    return out


def _fsync(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class IndexStore:
    def __init__(self, account_dir: Path):
        self.account_dir = Path(account_dir)
        self.dir = index_dir(account_dir)
        self.db_path = self.dir / DB_NAME

    def exists(self) -> bool:
        return self.db_path.exists()

    @contextmanager
    def build_lock(self) -> Iterator[bool]:
        """Yield whether this process may build: one builder per index across backends."""

        if fcntl is None:
            yield True
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.dir / "build.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            yield True
        finally:
            os.close(fd)  # releases the lock

    def connect_reader(self) -> sqlite3.Connection:
        """Connection for queries/status: no schema changes (the builder owns those)."""

        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def connect(self) -> sqlite3.Connection:
        self.dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chat (
                username TEXT PRIMARY KEY,
                signature TEXT NOT NULL,
                chunk_count INTEGER NOT NULL,
                message_count INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunk (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                first_msg_id TEXT NOT NULL,
                last_msg_id TEXT NOT NULL,
                first_time INTEGER NOT NULL,
                last_time INTEGER NOT NULL,
                msg_count INTEGER NOT NULL,
                text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                msg_ids TEXT NOT NULL,
                vec BLOB NOT NULL,
                live INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS chunk_user_time ON chunk(username, first_time);
            CREATE INDEX IF NOT EXISTS chunk_live ON chunk(live);
            CREATE TABLE IF NOT EXISTS chunk_sender (chunk_id INTEGER NOT NULL, sender TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chunk_sender_sender ON chunk_sender(sender);
            CREATE INDEX IF NOT EXISTS chunk_sender_chunk ON chunk_sender(chunk_id);
            """
        )
        return conn

    # -- meta -----------------------------------------------------------------

    @staticmethod
    def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
        """Meta values; empty while a first build is still creating the schema."""

        try:
            return {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta")}
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return {}
            raise

    @staticmethod
    def set_meta(conn: sqlite3.Connection, **values: Any) -> None:
        conn.executemany(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, str(v)) for k, v in values.items()],
        )

    def prepare(self, conn: sqlite3.Connection, *, model_key: str, dim: int, config_fingerprint: str, rebuild: bool) -> bool:
        """Bind the build state to a model/config; returns True if it was reset.

        A reset marks every chunk superseded and forgets chat signatures, so
        every chat is re-chunked and re-embedded. Superseded rows stay until
        the next publish, keeping the current generation readable meanwhile.
        """

        meta = self.get_meta(conn)
        compatible = (
            meta.get("schema_version") == str(SCHEMA_VERSION)
            and meta.get("model_key") == model_key
            and meta.get("dim") == str(dim)
            and meta.get("config") == config_fingerprint
        )
        with conn:
            if rebuild or not compatible:
                conn.execute("UPDATE chunk SET live = 0")
                conn.execute("DELETE FROM chat")
                self.set_meta(conn, dirty=1)
            self.set_meta(conn, schema_version=SCHEMA_VERSION, model_key=model_key, dim=dim, config=config_fingerprint)
        return bool(rebuild or not compatible)

    # -- chats ----------------------------------------------------------------

    @staticmethod
    def chat_signatures(conn: sqlite3.Connection) -> dict[str, str]:
        return {str(u): str(s) for u, s in conn.execute("SELECT username, signature FROM chat")}

    @staticmethod
    def live_keys(conn: sqlite3.Connection, username: str) -> dict[tuple[str, str], int]:
        rows = conn.execute(
            "SELECT id, text_hash, first_msg_id FROM chunk WHERE username = ? AND live = 1", (username,)
        ).fetchall()
        return {(str(h), str(f)): int(i) for i, h, f in rows}

    def replace_chat(
        self,
        conn: sqlite3.Connection,
        username: str,
        signature: str,
        chunks: Sequence[ChunkRecord],
        vectors: dict[tuple[str, str], np.ndarray],
        message_count: int,
    ) -> tuple[int, int]:
        """Make `chunks` the live chunks of a chat. Call inside a transaction.

        Chunks already live (same text and first message) are kept with their
        vectors; the rest are inserted with vectors from `vectors`. Returns
        (inserted, kept).
        """

        old = self.live_keys(conn, username)
        keep: set[int] = set()
        inserted = 0
        now = int(time.time())
        for chunk in chunks:
            old_id = old.get(chunk.key)
            if old_id is not None and old_id not in keep:
                keep.add(old_id)
                continue
            vec = np.asarray(vectors[chunk.key], dtype=np.float16)
            cur = conn.execute(
                "INSERT INTO chunk(username, first_msg_id, last_msg_id, first_time, last_time, msg_count, text, "
                "text_hash, msg_ids, vec, live) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (
                    username,
                    chunk.msg_ids[0],
                    chunk.msg_ids[-1],
                    int(chunk.first_time),
                    int(chunk.last_time),
                    len(chunk.msg_ids),
                    chunk.text,
                    chunk.text_hash,
                    encode_msg_ids(chunk.msg_ids),
                    vec.tobytes(),
                ),
            )
            conn.executemany(
                "INSERT INTO chunk_sender(chunk_id, sender) VALUES (?, ?)",
                [(cur.lastrowid, s) for s in chunk.senders],
            )
            inserted += 1
        dead = [i for i in old.values() if i not in keep]
        if dead:
            conn.executemany("UPDATE chunk SET live = 0 WHERE id = ?", [(i,) for i in dead])
        conn.execute(
            "INSERT INTO chat(username, signature, chunk_count, message_count, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET signature = excluded.signature, chunk_count = excluded.chunk_count, "
            "message_count = excluded.message_count, updated_at = excluded.updated_at",
            (username, signature, len(chunks), int(message_count), now),
        )
        IndexStore.set_meta(conn, dirty=1)
        return inserted, len(keep)

    @staticmethod
    def drop_chats(conn: sqlite3.Connection, usernames: Iterable[str]) -> int:
        names = list(usernames)
        for username in names:
            conn.execute("UPDATE chunk SET live = 0 WHERE username = ? AND live = 1", (username,))
            conn.execute("DELETE FROM chat WHERE username = ?", (username,))
        if names:
            IndexStore.set_meta(conn, dirty=1)
        return len(names)

    @staticmethod
    def needs_publish(conn: sqlite3.Connection) -> bool:
        meta = IndexStore.get_meta(conn)
        return meta.get("dirty") == "1" or not meta.get("current_gen")

    # -- publish ----------------------------------------------------------------

    def _gen_paths(self, gen: int) -> tuple[Path, Path]:
        return self.dir / f"vectors-{gen}.npy", self.dir / f"rows-{gen}.npz"

    def publish(self, conn: sqlite3.Connection) -> int:
        """Write a new generation from the live chunks and make it current."""

        meta = self.get_meta(conn)
        dim = int(meta["dim"])
        gen = int(meta.get("current_gen") or 0) + 1
        n = int(conn.execute("SELECT count(*) FROM chunk WHERE live = 1").fetchone()[0])
        vec_path, rows_path = self._gen_paths(gen)
        vec_tmp = vec_path.with_name(vec_path.name + ".tmp")
        rows_tmp = rows_path.with_name(rows_path.name + ".tmp")

        matrix = np.lib.format.open_memmap(str(vec_tmp), mode="w+", dtype=np.float16, shape=(n, dim))
        ids = np.zeros(n, dtype=np.int64)
        first = np.zeros(n, dtype=np.int64)
        last = np.zeros(n, dtype=np.int64)
        chat_idx = np.zeros(n, dtype=np.int32)
        chats: dict[str, int] = {}
        cursor = conn.execute(
            "SELECT id, username, first_time, last_time, vec FROM chunk WHERE live = 1 ORDER BY id"
        )
        row = 0
        while True:
            batch = cursor.fetchmany(4096)
            if not batch:
                break
            for cid, username, t0, t1, blob in batch:
                matrix[row] = np.frombuffer(blob, dtype=np.float16)
                ids[row], first[row], last[row] = cid, t0, t1
                chat_idx[row] = chats.setdefault(str(username), len(chats))
                row += 1
        if row != n:
            raise RuntimeError(f"publish: expected {n} live chunks, read {row}")
        matrix.flush()
        del matrix
        names = np.array(list(chats), dtype=str) if chats else np.zeros(0, dtype="<U1")
        with open(rows_tmp, "wb") as fh:
            np.savez(fh, ids=ids, first=first, last=last, chat=chat_idx, chats=names)
        _fsync(vec_tmp)
        _fsync(rows_tmp)
        os.replace(vec_tmp, vec_path)
        os.replace(rows_tmp, rows_path)
        with conn:
            self.set_meta(
                conn,
                current_gen=gen,
                published_at=int(time.time()),
                published_chunks=n,
                published_chats=len(chats),
                published_model_key=meta["model_key"],
                dirty=0,
            )
        # The new generation no longer references superseded rows.
        with conn:
            conn.execute("DELETE FROM chunk_sender WHERE chunk_id IN (SELECT id FROM chunk WHERE live = 0)")
            conn.execute("DELETE FROM chunk WHERE live = 0")
        self.remove_stale_files(gen)
        return gen

    def remove_stale_files(self, current_gen: int) -> None:
        for path in self.dir.glob("vectors-*"):
            if path.name != f"vectors-{current_gen}.npy":
                path.unlink(missing_ok=True)
        for path in self.dir.glob("rows-*"):
            if path.name != f"rows-{current_gen}.npz":
                path.unlink(missing_ok=True)

    def disk_bytes(self) -> int:
        if not self.dir.exists():
            return 0
        return sum(p.stat().st_size for p in self.dir.iterdir() if p.is_file())

    def delete(self) -> None:
        with _CACHE_LOCK:
            _CACHE.pop(str(self.dir), None)
        if self.dir.exists():
            shutil.rmtree(self.dir)


# -- published generation (read side) ------------------------------------------


@dataclass
class PublishedIndex:
    gen: int
    model_key: str
    dim: int
    vectors: np.ndarray  # float16 memmap (n, dim)
    ids: np.ndarray
    first: np.ndarray
    last: np.ndarray
    chat: np.ndarray
    chats: list[str]

    @property
    def size(self) -> int:
        return int(self.ids.shape[0])

    def rows_for_ids(self, chunk_ids: Sequence[int]) -> np.ndarray:
        """Matrix rows of chunk ids present in this generation (ids are sorted)."""

        wanted = np.asarray(list(chunk_ids), dtype=np.int64)
        pos = np.searchsorted(self.ids, wanted)
        pos = np.clip(pos, 0, max(0, self.size - 1))
        ok = self.size > 0
        return pos[(self.ids[pos] == wanted)] if ok else np.zeros(0, dtype=np.int64)


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, PublishedIndex] = {}


def drop_published_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def load_published(store: IndexStore, conn: sqlite3.Connection) -> Optional[PublishedIndex]:
    meta = IndexStore.get_meta(conn)
    gen = int(meta.get("current_gen") or 0)
    if gen <= 0:
        return None
    key = str(store.dir)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached.gen == gen:
            return cached
    vec_path, rows_path = store._gen_paths(gen)
    vectors = np.load(str(vec_path), mmap_mode="r")
    with np.load(str(rows_path), allow_pickle=False) as rows:
        index = PublishedIndex(
            gen=gen,
            model_key=meta.get("published_model_key", ""),
            dim=int(vectors.shape[1]),
            vectors=vectors,
            ids=rows["ids"],
            first=rows["first"],
            last=rows["last"],
            chat=rows["chat"],
            chats=[str(x) for x in rows["chats"]],
        )
    with _CACHE_LOCK:
        _CACHE[key] = index
    return index
