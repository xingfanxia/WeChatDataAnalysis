"""Index build: background thread, resumable, incremental, cancellable.

`run_build` is the synchronous core (tests drive it with a fake source and
embedder); `start_build` runs it on a daemon thread and keeps progress in
memory for the status API.

Incremental: each chat's signature (per shard: max local_id, max sort_seq,
row count) is stored with its chunks in one transaction. A later build skips
chats whose signature is unchanged, re-chunks changed chats and embeds only
chunks whose text is new. A crash or cancel loses at most the uncommitted
batch; the next build resumes from the stored signatures.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence

import numpy as np

from ..logging_config import get_logger
from .chunking import ChatMessage, ChunkingConfig, chunk_messages
from .embedder import Embedder
from .store import SCHEMA_VERSION, ChunkRecord, IndexStore

logger = get_logger(__name__)


class ChatSource(Protocol):
    def chat_signature(self, username: str) -> list[list[Any]]: ...

    def read_messages(self, username: str) -> list[ChatMessage]: ...


@dataclass(frozen=True)
class BuildOptions:
    rebuild: bool = False
    max_chats: Optional[int] = None
    only_usernames: Optional[tuple[str, ...]] = None
    include_official: bool = False
    threads: Optional[int] = None
    # Make progress queryable during a long first build.
    publish_interval: float = 600.0
    embed_batch: int = 256
    # Sleep between batches so other work on the machine gets the CPU.
    pause_seconds: float = 0.05
    # Started by auto_update (not the user): does not keep the model loaded.
    auto: bool = False

    @property
    def partial(self) -> bool:
        return bool(self.max_chats or self.only_usernames)


def config_fingerprint(config: ChunkingConfig) -> str:
    raw = json.dumps(dataclasses.asdict(config), sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def index_compatible(account_dir: Path, model_key: str, chunking: ChunkingConfig = ChunkingConfig()) -> bool:
    """A published index an incremental build can extend without re-embedding everything."""

    store = IndexStore(account_dir)
    if not store.exists():
        return False
    conn = store.connect_reader()
    try:
        meta = IndexStore.get_meta(conn)
    finally:
        conn.close()
    return (
        int(meta.get("current_gen") or 0) > 0
        and meta.get("schema_version") == str(SCHEMA_VERSION)
        and meta.get("model_key") == model_key
        and meta.get("config") == config_fingerprint(chunking)
    )


def _records(username: str, messages: Sequence[ChatMessage], config: ChunkingConfig) -> list[ChunkRecord]:
    return [
        ChunkRecord(
            username=username,
            msg_ids=c.msg_ids,
            first_time=c.first_time,
            last_time=c.last_time,
            text=c.text,
            text_hash=c.text_hash,
            senders=c.senders,
        )
        for c in chunk_messages(messages, config)
    ]


def run_build(
    store: IndexStore,
    source: ChatSource,
    chats: Sequence[str],
    embedder: Embedder,
    *,
    options: BuildOptions = BuildOptions(),
    cancel: Optional[threading.Event] = None,
    progress: Callable[[dict[str, Any]], None] = lambda _: None,
    chunking: ChunkingConfig = ChunkingConfig(),
) -> dict[str, Any]:
    cancel = cancel or threading.Event()
    conn = store.connect()
    try:
        store.prepare(
            conn,
            model_key=embedder.model_key,
            dim=embedder.dim,
            config_fingerprint=config_fingerprint(chunking),
            rebuild=options.rebuild,
        )
        known = store.chat_signatures(conn)

        progress({"phase": "scanning", "chatsTotal": len(chats)})
        signatures: dict[str, str] = {}
        for username in chats:
            parts = source.chat_signature(username)
            signatures[username] = json.dumps(parts, separators=(",", ":")) if parts else ""

        wanted = {u for u, sig in signatures.items() if sig}
        gone = [u for u in known if u not in wanted and (not options.partial or u in signatures)]
        if gone:
            with conn:
                store.drop_chats(conn, gone)

        todo = [u for u in chats if signatures[u] and signatures[u] != known.get(u)]
        weights = {u: max(1, sum(int(p[4]) for p in json.loads(signatures[u]))) for u in todo}
        total_weight = sum(weights.values())
        stats: dict[str, Any] = {
            "phase": "indexing",
            "chatsTotal": len(wanted),
            "chatsUpToDate": len(wanted) - len(todo),
            "chatsToIndex": len(todo),
            "chatsDone": 0,
            "chatsDropped": len(gone),
            "chunksEmbedded": 0,
            "chunksKept": 0,
            "messagesRead": 0,
            "chunksPerSec": 0.0,
            "etaSeconds": None,
        }
        progress(dict(stats))

        started = time.time()
        last_publish = started
        done_weight = 0
        pending: list[tuple[str, list[ChunkRecord], list[ChunkRecord], int]] = []

        def flush() -> None:
            """Embed (in slices, cancellable) and commit the pending chats together."""

            nonlocal done_weight
            if not pending:
                return
            # Length-sorted slices keep padding low; a huge chat stays cancellable.
            need = sorted((c for _, _, todo_chunks, _ in pending for c in todo_chunks), key=lambda c: len(c.text))
            by_key: dict[tuple[str, str], np.ndarray] = {}
            for start in range(0, len(need), max(1, options.embed_batch)):
                if cancel.is_set():
                    pending.clear()  # uncommitted; the next build redoes these chats
                    return
                part = need[start : start + max(1, options.embed_batch)]
                vectors = embedder.embed([c.text for c in part])
                by_key.update((c.key, vectors[i]) for i, c in enumerate(part))
                stats["chunksEmbedded"] += len(part)
                stats["chunksPerSec"] = round(stats["chunksEmbedded"] / max(1e-3, time.time() - started), 1)
                progress(dict(stats))
                if options.pause_seconds > 0:
                    time.sleep(options.pause_seconds)
            with conn:
                for username, chunks, _, n_messages in pending:
                    _, kept = store.replace_chat(conn, username, signatures[username], chunks, by_key, n_messages)
                    stats["chunksKept"] += kept
            stats["chatsDone"] += len(pending)
            done_weight += sum(weights[u] for u, _, _, _ in pending)
            rate = done_weight / max(1e-3, time.time() - started)
            stats["etaSeconds"] = int((total_weight - done_weight) / rate) if rate > 0 else None
            pending.clear()
            progress(dict(stats))

        pending_embed = 0
        for username in todo:
            if cancel.is_set():
                break
            messages = source.read_messages(username)
            stats["messagesRead"] += len(messages)
            chunks = _records(username, messages, chunking)
            live = store.live_keys(conn, username)
            need = [c for c in chunks if c.key not in live]
            pending.append((username, chunks, need, len(messages)))
            pending_embed += len(need)
            if pending_embed >= options.embed_batch or len(pending) >= 64:
                flush()
                pending_embed = 0
                if time.time() - last_publish >= options.publish_interval and store.needs_publish(conn):
                    progress({**stats, "phase": "publishing"})
                    store.publish(conn)
                    last_publish = time.time()
        flush()
        cancelled = cancel.is_set()
        # Also publishes work committed by an earlier run whose publish failed.
        if store.needs_publish(conn):
            progress({**stats, "phase": "publishing"})
            store.publish(conn)
        stats["phase"] = "cancelled" if cancelled else "done"
        stats["durationSec"] = round(time.time() - started, 1)
        progress(dict(stats))
        return stats
    finally:
        conn.close()


# -- background manager ----------------------------------------------------------

_LOCK = threading.Lock()
_STATE: dict[str, dict[str, Any]] = {}
_CANCEL: dict[str, threading.Event] = {}


def _key(account_dir: Path) -> str:
    return str(Path(account_dir).resolve())


def build_state(account_dir: Path) -> dict[str, Any]:
    with _LOCK:
        return dict(_STATE.get(_key(account_dir)) or {"status": "idle"})


def is_building(account_dir: Path) -> bool:
    return build_state(account_dir).get("status") == "building"


def cancel_build(account_dir: Path) -> dict[str, Any]:
    with _LOCK:
        event = _CANCEL.get(_key(account_dir))
        if event is not None:
            event.set()
    return build_state(account_dir)


def start_build(account_dir: Path, options: BuildOptions) -> dict[str, Any]:
    key = _key(account_dir)
    with _LOCK:
        if (_STATE.get(key) or {}).get("status") == "building":
            return dict(_STATE[key])
        cancel = threading.Event()
        _CANCEL[key] = cancel
        _STATE[key] = {
            "status": "building",
            "phase": "starting",
            "startedAt": int(time.time()),
            "finishedAt": None,
            "error": "",
            "options": {k: v for k, v in dataclasses.asdict(options).items() if v not in (None, False)},
        }
    threading.Thread(
        target=_worker, args=(Path(account_dir), options, cancel), daemon=True, name="semantic-index-build"
    ).start()
    return build_state(account_dir)


def _update(key: str, values: dict[str, Any]) -> None:
    with _LOCK:
        state = _STATE.get(key)
        if state is not None:
            state.update(values)


def _worker(account_dir: Path, options: BuildOptions, cancel: threading.Event) -> None:
    key = _key(account_dir)
    store = IndexStore(account_dir)
    try:
        with store.build_lock() as acquired:
            if not acquired:
                _update(key, {"status": "busy", "error": "Another backend is building this index.", "finishedAt": int(time.time())})
                return
            _build_with_model(account_dir, options, cancel, key, store)
    except Exception as exc:
        logger.exception("[semantic-search] index build failed")
        _update(key, {"status": "error", "error": f"{type(exc).__name__}: {exc}", "finishedAt": int(time.time())})


class _LazyEmbedder:
    """Leases the model on the first chunk that needs embedding.

    An incremental update that finds nothing new never loads the ~1 GB model.
    """

    def __init__(self, options: BuildOptions, spec: Any):
        from . import models

        self._models, self._options, self._spec = models, options, spec
        self.model_key, self.dim = spec.key, spec.dim
        self.threads = int(options.threads or models.default_threads())
        self._lease = None
        self._embedder = None

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        if self._embedder is None:
            self._lease = self._models.use_embedder(self._spec, threads=self.threads, touch=not self._options.auto)
            self._embedder = self._lease.__enter__()
        return self._embedder.embed(texts, is_query=is_query)

    def release(self) -> None:
        if self._lease is not None:
            lease, self._lease, self._embedder = self._lease, None, None
            lease.__exit__(None, None, None)


def _build_with_model(account_dir: Path, options: BuildOptions, cancel: threading.Event, key: str, store: IndexStore) -> None:
    from . import models
    from .source import AccountSource, list_index_chats

    spec = models.active_model()  # fixed for the whole build
    if not models.is_downloaded(spec):
        raise FileNotFoundError("Semantic search model is not downloaded.")
    embedder = _LazyEmbedder(options, spec)
    source = None
    try:
        _update(key, {"phase": "listing", "threads": embedder.threads, "modelKey": spec.key})
        if options.only_usernames:
            chats = list(dict.fromkeys(options.only_usernames))
        else:
            chats = list_index_chats(account_dir, include_official=options.include_official)
        if options.max_chats:
            chats = chats[: int(options.max_chats)]
        source = AccountSource(account_dir)
        stats = run_build(
            store,
            source,
            chats,
            embedder,
            options=options,
            cancel=cancel,
            progress=lambda values: _update(key, values),
        )
        status = "cancelled" if stats.get("phase") == "cancelled" else "ready"
        _update(key, {"status": status, "finishedAt": int(time.time()), "modelLoaded": embedder._embedder is not None})
    finally:
        embedder.release()
        if source is not None:
            source.close()
