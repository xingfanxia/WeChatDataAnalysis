"""Run the embedder in a spawned worker process (same pattern as `asr_worker.py`).

Why a process: measured on macOS, the tokenizer and ONNX Runtime memory freed
inside the backend stays resident (footprint unchanged after unload). When the
model lives in a worker, unloading terminates the worker and the OS reclaims
all of it, including PyTorch and its GPU buffers for the GPU model, which is
also why the backend process never imports torch. Requests are serialised over
one pipe; a query waits for at most the build's current batch.
"""

from __future__ import annotations

import dataclasses
import multiprocessing
import os
import threading
import time
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .embedder import ModelSpec

_LOAD_TIMEOUT_SECONDS = 180.0
_EMBED_TIMEOUT_SECONDS = 900.0


def _serve(connection: Any, model_dir: str, spec_fields: dict[str, Any], threads: int) -> None:
    os.environ.update(OMP_NUM_THREADS=str(threads), HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        try:
            spec = ModelSpec(**spec_fields)
            if spec.runtime == "torch":
                from .embedder import TorchEmbedder

                embedder = TorchEmbedder(Path(model_dir), spec, threads=threads)
            else:
                from .embedder import OnnxEmbedder

                embedder = OnnxEmbedder(Path(model_dir), spec, threads=threads)
        except Exception as exc:
            connection.send({"error": f"{type(exc).__name__}: {exc}"})
            return
        connection.send({"ready": True})
        while True:
            request = connection.recv()
            try:
                connection.send({"vectors": embedder.embed(request["texts"], is_query=request["is_query"])})
            except Exception as exc:
                connection.send({"error": f"{type(exc).__name__}: {exc}"})
    except (EOFError, BrokenPipeError, OSError):
        pass  # the backend closed the pipe or exited
    finally:
        connection.close()


class EmbedWorkerError(RuntimeError):
    pass


class ProcessEmbedder:
    """`Embedder` whose model lives in a child process; `close()` frees it."""

    def __init__(self, model_dir: Path, spec: ModelSpec, *, threads: int):
        self.model_key, self.dim, self.threads = spec.key, spec.dim, max(1, int(threads))
        self._lock = threading.Lock()
        context = multiprocessing.get_context("spawn")
        self._conn, child = context.Pipe()
        self._process = context.Process(
            target=_serve,
            args=(child, str(model_dir), dataclasses.asdict(spec), self.threads),
            daemon=True,
            name="semantic-embedder",
        )
        try:
            self._process.start()
        finally:
            child.close()
        try:
            reply = self._recv(_LOAD_TIMEOUT_SECONDS)
        except BaseException:
            self.close()
            raise
        if "error" in reply:
            self.close()
            raise EmbedWorkerError(f"Embedding model failed to load: {reply['error']}")

    @property
    def pid(self) -> int:
        return int(self._process.pid or 0)

    def _recv(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while not self._conn.poll(0.1):
            if not self._process.is_alive():
                raise EmbedWorkerError("Embedding worker exited (out of memory?).")
            if time.monotonic() >= deadline:
                raise EmbedWorkerError("Embedding worker timed out.")
        return self._conn.recv()

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        with self._lock:
            try:
                self._conn.send({"texts": [str(t) for t in texts], "is_query": bool(is_query)})
                reply = self._recv(_EMBED_TIMEOUT_SECONDS)
            except (EOFError, BrokenPipeError, OSError) as exc:
                raise EmbedWorkerError("Embedding worker connection broke.") from exc
        if "error" in reply:
            raise EmbedWorkerError(reply["error"])
        return np.asarray(reply["vectors"], dtype=np.float32)

    def close(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        try:
            self._conn.close()
        except OSError:
            pass
        process = self._process
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
        process.close()
