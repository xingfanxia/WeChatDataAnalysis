"""Saved AI providers.

Layout under `<output dir>/ai/`:
- `settings.json` — providers without keys, plus the default provider id.
- `keys.json` — `{provider_id: api_key}`, file mode 0600. Never returned by the API;
  `public_provider()` exposes only a masked form.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from ..app_paths import get_output_dir

KIND_ANTHROPIC = "anthropic"
KIND_OPENAI = "openai"
KINDS = (KIND_ANTHROPIC, KIND_OPENAI)
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
# Which endpoint an OpenAI-compatible provider is called on. "" = automatic:
# Responses on OpenAI's own host (its newer models take function tools only
# there), Chat Completions everywhere else (most compatible services have no
# Responses endpoint).
OPENAI_API_CHAT = "chat"
OPENAI_API_RESPONSES = "responses"
OPENAI_APIS = ("", OPENAI_API_CHAT, OPENAI_API_RESPONSES)

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
OPENAI_HOST = "api.openai.com"

# Claude model IDs checked against the claude-api skill (2026-12-02). The first
# entry is the default for a new Anthropic provider.
ANTHROPIC_MODELS: list[dict[str, str]] = [
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5"},
    {"id": "claude-fable-5-2", "label": "Claude Fable 5.2"},
]

# OpenAI-compatible endpoints the settings panel offers as starting points. Model
# lists are left empty on purpose: the panel fetches them from `<base>/models`.
OPENAI_TEMPLATES: list[dict[str, str]] = [
    {"name": "OpenAI", "base_url": "https://api.openai.com/v1"},
    {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1"},
    {"name": "阿里云百炼", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1"},
    {"name": "Moonshot", "base_url": "https://api.moonshot.cn/v1"},
    {"name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1"},
    {"name": "Ollama（本机）", "base_url": "http://127.0.0.1:11434/v1"},
]


def ai_dir() -> Path:
    path = get_output_dir() / "ai"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _write_private(path: Path, data: Any) -> None:
    """Atomically write JSON readable only by the owner."""

    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    os.chmod(path, 0o600)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def mask_key(key: str) -> str:
    key = str(key or "")
    if not key:
        return ""
    if len(key) <= 8:
        return "••••"
    return f"{key[:3]}••••{key[-4:]}"


def normalize_base_url(kind: str, base_url: str) -> str:
    url = str(base_url or "").strip().rstrip("/")
    if not url and kind == KIND_ANTHROPIC:
        url = ANTHROPIC_BASE_URL
    if kind == KIND_ANTHROPIC and url.endswith("/v1"):
        # The Anthropic client appends `/v1/messages`; accept either form.
        url = url[: -len("/v1")]
    return url


def is_official_openai(base_url: str) -> bool:
    try:
        return (urlsplit(str(base_url or "")).hostname or "").lower() == OPENAI_HOST
    except ValueError:
        return False


@dataclass
class Provider:
    id: str
    name: str
    kind: str
    base_url: str
    models: list[str] = field(default_factory=list)
    default_model: str = ""
    # Anthropic only: `output_config.effort` (empty = API default).
    effort: str = ""
    # Anthropic only: server-side refusal fallback on models that support it.
    refusal_fallback: bool = True
    # OpenAI-compatible only: one of OPENAI_APIS ("" = automatic).
    openai_api: str = ""

    def model_or_default(self, model: Optional[str]) -> str:
        chosen = str(model or "").strip()
        return chosen or self.default_model or (self.models[0] if self.models else "")

    def effective_openai_api(self) -> str:
        """The endpoint this OpenAI-compatible provider is called on."""

        if self.openai_api:
            return self.openai_api
        return OPENAI_API_RESPONSES if is_official_openai(self.base_url) else OPENAI_API_CHAT


class SettingsError(ValueError):
    pass


def _clean_models(models: Any) -> list[str]:
    seen: list[str] = []
    for item in models or []:
        value = str(item or "").strip()
        if value and value not in seen:
            seen.append(value)
    return seen[:50]


def _provider_from_dict(data: dict[str, Any]) -> Provider:
    kind = str(data.get("kind") or "").strip()
    if kind not in KINDS:
        raise SettingsError(f"未知的服务商类型：{kind or '空'}")
    models = _clean_models(data.get("models"))
    default_model = str(data.get("default_model") or "").strip()
    if default_model and default_model not in models:
        models.insert(0, default_model)
    effort = str(data.get("effort") or "").strip()
    if effort not in EFFORTS:
        raise SettingsError(f"不支持的 effort：{effort}")
    openai_api = str(data.get("openai_api") or "").strip()
    if openai_api not in OPENAI_APIS:
        raise SettingsError(f"不支持的接口类型：{openai_api}")
    return Provider(
        id=str(data.get("id") or "").strip() or f"p_{secrets.token_hex(4)}",
        name=str(data.get("name") or "").strip() or ("Claude" if kind == KIND_ANTHROPIC else "OpenAI 兼容"),
        kind=kind,
        base_url=normalize_base_url(kind, str(data.get("base_url") or "")),
        models=models,
        default_model=default_model or (models[0] if models else ""),
        effort=effort,
        refusal_fallback=bool(data.get("refusal_fallback", True)),
        openai_api=openai_api if kind == KIND_OPENAI else "",
    )


class SettingsStore:
    """Providers + keys. Thread-safe; re-reads files on every call (tiny files)."""

    def __init__(self, directory: Optional[Path] = None):
        self._directory = directory
        self._lock = threading.RLock()

    @property
    def directory(self) -> Path:
        if self._directory is not None:
            self._directory.mkdir(parents=True, exist_ok=True)
            return self._directory
        return ai_dir()

    @property
    def settings_path(self) -> Path:
        return self.directory / "settings.json"

    @property
    def keys_path(self) -> Path:
        return self.directory / "keys.json"

    def _load(self) -> tuple[list[Provider], str]:
        raw = _read_json(self.settings_path, {})
        providers: list[Provider] = []
        for item in raw.get("providers") or []:
            try:
                providers.append(_provider_from_dict(item))
            except SettingsError:
                continue
        default_id = str(raw.get("default_provider_id") or "")
        if providers and default_id not in {p.id for p in providers}:
            default_id = providers[0].id
        return providers, default_id

    def _save(self, providers: list[Provider], default_id: str) -> None:
        raw = _read_json(self.settings_path, {})
        _write_private(
            self.settings_path,
            {
                "default_provider_id": default_id,
                "providers": [asdict(p) for p in providers],
                "share_file_text": bool(isinstance(raw, dict) and raw.get("share_file_text") is True),
            },
        )

    def _keys(self) -> dict[str, str]:
        data = _read_json(self.keys_path, {})
        return {str(k): str(v) for k, v in data.items() if v} if isinstance(data, dict) else {}

    def _save_keys(self, keys: dict[str, str]) -> None:
        _write_private(self.keys_path, keys)

    # -- reads ---------------------------------------------------------------

    def providers(self) -> list[Provider]:
        with self._lock:
            return self._load()[0]

    def default_provider_id(self) -> str:
        with self._lock:
            return self._load()[1]

    def get(self, provider_id: str) -> Optional[Provider]:
        return next((p for p in self.providers() if p.id == provider_id), None)

    def api_key(self, provider_id: str) -> str:
        with self._lock:
            return self._keys().get(provider_id, "")

    def resolve(self, provider_id: Optional[str]) -> tuple[Provider, str]:
        """Provider (explicit or default) and its key; raises SettingsError if unusable."""

        with self._lock:
            providers, default_id = self._load()
            wanted = str(provider_id or "").strip() or default_id
            provider = next((p for p in providers if p.id == wanted), None)
            if provider is None:
                raise SettingsError("还没有配置 AI 服务商，请先在 AI 设置里添加。")
            key = self._keys().get(provider.id, "")
        if not key and not _is_local_url(provider.base_url):
            raise SettingsError(f"服务商「{provider.name}」还没有填写 API Key。")
        return provider, key

    def share_file_text(self) -> bool:
        """Whether the assistant may read file bodies (chat and Favorites files) and send their text to the provider.

        Off unless the owner turned it on in the local UI (fork; docs/fork/ai-assistant.md).
        """

        with self._lock:
            raw = _read_json(self.settings_path, {})
        return bool(isinstance(raw, dict) and raw.get("share_file_text") is True)

    def set_share_file_text(self, enabled: bool) -> None:
        with self._lock:
            raw = _read_json(self.settings_path, {})
            raw = raw if isinstance(raw, dict) else {}
            raw["share_file_text"] = bool(enabled)
            _write_private(self.settings_path, raw)

    def is_configured(self) -> bool:
        with self._lock:
            providers, _ = self._load()
            keys = self._keys()
        return any(keys.get(p.id) or _is_local_url(p.base_url) for p in providers)

    def public_provider(self, provider: Provider) -> dict[str, Any]:
        key = self.api_key(provider.id)
        data = asdict(provider)
        data["has_key"] = bool(key)
        data["key_masked"] = mask_key(key)
        data["key_required"] = not _is_local_url(provider.base_url)
        data["openai_api_effective"] = provider.effective_openai_api() if provider.kind == KIND_OPENAI else ""
        return data

    def public_settings(self) -> dict[str, Any]:
        providers, default_id = (self.providers(), self.default_provider_id())
        return {
            "default_provider_id": default_id,
            "providers": [self.public_provider(p) for p in providers],
            "configured": self.is_configured(),
            "share_file_text": self.share_file_text(),
            "presets": {
                "anthropic": {"base_url": ANTHROPIC_BASE_URL, "models": ANTHROPIC_MODELS},
                "openai": OPENAI_TEMPLATES,
                "efforts": [e for e in EFFORTS if e],
            },
        }

    # -- writes --------------------------------------------------------------

    def upsert(self, data: dict[str, Any], *, api_key: Optional[str] = None, clear_key: bool = False) -> Provider:
        with self._lock:
            providers, default_id = self._load()
            existing = next((p for p in providers if p.id == data.get("id")), None) if data.get("id") else None
            merged = asdict(existing) if existing else {}
            merged.update({k: v for k, v in data.items() if v is not None})
            if existing is None:
                merged["id"] = f"p_{secrets.token_hex(4)}"
                if merged.get("kind") == KIND_ANTHROPIC and not merged.get("models"):
                    merged["models"] = [m["id"] for m in ANTHROPIC_MODELS]
            provider = _provider_from_dict(merged)
            if not provider.base_url:
                raise SettingsError("请填写接口地址（Base URL）。")
            if existing is None:
                providers.append(provider)
            else:
                providers = [provider if p.id == provider.id else p for p in providers]
            if not default_id or len(providers) == 1:
                default_id = provider.id
            self._save(providers, default_id)

            keys = self._keys()
            new_key = str(api_key or "").strip()
            # A key is bound to the endpoint it was entered for: moving a saved
            # provider to another host drops the key unless a new one comes with it.
            endpoint_changed = existing is not None and existing.base_url != provider.base_url
            if new_key:
                keys[provider.id] = new_key
            elif clear_key or endpoint_changed:
                keys.pop(provider.id, None)
            self._save_keys(keys)
            return provider

    def delete(self, provider_id: str) -> None:
        with self._lock:
            providers, default_id = self._load()
            providers = [p for p in providers if p.id != provider_id]
            if default_id == provider_id:
                default_id = providers[0].id if providers else ""
            self._save(providers, default_id)
            keys = self._keys()
            if keys.pop(provider_id, None) is not None:
                self._save_keys(keys)

    def set_default(self, provider_id: str) -> None:
        with self._lock:
            providers, _ = self._load()
            if provider_id not in {p.id for p in providers}:
                raise SettingsError("服务商不存在。")
            self._save(providers, provider_id)


def _is_local_url(url: str) -> bool:
    lowered = str(url or "").lower()
    return lowered.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))


SETTINGS = SettingsStore()
