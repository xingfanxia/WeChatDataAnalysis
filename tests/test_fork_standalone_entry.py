"""Fork: the frozen backend entry point must start without the native core in standalone mode."""

from __future__ import annotations

from unittest import mock

import pytest

from wechat_decrypt_tool import backend_entry


def _run_main(monkeypatch: pytest.MonkeyPatch) -> mock.MagicMock:
    monkeypatch.setattr(backend_entry.sys, "argv", ["wechat-backend"])
    run = mock.MagicMock()
    with mock.patch.object(backend_entry, "start_desktop_parent_watchdog_from_env"), mock.patch.object(
        backend_entry.uvicorn, "run", run
    ):
        backend_entry.main()
    return run


def test_standalone_entry_skips_native_core_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WECHAT_TOOL_STANDALONE", raising=False)
    monkeypatch.setenv("WECHAT_TOOL_PORT", "10400")
    with mock.patch.object(
        backend_entry, "configure_native_core_entrypoint", side_effect=AssertionError("native core")
    ):
        run = _run_main(monkeypatch)
    run.assert_called_once()
    assert run.call_args.kwargs["port"] == 10400


def test_upstream_entry_still_requires_native_core(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WECHAT_TOOL_STANDALONE", "0")
    with mock.patch.object(
        backend_entry, "configure_native_core_entrypoint", side_effect=RuntimeError("missing")
    ):
        with pytest.raises(RuntimeError, match="missing"):
            _run_main(monkeypatch)
