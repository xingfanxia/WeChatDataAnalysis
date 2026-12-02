"""Embedding model choice, files (explicit download), loading and idle unload.

Two models are known (docs/fork/semantic-search.md has the measurements):
`CPU_MODEL` runs on ONNX Runtime with the base dependencies everywhere, and
`GPU_MODEL` runs on the Apple GPU through PyTorch (optional extra
`semantic-search-gpu`). `selection()` picks one: `WECHAT_TOOL_SEMANTIC_MODEL`
= `auto` (default: GPU model when its runtime is installed on Apple Silicon,
else CPU model), `cpu` or `gpu`. The index records which model built it; a
different active model means a full rebuild.

Nothing is downloaded at startup; `start_model_download()` is the only path
that touches the network, and it fetches public weights only (no token is
sent). The download host follows the app's voice-model download-source
setting (official Hugging Face or hf-mirror).

A loaded model costs 0.5-2 GB of memory. It runs in a worker process
(`embed_worker.py`), is held through `use_embedder()` leases and is unloaded
(worker terminated, memory returned to the OS) after `idle_unload_seconds()`
without a query or user-started build; the next use reloads it. Automatic background
updates lease it with `touch=False`: they never extend the idle window, and a
model they had to load is dropped as soon as they finish.
"""

from __future__ import annotations

import gc
import importlib.util
import os
import platform
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from ..app_paths import get_output_dir
from ..logging_config import get_logger
from ..runtime_settings import read_voice_model_download_source
from .embed_worker import ProcessEmbedder
from .embedder import ModelSpec

logger = get_logger(__name__)

# CPU (ONNX Runtime, base install). Chosen by measurement on this Mac: top
# meaning-level recall among 3k distractors at ~3x multilingual-e5-small's speed.
CPU_MODEL = ModelSpec(
    key="bekko-embedding-v1-a8m",
    repo_id="hotchpotch/bekko-embedding-v1-a8m",
    revision="c721113d59a1d91b447450324f51c4b3332c924a",
    weights_file="onnx/model.onnx",
    extra_files=("tokenizer.json", "config.json"),
    dim=384,
    pooling="mean",
    max_length=512,
    licence="MIT",
    size_mb=164,
)

# Apple GPU (PyTorch MPS, extra `semantic-search-gpu`). Chosen by measurement on this
# Mac: best meaning-level recall among the candidates whose full build fits in about an
# hour on the GPU. The model card requires a one-sentence task instruction on queries and
# none on documents; this task's own instruction beat the card's web-search example on the
# full index (docs/fork/semantic-search.md). Changing it needs no rebuild.
GPU_MODEL = ModelSpec(
    key="multilingual-e5-large-instruct",
    repo_id="intfloat/multilingual-e5-large-instruct",
    revision="274baa43b0e13e37fafa6428dbc7938e62e5c439",
    weights_file="model.safetensors",
    extra_files=("tokenizer.json", "config.json"),
    dim=1024,
    pooling="mean",
    max_length=512,
    query_prefix="Instruct: Given a description of a conversation, retrieve the chat messages that match it\nQuery: ",
    licence="MIT",
    runtime="torch",
    dtype="float16",
    size_mb=1137,
)

MODELS = {spec.key: spec for spec in (CPU_MODEL, GPU_MODEL)}
GPU_EXTRA = "semantic-search-gpu"
GPU_PACKAGES = ("torch", "transformers")
# The documented setup (docs/fork/running.md): `uv sync` removes extras it is not given,
# so the hint keeps the voice-transcription extras too.
GPU_SYNC_COMMAND = (
    "uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra " + GPU_EXTRA
)

MODELS_DIRNAME = "semantic_models"
ENV_MODEL = "WECHAT_TOOL_SEMANTIC_MODEL"
ENV_THREADS = "WECHAT_TOOL_SEMANTIC_THREADS"
ENV_IDLE_UNLOAD = "WECHAT_TOOL_SEMANTIC_IDLE_UNLOAD_SECONDS"
DEFAULT_IDLE_UNLOAD_SECONDS = 600


def gpu_runtime() -> dict[str, Any]:
    """Whether the GPU model can run here. Never imports torch into this process.

    Apple Silicon plus the installed extra is taken as "available": every Apple
    Silicon Mac supported by the pinned PyTorch has MPS. If loading still fails,
    the worker reports the error and `WECHAT_TOOL_SEMANTIC_MODEL=cpu` switches back.
    """

    if sys.platform != "darwin" or platform.machine() != "arm64":
        return {"available": False, "reason": "The GPU model needs a Mac with Apple Silicon."}
    if getattr(sys, "frozen", False):
        return {"available": False, "reason": "The packaged app ships the CPU runtime only."}
    missing = [name for name in GPU_PACKAGES if importlib.util.find_spec(name) is None]
    if missing:
        return {
            "available": False,
            "reason": f"GPU runtime not installed ({', '.join(missing)} missing): {GPU_SYNC_COMMAND}",
            "installCommand": GPU_SYNC_COMMAND,
        }
    return {"available": True, "reason": ""}


