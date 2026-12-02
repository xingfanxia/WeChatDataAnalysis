"""Model selection (CPU / Apple GPU) and the PyTorch embedder's batching and pooling.

No GPU and no model download: the PyTorch tests build a tiny random model on the CPU
and are skipped when the optional `semantic-search-gpu` extra is not installed.
"""

from __future__ import annotations

import importlib.util
import json

import numpy as np
import pytest

from wechat_decrypt_tool.semantic_search import models
from wechat_decrypt_tool.semantic_search.embedder import ModelSpec, TorchEmbedder

# -- selection ------------------------------------------------------------------


def _runtime(available: bool):
    return lambda: {"available": available, "reason": "" if available else "GPU runtime not installed"}


@pytest.mark.parametrize(
    ("env", "gpu", "expected", "runtime"),
    [
        ("", True, "gpu", "gpu"),
        ("auto", False, "cpu", "cpu"),
        ("cpu", True, "cpu", "cpu"),
        ("gpu", True, "gpu", "gpu"),
        ("gpu", False, "cpu", "cpu"),  # requested but unavailable: falls back, says why
        ("bogus", True, "gpu", "gpu"),  # unknown value behaves like auto
    ],
)
def test_selection(monkeypatch, env, gpu, expected, runtime):
    monkeypatch.setenv(models.ENV_MODEL, env)
    monkeypatch.setattr(models, "gpu_runtime", _runtime(gpu))
    chosen = models.selection()
    spec = models.GPU_MODEL if expected == "gpu" else models.CPU_MODEL
    assert chosen["model"] == spec.key and models.active_model() == spec
    assert chosen["runtime"] == runtime and chosen["gpuAvailable"] is gpu
    assert chosen["reason"]
    if env == "gpu" and not gpu:
        assert "using the CPU model" in chosen["reason"]
    if env == "bogus":
        assert chosen["requested"] == "auto" and "unknown" in chosen["reason"]


def test_gpu_and_cpu_models_differ_and_gpu_runs_on_torch():
    assert models.GPU_MODEL.key != models.CPU_MODEL.key
    assert models.GPU_MODEL.runtime == "torch" and models.CPU_MODEL.runtime == "onnx"
    assert set(models.MODELS) == {models.GPU_MODEL.key, models.CPU_MODEL.key}
    assert "model.safetensors" in models.GPU_MODEL.files and "tokenizer.json" in models.GPU_MODEL.files


def test_gpu_runtime_needs_apple_silicon_and_the_extra(monkeypatch):
    monkeypatch.setattr(models.sys, "platform", "linux")
    assert models.gpu_runtime()["available"] is False

    monkeypatch.setattr(models.sys, "platform", "darwin")
    monkeypatch.setattr(models.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(models.importlib.util, "find_spec", lambda name: None)
    runtime = models.gpu_runtime()
    assert runtime["available"] is False
    assert models.GPU_SYNC_COMMAND in runtime["reason"] and runtime["installCommand"] == models.GPU_SYNC_COMMAND
    assert "--extra semantic-search-gpu" in models.GPU_SYNC_COMMAND and "--extra voice-transcription " in models.GPU_SYNC_COMMAND

    monkeypatch.setattr(models.importlib.util, "find_spec", lambda name: object())
    assert models.gpu_runtime() == {"available": True, "reason": ""}
    monkeypatch.setattr(models.sys, "frozen", True, raising=False)  # packaged app: CPU only
    assert models.gpu_runtime()["available"] is False


def test_model_status_reports_runtime_and_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "get_output_dir", lambda: tmp_path)
    monkeypatch.setattr(models, "gpu_runtime", _runtime(False))
    monkeypatch.delenv(models.ENV_MODEL, raising=False)
    status = models.model_status()
    assert status["key"] == models.CPU_MODEL.key and status["runtime"] == "cpu"
    assert status["selection"]["reason"] == "GPU runtime not installed" and status["downloaded"] is False

    monkeypatch.setattr(models, "gpu_runtime", _runtime(True))
    status = models.model_status()
    assert status["key"] == models.GPU_MODEL.key and status["runtime"] == "gpu" and status["dim"] == models.GPU_MODEL.dim


