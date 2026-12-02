"""fork: voice transcription on the Apple GPU (MLX). No GPU, model download or audio needed."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from wechat_decrypt_tool import asr_apple, asr_backends
from wechat_decrypt_tool import asr_models as assets
from wechat_decrypt_tool import voice_transcription as voice

APPLE = next(model for model, spec in assets.SPECS.items() if spec["backend"] == "mlx")
APPLE_GPU = dict(available=True, deviceCount=1, devices=[dict(name="Apple M4 Max")], reason="")
NO_APPLE_GPU = dict(available=False, deviceCount=0, devices=[], reason="这台电脑不是 Apple 芯片的 Mac。")


def test_apple_model_is_published_with_pinned_files_and_metal_device():
    spec = assets.SPECS[APPLE]
    assert spec["devices"] == ["metal"]
    assert len(spec["revision"]) == 40
    assert spec["files"] and all(len(entry["sha256"]) == 64 and entry["size"] > 0 for entry in spec["files"].values())
    # Only data files: nothing that `trust_remote_code` could execute.
    assert not any(name.endswith(".py") for name in spec["files"])
    item = next(item for item in voice.VOICE_MODEL_CATALOG if item["id"] == APPLE)
    assert "Apple GPU" in item["name"]
    assert voice.VOICE_MODEL_REPOSITORIES[APPLE] == spec["repo"]
    assert voice.cache_identity(APPLE) == f"{APPLE}@{spec['revision']}:mlx:v{spec['cacheVersion']}"


@pytest.mark.parametrize("apple, modules, expected", [
    (False, True, False),
    (True, False, False),
    (True, True, True),
])
def test_runtime_needs_apple_silicon_and_the_optional_extra(monkeypatch, apple, modules, expected):
    monkeypatch.setattr(asr_apple, "is_apple_silicon", lambda: apple)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if modules else None)
    ready, reason = assets.dependency_status(APPLE)
    assert ready is expected
    if not expected:
        assert reason
    if apple and not modules:
        assert asr_apple.EXTRA in reason


def test_packaged_app_reports_the_runtime_as_not_shipped(monkeypatch):
    # The packaged app has no virtualenv to install the extra into, so it must not suggest `uv sync`.
    monkeypatch.setattr(asr_apple, "is_apple_silicon", lambda: True)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(asr_apple.sys, "frozen", True, raising=False)
    ready, reason = asr_apple.runtime_status()
    assert ready is False
    assert "打包版" in reason and "uv sync" not in reason


def test_device_report_without_apple_silicon(monkeypatch):
    monkeypatch.setattr(asr_apple, "is_apple_silicon", lambda: False)
    assert asr_apple.device_report()["available"] is False


def test_metal_device_setting_round_trips(tmp_path, monkeypatch):
    from wechat_decrypt_tool import runtime_settings
    monkeypatch.setenv("WECHAT_TOOL_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("WECHAT_TOOL_WHISPER_DEVICE", raising=False)
    runtime_settings.write_voice_transcription_device_setting("metal")
    assert runtime_settings.read_effective_voice_transcription_device() == ("metal", "settings")


def test_whisper_never_runs_on_the_metal_device(monkeypatch):
    # Switching from the Apple model to Turbo keeps the saved device; faster-whisper has no Metal path.
    monkeypatch.setattr(voice, "read_effective_voice_transcription_model", lambda: ("turbo", "settings"))
    monkeypatch.setattr(voice, "read_effective_voice_transcription_device", lambda: ("metal", "settings"))
    config = voice.VoiceTranscriptionConfig.from_env()
    assert (config.device, config.compute_type) == ("cpu", "int8")


def test_apple_model_uses_metal_by_default(monkeypatch):
    monkeypatch.setattr(voice, "read_effective_voice_transcription_model", lambda: (APPLE, "settings"))
    monkeypatch.setattr(voice, "read_effective_voice_transcription_device", lambda: ("cpu", "default"))
    config = voice.VoiceTranscriptionConfig.from_env()
    assert (config.device, config.compute_type) == ("metal", assets.SPECS[APPLE]["precision"])


def _selection(monkeypatch, apple_gpu):
    monkeypatch.setattr(voice, "read_effective_voice_transcription_model", lambda: ("zipformer-small-ctc-int8", "settings"))
    monkeypatch.setattr(voice, "read_effective_voice_transcription_device", lambda: ("cpu", "settings"))
    monkeypatch.setattr(voice, "get_voice_transcription_service", lambda: SimpleNamespace(config=voice.VoiceTranscriptionConfig()))
    monkeypatch.setattr(voice, "dependency_status", lambda _: (True, ""))
    monkeypatch.setattr(voice, "inspect_model_readiness", lambda _: dict(ready=True))
    monkeypatch.setattr(voice, "apple_gpu_report", lambda: apple_gpu)
    monkeypatch.setattr(voice, "_reset_voice_transcription_service", lambda: SimpleNamespace(status=lambda: {}))
    save_model, save_device = Mock(), Mock()
    monkeypatch.setattr(voice, "write_voice_transcription_model_setting", save_model)
    monkeypatch.setattr(voice, "write_voice_transcription_device_setting", save_device)
    return save_model, save_device


def test_selecting_the_apple_model_switches_the_device_to_metal(monkeypatch):
    save_model, save_device = _selection(monkeypatch, APPLE_GPU)
    voice.set_voice_transcription_model(APPLE)
    save_device.assert_called_once_with("metal")
    save_model.assert_called_once_with(APPLE)


def test_apple_model_is_refused_without_an_apple_gpu(monkeypatch):
    save_model, _ = _selection(monkeypatch, NO_APPLE_GPU)
    with pytest.raises(voice.VoiceTranscriptionError) as caught:
        voice.set_voice_transcription_model(APPLE)
    assert caught.value.code == "gpu_unavailable"
    save_model.assert_not_called()


@pytest.mark.parametrize("model, allowed", [("turbo", False), ("zipformer-small-ctc-int8", False), (APPLE, True)])
def test_metal_device_only_for_models_that_run_there(monkeypatch, model, allowed):
    monkeypatch.setattr(voice, "read_effective_voice_transcription_device", lambda: ("cpu", "settings"))
    monkeypatch.setattr(voice, "get_voice_transcription_service",
                        lambda: SimpleNamespace(config=voice.VoiceTranscriptionConfig(model=model)))
    monkeypatch.setattr(voice, "_reset_voice_transcription_service", lambda: SimpleNamespace(status=lambda: {}))
    save_device = Mock()
    monkeypatch.setattr(voice, "write_voice_transcription_device_setting", save_device)
    if allowed:
        voice.set_voice_transcription_device("metal")
        save_device.assert_called_once_with("metal")
    else:
        with pytest.raises(voice.VoiceTranscriptionError):
            voice.set_voice_transcription_device("metal")
        save_device.assert_not_called()


def _status(monkeypatch, apple_gpu, runtime=(True, "")):
    monkeypatch.setattr(voice, "dependency_status", lambda _: runtime)
    monkeypatch.setattr(voice, "probe_cuda", lambda: dict(available=False, deviceCount=0, devices=[], reason="no cuda"))
    monkeypatch.setattr(voice, "apple_gpu_report", lambda: apple_gpu)
    monkeypatch.setattr(voice, "get_voice_model_catalog", lambda **_: [])
    service = voice.VoiceTranscriptionService(voice.VoiceTranscriptionConfig(model=APPLE, device="metal"))
    monkeypatch.setattr(service, "_model_readiness", lambda: dict(ready=True, source="app-cache"))
    return service.status()


def test_status_reports_the_apple_gpu(monkeypatch):
    status = _status(monkeypatch, APPLE_GPU)
    assert status["available"] and status["requestedDeviceAvailable"]
    assert status["supportedDevices"] == ["metal"] and status["backend"] == "mlx"
    assert status["appleGpu"]["devices"][0]["name"] == "Apple M4 Max"


def test_status_explains_a_missing_apple_gpu_or_runtime(monkeypatch):
    status = _status(monkeypatch, NO_APPLE_GPU)
    assert not status["available"] and "Apple" in status["reason"]
    status = _status(monkeypatch, APPLE_GPU, runtime=(False, "缺少 Apple GPU 运行组件"))
    assert not status["available"] and not status["dependencyAvailable"]
    assert "运行组件" in status["reason"]


def test_apple_backend_bounds_batch_concurrency():
    config = voice.VoiceTranscriptionConfig(model=APPLE, device="metal", num_workers=8)
    assert voice.resolve_voice_transcription_batch_concurrency(8, config) == (8, 1)


def test_worker_dispatches_mlx_to_the_apple_backend(monkeypatch, tmp_path):
    created = {}

    class Fake:
        def __init__(self, folder, threads):
            created.update(folder=folder, threads=threads)

    monkeypatch.setattr(asr_apple, "MlxBackend", Fake)
    assert isinstance(asr_backends.load_backend("mlx", str(tmp_path), 2), Fake)
    assert created == dict(folder=Path(tmp_path), threads=2)


@pytest.mark.parametrize("language, hint", [("zh", "Chinese"), ("en", "English"), ("auto", None), ("", None)])
def test_mlx_backend_passes_the_model_language(language, hint):
    backend = object.__new__(asr_apple.MlxBackend)
    backend.family = "qwen3_asr"
    backend.model = Mock()
    backend.model.generate.return_value = SimpleNamespace(text=" 你好 ")
    audio = np.zeros(1600, dtype=np.float32)
    assert backend.transcribe(audio, language) == "你好"
    assert backend.model.generate.call_args.kwargs["language"] == hint


def _runaway_backend(outputs):
    backend = object.__new__(asr_apple.MlxBackend)
    backend.family = "qwen3_asr"
    backend.model = Mock()
    backend.model.generate.side_effect = outputs
    return backend


def test_mlx_backend_bounds_output_and_retries_a_runaway_decode():
    audio = np.zeros(16000 * 10, dtype=np.float32)  # 10 s -> 64 + 200 tokens
    backend = _runaway_backend([SimpleNamespace(text="哈" * 264, generation_tokens=264),
                                SimpleNamespace(text="正常的转写", generation_tokens=6)])
    assert backend.transcribe(audio, "zh") == "正常的转写"
    first, second = backend.model.generate.call_args_list
    assert first.kwargs["max_tokens"] == second.kwargs["max_tokens"] == 264
    assert first.kwargs["repetition_penalty"] is None and second.kwargs["repetition_penalty"] == 1.2


def test_mlx_backend_refuses_to_store_a_runaway_transcript():
    audio = np.zeros(16000, dtype=np.float32)
    backend = _runaway_backend([SimpleNamespace(text="哈" * 84, generation_tokens=84)] * 2)
    with pytest.raises(RuntimeError, match="长度限制"):
        backend.transcribe(audio, "zh")


def test_mlx_backend_rejects_unsupported_languages():
    backend = object.__new__(asr_apple.MlxBackend)
    backend.family = "qwen3_asr"
    backend.model = Mock()
    with pytest.raises(ValueError):
        backend.transcribe(np.zeros(16, dtype=np.float32), "ja")


def test_lookup_prefers_the_current_model_and_never_falls_back_to_empty_text(tmp_path):
    ctc = voice.VoiceTranscriptionService(voice.VoiceTranscriptionConfig(model="zipformer-small-ctc-int8"))
    apple = voice.VoiceTranscriptionService(voice.VoiceTranscriptionConfig(model=APPLE, device="metal"))
    ctc._write_cache(tmp_path, 1, "h1", dict(text="旧模型", language="zh", duration=1))
    ctc._write_cache(tmp_path, 2, "h2", dict(text="旧模型二", language="zh", duration=1))
    apple._write_cache(tmp_path, 1, "h1", dict(text="新模型", language="zh", duration=1))
    ctc._write_cache(tmp_path, 1, "h1", dict(text="旧模型更晚", language="zh", duration=1))
    other = voice.VoiceTranscriptionService(voice.VoiceTranscriptionConfig(model="turbo"))
    other._write_cache(tmp_path, 3, "h3", dict(text="", language="zh", duration=1))

    found = apple.lookup_cached_transcripts(tmp_path, [1, 2, 3])
    assert found[1]["text"] == "新模型" and found[1]["model"] == APPLE
    assert found[2]["text"] == "旧模型二" and found[2]["model"] == "zipformer-small-ctc-int8"
    assert 3 not in found
    # Transcription itself only reuses the current model's cache, so a batch re-transcribes with the new model.
    assert apple._read_cache(tmp_path, 2, "h2") is None