def selection() -> dict[str, Any]:
    """The active model and why (`WECHAT_TOOL_SEMANTIC_MODEL`: auto | cpu | gpu)."""

    requested = (os.environ.get(ENV_MODEL, "") or "auto").strip().lower()
    gpu = gpu_runtime()
    if requested == "cpu":
        spec, reason = CPU_MODEL, f"{ENV_MODEL}=cpu"
    elif requested == "gpu":
        spec = GPU_MODEL if gpu["available"] else CPU_MODEL
        reason = f"{ENV_MODEL}=gpu" if gpu["available"] else f"{ENV_MODEL}=gpu, but {gpu['reason']}; using the CPU model"
    else:
        spec = GPU_MODEL if gpu["available"] else CPU_MODEL
        reason = "GPU runtime available" if gpu["available"] else gpu["reason"]
        if requested != "auto":
            reason = f"unknown {ENV_MODEL}={requested!r} (use auto, cpu or gpu); {reason}"
            requested = "auto"
    return {
        "requested": requested,
        "model": spec.key,
        "runtime": "gpu" if spec.runtime == "torch" else "cpu",
        "reason": reason,
        "gpuAvailable": bool(gpu["available"]),
        "gpuReason": gpu["reason"],
        "gpuInstallCommand": gpu.get("installCommand", ""),
    }


def active_model() -> ModelSpec:
    return MODELS[selection()["model"]]

_LOCK = threading.Lock()
_DOWNLOAD: dict[str, Any] = {"status": "idle"}
# One loaded model per (model, threads); the build and queries share it.
_EMBEDDER_LOCK = threading.Lock()
_EMBEDDERS: dict[tuple[str, int], ProcessEmbedder] = {}
_LAST_USED: dict[tuple[str, int], float] = {}
_LEASES: dict[tuple[str, int], int] = {}
_REAPER: Optional[threading.Thread] = None
_clock = time.monotonic  # replaced in tests


def default_threads() -> int:
    try:
        value = int(os.environ.get(ENV_THREADS, "") or 4)
    except ValueError:
        value = 4
    return max(1, min(value, os.cpu_count() or 4))


def idle_unload_seconds() -> float:
    try:
        value = float(os.environ.get(ENV_IDLE_UNLOAD, "") or DEFAULT_IDLE_UNLOAD_SECONDS)
    except ValueError:
        value = DEFAULT_IDLE_UNLOAD_SECONDS
    return max(5.0, value)


def model_dir(spec: Optional[ModelSpec] = None) -> Path:
    return get_output_dir() / MODELS_DIRNAME / (spec or active_model()).key


def is_downloaded(spec: Optional[ModelSpec] = None) -> bool:
    spec = spec or active_model()
    root = model_dir(spec)
    return all((root / name).is_file() and (root / name).stat().st_size > 0 for name in spec.files)


def _dir_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def model_status() -> dict[str, Any]:
    chosen = selection()
    spec = active_model()
    with _LOCK:
        download = dict(_DOWNLOAD)
    if download.get("key") not in (None, spec.key):
        download = {"status": "idle"}  # a download of the other model
    if download.get("status") == "downloading":
        download["downloadedBytes"] = _dir_bytes(model_dir(spec))
    return {
        "key": spec.key,
        "repo": spec.repo_id,
        "revision": spec.revision,
        "licence": spec.licence,
        "dim": spec.dim,
        "runtime": "gpu" if spec.runtime == "torch" else "cpu",
        "sizeMb": spec.size_mb,
        "selection": chosen,
        "downloaded": is_downloaded(spec),
        "path": str(model_dir(spec)),
        "sizeBytes": _dir_bytes(model_dir(spec)),
        "downloadSource": read_voice_model_download_source(),
        "download": download,
        **loaded_status(spec),
    }


def _endpoint(repo_id: str) -> str:
    # Same source selection (and mirror-redirect handling) as voice models.
    from ..voice_transcription import _voice_model_download_endpoint

    return _voice_model_download_endpoint(read_voice_model_download_source(), repo_id)


def _download_worker(spec: ModelSpec) -> None:
    from huggingface_hub import snapshot_download

    target = model_dir(spec)
    try:
        target.mkdir(parents=True, exist_ok=True)
        common = dict(
            revision=spec.revision,
            local_dir=str(target),
            allow_patterns=list(spec.files),
            endpoint=_endpoint(spec.repo_id),
            token=False,
            max_workers=1,
        )
        try:
            planned = snapshot_download(spec.repo_id, dry_run=True, **common)
            total = sum(int(getattr(item, "file_size", 0) or 0) for item in planned)
            with _LOCK:
                _DOWNLOAD["totalBytes"] = total or None
        except Exception:
            pass  # size is only for progress display
        snapshot_download(spec.repo_id, **common)
        if not is_downloaded(spec):
            raise RuntimeError("download finished but model files are missing")
        with _LOCK:
            _DOWNLOAD.update(status="ready", finishedAt=int(time.time()), error="")
    except Exception as exc:  # surfaced through status
        logger.exception("[semantic-search] model download failed")
        with _LOCK:
            _DOWNLOAD.update(status="error", finishedAt=int(time.time()), error=f"{type(exc).__name__}: {exc}")