# -- PyTorch embedder -----------------------------------------------------------


def test_batches_are_capped_by_count_and_padded_tokens():
    emb = TorchEmbedder.__new__(TorchEmbedder)
    emb.batch_size, emb.batch_tokens = 3, 100
    lengths = [10, 10, 10, 10, 30, 30, 30, 60]
    order = sorted(range(len(lengths)), key=lambda i: lengths[i])
    batches = emb._batches(order, lengths)
    assert [len(b) for b in batches] == [3, 3, 1, 1]
    assert all(len(b) * max(lengths[i] for i in b) <= 100 for b in batches)
    assert sorted(i for b in batches for i in b) == list(range(len(lengths)))


needs_torch = pytest.mark.skipif(
    importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None,
    reason="needs the semantic-search-gpu extra",
)

WORDS = "我 们 周末 去 爬山 吗 搬家 公司 牙医 推荐 下周 见".split()


@pytest.fixture
def tiny_model(tmp_path):
    """A random 2-layer Qwen3 decoder and a word-level tokenizer that appends <eos>."""

    import torch
    from tokenizers import Tokenizer, models as tok_models, pre_tokenizers, processors
    from transformers import Qwen3Config, Qwen3Model

    vocab = {"<pad>": 0, "[UNK]": 1, "<eos>": 2, **{w: i + 3 for i, w in enumerate(WORDS)}}
    tokenizer = Tokenizer(tok_models.WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tokenizer.post_processor = processors.TemplateProcessing(single="$A <eos>", special_tokens=[("<eos>", 2)])
    tokenizer.save(str(tmp_path / "tokenizer.json"))
    torch.manual_seed(0)
    config = Qwen3Config(
        vocab_size=len(vocab), hidden_size=32, intermediate_size=64, num_hidden_layers=2,
        num_attention_heads=4, num_key_value_heads=2, head_dim=8, max_position_embeddings=64,
    )
    Qwen3Model(config).save_pretrained(str(tmp_path))
    assert json.loads((tmp_path / "config.json").read_text())["model_type"] == "qwen3"
    return tmp_path


def _spec(pooling: str, dim: int = 32, **kw) -> ModelSpec:
    return ModelSpec("tiny", "", "", "model.safetensors", ("tokenizer.json", "config.json"), dim, pooling,
                     runtime="torch", dtype="float32", **kw)


TEXTS = ["我们 周末 去 爬山 吗", "搬家", "下周 见 牙医 推荐 公司 我们", "爬山 吗"]


@needs_torch
@pytest.mark.parametrize("pooling", ["last", "mean", "cls"])
def test_right_padding_does_not_change_vectors(tiny_model, pooling):
    emb = TorchEmbedder(tiny_model, _spec(pooling), threads=1, device="cpu", batch_size=8)
    together = emb.embed(TEXTS)
    alone = np.vstack([emb.embed([t]) for t in TEXTS])
    assert together.shape == (len(TEXTS), 32)
    assert np.allclose(np.linalg.norm(together, axis=1), 1.0, atol=1e-5)
    assert np.abs(together - alone).max() < 1e-5
    assert np.abs(together[0] - together[1]).max() > 1e-3  # different texts, different vectors


@needs_torch
def test_query_prefix_and_matryoshka_truncation(tiny_model):
    full = TorchEmbedder(tiny_model, _spec("last", query_prefix="下周 "), threads=1, device="cpu")
    short = TorchEmbedder(tiny_model, _spec("last", dim=16, query_prefix="下周 "), threads=1, device="cpu")
    assert np.abs(full.embed(TEXTS, is_query=True) - full.embed(TEXTS)).max() > 1e-3
    head = full.embed(TEXTS, is_query=True)[:, :16]
    head /= np.linalg.norm(head, axis=1, keepdims=True)
    got = short.embed(TEXTS, is_query=True)
    assert got.shape == (len(TEXTS), 16) and np.abs(got - head).max() < 1e-5
