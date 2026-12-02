"""fork：在 Apple 芯片的 GPU 上做语音识别（MLX / Metal），见 docs/fork/voice-transcription.md。

应用进程只做不导入推理库的能力检查；模型只在语音工作进程里加载。
"""
from __future__ import annotations

import functools
import importlib.util
import platform
import subprocess
import sys
from pathlib import Path

EXTRA = "voice-transcription-apple"
PACKAGES = ("mlx", "mlx_audio", "transformers", "av", "numpy")


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


@functools.lru_cache(maxsize=1)
def chip_name() -> str:
    try:
        name = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                              text=True, timeout=2, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return name or "Apple GPU"


def runtime_status() -> tuple[bool, str]:
    """(运行组件是否齐全, 不齐全时给用户看的原因)；不导入 MLX。"""
    if not is_apple_silicon():
        return False, "此模型只能在 Apple 芯片的 Mac 上运行，请选择 CPU 模型。"
    if getattr(sys, "frozen", False):
        # 打包版（PyInstaller）不含 MLX，也没有可以补装依赖的虚拟环境。
        return False, "打包版应用不含 Apple GPU 运行组件，请选择 CPU 模型；Apple GPU 模型只能在后台服务（源码运行）里使用。"
    try:
        ready = all(importlib.util.find_spec(name) is not None for name in PACKAGES)
    except (ImportError, ValueError):
        ready = False
    if ready:
        return True, ""
    return False, (f"缺少 Apple GPU 运行组件：在后端的虚拟环境里安装可选依赖 {EXTRA}"
                   f"（uv sync --no-editable --extra voice-transcription --extra {EXTRA}），然后重启后端。")


def device_report() -> dict:
    """与 CUDA 检测结果同形状，供状态接口和设置界面显示。"""
    if not is_apple_silicon():
        return dict(available=False, deviceCount=0, devices=[], reason="这台电脑不是 Apple 芯片的 Mac。")
    return dict(available=True, deviceCount=1, devices=[dict(name=chip_name())], reason="")


class MlxBackend:
    """mlx-audio 的语音识别模型；120 秒以内的语音整段识别（微信语音几乎都在 60 秒内）。"""

    chunk_seconds = 120
    # mlx-audio 各模型族对语言参数的写法不同。
    LANGUAGES = {"qwen3_asr": {"zh": "Chinese", "en": "English", "yue": "Cantonese"}}

    def __init__(self, folder: Path, threads: int):
        import json

        import mlx.core as mx
        from mlx_audio.stt.utils import load_model

        if not mx.metal.is_available():
            raise RuntimeError("Apple GPU（Metal）不可用，请选择 CPU 模型。")
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        self.family = str(config.get("model_type") or "")
        quantization = config.get("quantization") or {}
        self.precision = f"int{quantization['bits']}" if quantization.get("bits") else "bfloat16"
        # 本地目录：mlx-audio 不会联网（工作进程也设了 HF_HUB_OFFLINE）。
        self.model = load_model(str(folder))

    def transcribe(self, audio, language):
        languages = self.LANGUAGES.get(self.family, {})
        if language in ("", "auto"):
            hint = None
        elif language in languages:
            hint = languages[language]
        else:
            raise ValueError("当前 Apple GPU 模型只支持 zh、en、yue 或 auto 语言设置。")
        # 贪心解码偶尔陷入重复，一直写到上限（实测约 400 条里 1 条）。按时长限制输出长度：
        # 正常语音每秒不到 16 个 token；撞到上限就加重复惩罚重来一次，仍然撞上限则报错，不写入垃圾文本。
        limit = 64 + int(20 * len(audio) / 16000)
        for penalty in (None, 1.2):
            result = self.model.generate(audio, language=hint, max_tokens=limit, repetition_penalty=penalty)
            if int(getattr(result, "generation_tokens", 0) or 0) < limit:
                return str(getattr(result, "text", "") or "").strip()
        raise RuntimeError("识别输出超过长度限制（模型陷入重复），请改用其他模型。")
