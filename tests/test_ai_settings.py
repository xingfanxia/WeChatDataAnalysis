"""Provider settings: key storage, masking, endpoint binding."""

from __future__ import annotations

import json
import stat

import pytest

from wechat_decrypt_tool.ai.settings import SettingsError, SettingsStore, mask_key

FAKE_KEY = "sk-test-0123456789abcdef-SECRET"


def test_key_is_masked_and_stored_0600(tmp_path):
    store = SettingsStore(tmp_path)
    provider = store.upsert({"kind": "anthropic", "name": "Claude"}, api_key=FAKE_KEY)

    public = json.dumps(store.public_settings(), ensure_ascii=False)
    assert FAKE_KEY not in public
    assert "SECRET" not in public
    assert store.public_provider(provider)["key_masked"] == mask_key(FAKE_KEY) == "sk-••••CRET"
    assert store.public_provider(provider)["has_key"] is True

    keys_path = tmp_path / "keys.json"
    assert stat.S_IMODE(keys_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "settings.json").stat().st_mode) == 0o600
    assert FAKE_KEY not in (tmp_path / "settings.json").read_text()
    assert store.resolve(None) == (store.get(provider.id), FAKE_KEY)


def test_new_anthropic_provider_gets_presets_and_default(tmp_path):
    store = SettingsStore(tmp_path)
    provider = store.upsert({"kind": "anthropic"}, api_key=FAKE_KEY)
    assert provider.base_url == "https://api.anthropic.com"
    assert provider.default_model == "claude-opus-5-5"
    assert "claude-sonnet-5-5" in provider.models
    assert store.default_provider_id() == provider.id
    assert store.is_configured()


def test_changing_endpoint_drops_key_unless_new_key_given(tmp_path):
    store = SettingsStore(tmp_path)
    provider = store.upsert({"kind": "openai", "base_url": "https://api.example.test/v1", "models": ["m1"]}, api_key=FAKE_KEY)

    store.upsert({"id": provider.id, "name": "renamed"})
    assert store.api_key(provider.id) == FAKE_KEY  # unrelated edit keeps the key

    store.upsert({"id": provider.id, "base_url": "https://evil.example.test/v1"})
    assert store.api_key(provider.id) == ""
    with pytest.raises(SettingsError):
        store.resolve(provider.id)

    store.upsert({"id": provider.id, "base_url": "https://other.example.test/v1"}, api_key="sk-new-key-123456")
    assert store.api_key(provider.id) == "sk-new-key-123456"


def test_clear_key_delete_and_default(tmp_path):
    store = SettingsStore(tmp_path)
    first = store.upsert({"kind": "openai", "base_url": "https://a.example.test/v1", "models": ["m"]}, api_key=FAKE_KEY)
    second = store.upsert({"kind": "anthropic"}, api_key=FAKE_KEY)
    assert store.default_provider_id() == first.id
    store.set_default(second.id)
    assert store.default_provider_id() == second.id
    store.upsert({"id": first.id}, clear_key=True)
    assert store.api_key(first.id) == ""
    store.delete(second.id)
    assert store.default_provider_id() == first.id
    assert second.id not in json.loads((tmp_path / "keys.json").read_text())


def test_unconfigured_store_reports_clearly(tmp_path):
    store = SettingsStore(tmp_path)
    assert not store.is_configured()
    with pytest.raises(SettingsError, match="还没有配置"):
        store.resolve(None)
    # A local endpoint (e.g. Ollama) needs no key.
    store.upsert({"kind": "openai", "base_url": "http://127.0.0.1:11434/v1", "models": ["local"]})
    assert store.is_configured()


def test_rejects_bad_kind_and_effort(tmp_path):
    store = SettingsStore(tmp_path)
    with pytest.raises(SettingsError):
        store.upsert({"kind": "unknown"})
    with pytest.raises(SettingsError):
        store.upsert({"kind": "anthropic", "effort": "ultra"})
    with pytest.raises(SettingsError):
        store.upsert({"kind": "openai", "base_url": "https://api.openai.com/v1", "openai_api": "assistants"})


def test_openai_endpoint_choice(tmp_path):
    store = SettingsStore(tmp_path)
    official = store.upsert({"kind": "openai", "base_url": "https://api.openai.com/v1", "models": ["m"]}, api_key=FAKE_KEY)
    third_party = store.upsert({"kind": "openai", "base_url": "https://api.deepseek.com/v1", "models": ["m"]}, api_key=FAKE_KEY)
    public = {p["id"]: p for p in store.public_settings()["providers"]}
    # Automatic: Responses on OpenAI's own host, Chat Completions elsewhere.
    assert public[official.id]["openai_api"] == "" and public[official.id]["openai_api_effective"] == "responses"
    assert public[third_party.id]["openai_api_effective"] == "chat"

    store.upsert({"id": official.id, "openai_api": "chat"})
    store.upsert({"id": third_party.id, "openai_api": "responses"})
    assert store.get(official.id).effective_openai_api() == "chat"
    assert store.get(third_party.id).effective_openai_api() == "responses"
    assert store.api_key(official.id) == FAKE_KEY  # changing the endpoint type keeps the key
    store.upsert({"id": official.id, "openai_api": ""})
    assert store.get(official.id).effective_openai_api() == "responses"

    claude = store.upsert({"kind": "anthropic", "openai_api": "responses"}, api_key=FAKE_KEY)
    assert claude.openai_api == "" and store.public_provider(claude)["openai_api_effective"] == ""
