"""Local ONNX text embedder (tokenizers + onnxruntime, CPU by default)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol, Sequence

import numpy as np


@dataclass(frozen=True)
class ModelSpec:
    key: str
    repo_id: str
    revision: str
    onnx_file: str
    # Files fetched from the repo (exact paths) besides `onnx_file`.
    extra_files: tuple[str, ...]
    dim: int
    pooling: str  # "cls" | "mean"
    max_length: int = 512
    query_prefix: str = ""
    doc_prefix: str = ""
    licence: str = ""

    @property
    def files(self) -> tuple[str, ...]:
        return (self.onnx_file, *self.extra_files)


class Embedder(Protocol):
    model_key: str
    dim: int

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        """Return float32 L2-normalised vectors, shape (len(texts), dim)."""


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32, copy=False)


class OnnxEmbedder:
    def __init__(
        self,
        model_dir: Path,
        spec: ModelSpec,
        *,
        threads: int = 4,
        provider: str = "cpu",
        batch_size: int = 32,
        max_length: Optional[int] = None,
    ):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.spec = spec
        self.model_key = spec.key
        self.dim = spec.dim
        self.batch_size = max(1, int(batch_size))
        self.threads = max(1, int(threads))
        self.max_length = int(max_length or spec.max_length)

        self.tokenizer = Tokenizer.from_file(str(Path(model_dir) / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=self.max_length)
        self.pad_id = self._pad_id()

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        providers = ["CoreMLExecutionProvider", "CPUExecutionProvider"] if provider == "coreml" else ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(Path(model_dir) / spec.onnx_file), options, providers=providers)
        self.input_names = {i.name for i in self.session.get_inputs()}

    def _pad_id(self) -> int:
        for token in ("<pad>", "[PAD]", "<|endoftext|>", "<|pad|>"):
            token_id = self.tokenizer.token_to_id(token)
            if token_id is not None:
                return int(token_id)
        return 0

    def count_tokens(self, texts: Sequence[str]) -> list[int]:
        return [len(e.ids) for e in self.tokenizer.encode_batch(list(texts))]

    def _run(self, encodings: list) -> np.ndarray:
        width = max(len(e.ids) for e in encodings)
        ids = np.full((len(encodings), width), self.pad_id, dtype=np.int64)
        mask = np.zeros((len(encodings), width), dtype=np.int64)
        for row, enc in enumerate(encodings):
            ids[row, : len(enc.ids)] = enc.ids
            mask[row, : len(enc.ids)] = 1
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = self.session.run(None, feeds)[0]
        if self.spec.pooling == "cls":
            pooled = hidden[:, 0, :]
        else:
            weights = mask[:, :, None].astype(np.float32)
            pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1.0, None)
        return l2_normalize(pooled.astype(np.float32))

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        prefix = self.spec.query_prefix if is_query else self.spec.doc_prefix
        encodings = self.tokenizer.encode_batch([prefix + str(t) for t in texts])
        # Length-sorted batches keep padding (wasted compute) small.
        order = sorted(range(len(encodings)), key=lambda i: len(encodings[i].ids))
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for start in range(0, len(order), self.batch_size):
            idx = order[start : start + self.batch_size]
            out[idx] = self._run([encodings[i] for i in idx])
        return out
