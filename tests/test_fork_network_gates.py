"""Fork: standalone mode must not phone home (telemetry, licence, WxCDN, remote keys)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest import mock

import pytest

from wechat_decrypt_tool import cdn_image_service, key_service, native_core_lease, native_core_telemetry
from wechat_decrypt_tool.native_core_client import NativeCoreUnavailableError

WXID = "wxid_fork_fixture"


@pytest.fixture
def standalone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WECHAT_TOOL_STANDALONE", raising=False)


class _ExplodingOpener:
    def open(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("standalone mode opened a network connection")


def test_record_product_event_is_inert(standalone) -> None:
    native_core_telemetry._reset_product_telemetry_for_tests()
    native_core_telemetry.record_product_event("app_open")
    native_core_telemetry.configure_product_telemetry(
        license_url="https://license.example.invalid/v1/leases",
        credential="wcd1." + "a" * 64,
        device_id=b"d" * 32,
        build_id=b"b" * 32,
    )
    telemetry = native_core_telemetry._PRODUCT_TELEMETRY
    assert telemetry.pending_count == 0
    assert telemetry._context is None
    assert telemetry._worker is None


def test_telemetry_sender_refuses_in_standalone(standalone) -> None:
    with mock.patch.object(native_core_telemetry.urllib.request, "build_opener") as build_opener:
        with pytest.raises(native_core_telemetry._PermanentTelemetryRejection):
            native_core_telemetry._post_events(mock.sentinel.context, [{"eventType": "app_open"}])
    build_opener.assert_not_called()


def test_licence_request_refuses_in_standalone(standalone) -> None:
    with pytest.raises(NativeCoreUnavailableError):
        native_core_lease._post_json(
            _ExplodingOpener(),
            url=native_core_lease.DEFAULT_PRODUCTION_LICENSE_URL,
            token=None,
            body={},
            operation="challenge",
        )


def test_remote_image_key_needs_explicit_opt_in(standalone, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv(key_service.ENV_ALLOW_REMOTE_IMAGE_KEY, raising=False)
    wxid_dir = tmp_path / WXID
    wxid_dir.mkdir()
    with mock.patch.object(
        key_service, "_resolve_wxid_dir_for_image_key", return_value=wxid_dir
    ), mock.patch.object(
        key_service, "get_wechat_internal_global_config", side_effect=AssertionError("read config")
    ), mock.patch.object(
        key_service.httpx, "AsyncClient", side_effect=AssertionError("network")
    ):
        with pytest.raises(RuntimeError, match=key_service.ENV_ALLOW_REMOTE_IMAGE_KEY):
            asyncio.run(key_service.fetch_and_save_remote_keys(WXID))


@pytest.fixture
def cdn_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    wxid_dir = tmp_path / "wechat" / WXID
    wxid_dir.mkdir(parents=True)
    monkeypatch.setattr(cdn_image_service, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(cdn_image_service, "_resolve_wxid_dir_for_image_key", lambda *a, **k: wxid_dir)
    monkeypatch.setattr(cdn_image_service, "_state_cache", {})
    return data_dir


def test_wxcdn_implicit_download_blocked_without_opt_in(standalone, cdn_state: Path) -> None:
    assert cdn_image_service.standalone_implicit_download_allowed(WXID) is False


def test_wxcdn_allowed_after_settings_opt_in(standalone, cdn_state: Path) -> None:
    cdn_image_service.set_cdn_download_enabled(True)
    assert cdn_image_service.standalone_implicit_download_allowed(WXID) is True


def test_wxcdn_allowed_after_plan_window_connect(standalone, cdn_state: Path) -> None:
    (cdn_state / "cdn_account_state.json").write_text(
        json.dumps({WXID: {"token": "t", "expiresAt": 1}}), encoding="utf-8"
    )
    assert cdn_image_service.standalone_implicit_download_allowed(WXID) is True


def test_gates_are_off_outside_standalone(monkeypatch, cdn_state: Path) -> None:
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE", "0")
    assert cdn_image_service.standalone_implicit_download_allowed(WXID) is True
