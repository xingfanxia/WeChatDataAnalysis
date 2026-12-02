"""Local text embedders: ONNX Runtime on the CPU, or PyTorch on the Apple GPU (MPS).

`OnnxEmbedder` needs only the base dependencies. `TorchEmbedder` needs the optional
`semantic-search-gpu` extra (torch + transformers) and is only imported inside the
embedding worker, so the backend process never loads PyTorch.
"""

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
    # Weights file in the repo: an ONNX graph (runtime "onnx") or safetensors ("torch").
    weights_file: str
    # Files fetched from the repo (exact paths) besides `weights_file`.
    extra_files: tuple[str, ...]
    dim: int  # stored vector size; smaller than the model's output = Matryoshka truncation
    pooling: str  # "cls" | "mean" | "last" (last real token, for decoder models)
    max_length: int = 512
    query_prefix: str = ""
    doc_prefix: str = ""
    licence: str = ""
    runtime: str = "onnx"  # "onnx" (CPU) | "torch" (Apple GPU through PyTorch MPS)
    dtype: str = "float32"  # torch compute dtype
    size_mb: int = 0  # download size, for the settings page

    @property
    def files(self) -> tuple[str, ...]:
        return (self.weights_file, *self.extra_files)


class Embedder(Protocol):
    model_key: str
    dim: int

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        """Return float32 L2-normalised vectors, shape (len(texts), dim)."""


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32, copy=False)


def pad_token_id(tokenizer) -> int:
    for token in ("<pad>", "[PAD]", "<|endoftext|>", "<|pad|>"):
        token_id = tokenizer.token_to_id(token)
        if token_id is not None:
            return int(token_id)
    return 0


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
        self.pad_id = pad_token_id(self.tokenizer)

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        providers = ["CoreMLExecutionProvider", "CPUExecutionProvider"] if provider == "coreml" else ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(Path(model_dir) / spec.weights_file), options, providers=providers)
        self.input_names = {i.name for i in self.session.get_inputs()}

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


def torch_device() -> Optional[str]:
    """"mps" when PyTorch is installed and can use the Apple GPU, else None. Imports torch."""

    import torch

    return "mps" if torch.backends.mps.is_available() else None


class TorchEmbedder:
    """Hugging Face encoder/decoder embedding model on the Apple GPU (PyTorch MPS).

    Tokenisation uses `tokenizer.json` (same as the ONNX path); the model is loaded with
    `transformers.AutoModel` from the downloaded safetensors. Sequences are right-padded,
    which is exact for every pooling here: masked mean/CLS ignore padding, and a causal
    decoder's last real token never attends to the padding after it.
    """

    def __init__(
        self,
        model_dir: Path,
        spec: ModelSpec,
        *,
        threads: int = 4,
        device: Optional[str] = None,
        # Measured on an M4 Max with the GPU model (chunks/s): 16 sequences / 2048 padded
        # tokens per forward pass ~120, 32 / 4096 ~111, 64 / 8192 ~102, 128 / 16384 ~82.
        batch_size: int = 16,
        batch_tokens: int = 2048,
        max_length: Optional[int] = None,
    ):
        import torch
        from tokenizers import Tokenizer
        from transformers import AutoModel

        self.torch = torch
        self.spec = spec
        self.model_key = spec.key
        self.dim = spec.dim
        self.batch_size = max(1, int(batch_size))
        self.batch_tokens = max(1, int(batch_tokens))
        self.max_length = int(max_length or spec.max_length)
        self.device = device or torch_device()
        if self.device is None:
            raise RuntimeError("PyTorch cannot use the Apple GPU (MPS) on this machine.")
        torch.set_num_threads(max(1, int(threads)))

        self.tokenizer = Tokenizer.from_file(str(Path(model_dir) / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=self.max_length)
        self.pad_id = pad_token_id(self.tokenizer)

        model = AutoModel.from_pretrained(
            str(model_dir), dtype=getattr(torch, spec.dtype), local_files_only=True, attn_implementation="sdpa"
        )
        self.model = model.to(self.device).eval()

    def count_tokens(self, texts: Sequence[str]) -> list[int]:
        return [len(e.ids) for e in self.tokenizer.encode_batch(list(texts))]

    def _run(self, encodings: list) -> np.ndarray:
        torch = self.torch
        lengths = [len(e.ids) for e in encodings]
        width = max(lengths)
        ids = np.full((len(encodings), width), self.pad_id, dtype=np.int64)
        mask = np.zeros((len(encodings), width), dtype=np.int64)
        for row, enc in enumerate(encodings):
            ids[row, : len(enc.ids)] = enc.ids
            mask[row, : len(enc.ids)] = 1
        with torch.inference_mode():
            ids_t = torch.from_numpy(ids).to(self.device)
            mask_t = torch.from_numpy(mask).to(self.device)
            hidden = self.model(input_ids=ids_t, attention_mask=mask_t).last_hidden_state
            if self.spec.pooling == "last":
                last = torch.tensor([n - 1 for n in lengths], device=self.device)
                pooled = hidden[torch.arange(len(lengths), device=self.device), last]
            elif self.spec.pooling == "cls":
                pooled = hidden[:, 0]
            else:
                weights = mask_t.unsqueeze(-1).to(hidden.dtype)
                pooled = (hidden * weights).sum(dim=1) / weights.sum(dim=1).clamp(min=1)
            pooled = pooled[:, : self.dim].float().cpu().numpy()
        return l2_normalize(pooled)

    def _batches(self, order: list[int], lengths: list[int]) -> list[list[int]]:
        """Length-sorted batches capped by count and by padded tokens."""

        batches: list[list[int]] = []
        current: list[int] = []
        for i in order:
            if current and (len(current) >= self.batch_size or (len(current) + 1) * lengths[i] > self.batch_tokens):
                batches.append(current)
                current = []
            current.append(i)
        if current:
            batches.append(current)
        return batches

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        prefix = self.spec.query_prefix if is_query else self.spec.doc_prefix
        encodings = self.tokenizer.encode_batch([prefix + str(t) for t in texts])
        lengths = [len(e.ids) for e in encodings]
        order = sorted(range(len(encodings)), key=lambda i: lengths[i])
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for idx in self._batches(order, lengths):
            out[idx] = self._run([encodings[i] for i in idx])
        return out