def start_model_download() -> dict[str, Any]:
    """Download the active model's files (the only network access of this feature)."""

    spec = active_model()
    with _LOCK:
        if _DOWNLOAD.get("status") == "downloading":
            return {**_DOWNLOAD}
        _DOWNLOAD.clear()
        _DOWNLOAD.update(
            status="downloading", key=spec.key, startedAt=int(time.time()), finishedAt=None, error="", totalBytes=None
        )
    threading.Thread(target=_download_worker, args=(spec,), daemon=True, name="semantic-model-download").start()
    return model_status()


def _load(spec: ModelSpec, threads: int) -> ProcessEmbedder:
    return ProcessEmbedder(model_dir(spec), spec, threads=threads)


@contextmanager
def use_embedder(
    spec: Optional[ModelSpec] = None, *, threads: Optional[int] = None, touch: bool = True
) -> Iterator[ProcessEmbedder]:
    """Lease the shared embedder for (model, threads), loading it if needed.

    `touch=False` (automatic updates) does not count as use for idle unload.
    """

    spec = spec or active_model()
    if not is_downloaded(spec):
        raise FileNotFoundError("Semantic search model is not downloaded.")
    # The GPU model computes on the GPU; threads only touch tokenisation, so one worker
    # (one copy of the model in GPU memory) serves every thread count.
    key = (spec.key, default_threads() if spec.runtime == "torch" else int(threads or default_threads()))
    with _EMBEDDER_LOCK:
        embedder = _EMBEDDERS.get(key)
        if embedder is None:
            embedder = _load(spec, key[1])
            _EMBEDDERS[key] = embedder
            _LAST_USED[key] = float("-inf")
            logger.info("[semantic-search] model loaded key=%s threads=%s", key[0], key[1])
        _LEASES[key] = _LEASES.get(key, 0) + 1
        if touch:
            _LAST_USED[key] = _clock()
    _ensure_reaper()
    try:
        yield embedder
    finally:
        with _EMBEDDER_LOCK:
            _LEASES[key] = max(0, _LEASES.get(key, 1) - 1)
            if touch:
                _LAST_USED[key] = _clock()
        if not touch:
            unload_idle()


def unload_idle(now: Optional[float] = None) -> list[tuple[str, int]]:
    """Drop loaded models that are not leased and idle for the configured time."""

    now = _clock() if now is None else now
    limit = idle_unload_seconds()
    dropped: list[tuple[str, int]] = []
    closing = []
    with _EMBEDDER_LOCK:
        for key in list(_EMBEDDERS):
            if _LEASES.get(key, 0) == 0 and now - _LAST_USED.get(key, float("-inf")) >= limit:
                closing.append(_EMBEDDERS.pop(key))
                _LAST_USED.pop(key, None)
                _LEASES.pop(key, None)
                dropped.append(key)
    for embedder in closing:
        close = getattr(embedder, "close", None)
        if close is not None:
            close()  # terminates the worker: its memory goes back to the OS
    if dropped:
        from .store import drop_published_cache

        drop_published_cache()  # also releases the memory-mapped vector pages
        gc.collect()
        logger.info("[semantic-search] model unloaded after idle keys=%s", [k[0] for k in dropped])
    return dropped


def loaded_status(spec: Optional[ModelSpec] = None) -> dict[str, Any]:
    spec = spec or active_model()
    now = _clock()
    with _EMBEDDER_LOCK:
        keys = [k for k in _EMBEDDERS if k[0] == spec.key]
        last = max((_LAST_USED.get(k, float("-inf")) for k in keys), default=float("-inf"))
        in_use = sum(_LEASES.get(k, 0) for k in keys)
    return {
        "loaded": bool(keys),
        "inUse": in_use,
        "idleSeconds": round(now - last, 1) if keys and last != float("-inf") else None,
        "idleUnloadSeconds": idle_unload_seconds(),
    }


def _ensure_reaper() -> None:
    global _REAPER
    with _EMBEDDER_LOCK:
        if _REAPER is not None and _REAPER.is_alive():
            return
        _REAPER = threading.Thread(target=_reaper_loop, daemon=True, name="semantic-model-reaper")
        _REAPER.start()


def _reaper_loop() -> None:
    while True:
        time.sleep(max(1.0, min(60.0, idle_unload_seconds() / 4)))
        try:
            unload_idle()
        except Exception:
            logger.exception("[semantic-search] idle unload failed")
