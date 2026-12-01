"""Embedding model files: explicit download and loading.

Nothing is downloaded at startup; `start_model_download()` is the only path
that touches the network, and it fetches public weights only (no token is
sent). The download host follows the app's voice-model download-source
setting (official Hugging Face or hf-mirror).
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from ..app_paths import get_output_dir
from ..logging_config import get_logger
from ..runtime_settings import read_voice_model_download_source
from .embedder import ModelSpec, OnnxEmbedder

logger = get_logger(__name__)

# Chosen by measurement on this Mac (docs/fork/semantic-search.md): top
# meaning-level recall among 3k distractors at ~3x multilingual-e5-small's
# speed. bekko-embedding-v1-a25m holds up better at 20k+ chunks but builds
# ~3x slower; switching is a spec change plus a rebuild.
DEFAULT_MODEL = ModelSpec(
    key="bekko-embedding-v1-a8m",
    repo_id="hotchpotch/bekko-embedding-v1-a8m",
    revision="c721113d59a1d91b447450324f51c4b3332c924a",
    onnx_file="onnx/model.onnx",
    extra_files=("tokenizer.json", "config.json"),
    dim=384,
    pooling="mean",
    max_length=512,
    licence="MIT",
)

MODELS_DIRNAME = "semantic_models"
ENV_THREADS = "WECHAT_TOOL_SEMANTIC_THREADS"

_LOCK = threading.Lock()
_DOWNLOAD: dict[str, Any] = {"status": "idle"}
# One loaded model per (model, threads); the build and queries share it.
_EMBEDDERS: dict[tuple[str, int], OnnxEmbedder] = {}
_EMBEDDER_LOCK = threading.Lock()


def default_threads() -> int:
    try:
        value = int(os.environ.get(ENV_THREADS, "") or 4)
    except ValueError:
        value = 4
    return max(1, min(value, os.cpu_count() or 4))


def model_dir(spec: ModelSpec = DEFAULT_MODEL) -> Path:
    return get_output_dir() / MODELS_DIRNAME / spec.key


def is_downloaded(spec: ModelSpec = DEFAULT_MODEL) -> bool:
    root = model_dir(spec)
    return all((root / name).is_file() and (root / name).stat().st_size > 0 for name in spec.files)


def _dir_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def model_status(spec: ModelSpec = DEFAULT_MODEL) -> dict[str, Any]:
    with _LOCK:
        download = dict(_DOWNLOAD)
    if download.get("status") == "downloading":
        download["downloadedBytes"] = _dir_bytes(model_dir(spec))
    return {
        "key": spec.key,
        "repo": spec.repo_id,
        "revision": spec.revision,
        "licence": spec.licence,
        "dim": spec.dim,
        "downloaded": is_downloaded(spec),
        "path": str(model_dir(spec)),
        "sizeBytes": _dir_bytes(model_dir(spec)),
        "downloadSource": read_voice_model_download_source(),
        "download": download,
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


def start_model_download(spec: ModelSpec = DEFAULT_MODEL) -> dict[str, Any]:
    with _LOCK:
        if _DOWNLOAD.get("status") == "downloading":
            return {**_DOWNLOAD}
        _DOWNLOAD.clear()
        _DOWNLOAD.update(status="downloading", startedAt=int(time.time()), finishedAt=None, error="", totalBytes=None)
    threading.Thread(target=_download_worker, args=(spec,), daemon=True, name="semantic-model-download").start()
    return model_status(spec)


def load_embedder(spec: ModelSpec = DEFAULT_MODEL, *, threads: Optional[int] = None) -> OnnxEmbedder:
    """Loaded embedder, cached per (model, threads); thread-safe to share."""

    if not is_downloaded(spec):
        raise FileNotFoundError("Semantic search model is not downloaded.")
    key = (spec.key, int(threads or default_threads()))
    with _EMBEDDER_LOCK:
        embedder = _EMBEDDERS.get(key)
        if embedder is None:
            embedder = OnnxEmbedder(model_dir(spec), spec, threads=key[1])
            _EMBEDDERS[key] = embedder
        return embedder


def query_embedder(spec: ModelSpec = DEFAULT_MODEL) -> OnnxEmbedder:
    """Embedder for queries: reuses whatever the default build loaded."""

    return load_embedder(spec)
