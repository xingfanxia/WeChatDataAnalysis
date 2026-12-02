"""Fork: which upstream tests cannot run here, and why.

The fork runs without upstream's closed components and removed some upstream UI
on purpose (docs/fork/). Rather than editing upstream tests, every test that
cannot pass for one of those reasons is listed here with its reason, so a red
test always means a regression. `tests/conftest.py` imports the hooks below.

Each entry names exact test node ids (a parametrized id covers all its cases).
Conditional entries only skip while the condition holds, so the tests run again
on a machine that has the missing piece (Tk, the built UI, Windows).
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

# pytest resolves its own tmp_path; do the same for `tempfile` so tests that
# compare a TemporaryDirectory path with a path the code resolved are not
# tripped by macOS's /var -> /private/var symlink.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())


def _has_tk() -> bool:
    return importlib.util.find_spec("_tkinter") is not None


def _has_wce_integrity() -> bool:
    # Upstream ships this closed extension only as a Windows .pyd.
    try:
        return importlib.util.find_spec("wechat_decrypt_tool.native.wce_integrity") is not None
    except ImportError:
        return False


def _has_native_core_library() -> bool:
    from wechat_decrypt_tool.native_core_client import NativeCoreComponentMissingError, resolve_native_core_library

    try:
        resolve_native_core_library()
    except NativeCoreComponentMissingError:
        return False
    return True


def _has_native_core_broker() -> bool:
    from wechat_decrypt_tool.native_core_broker import resolve_native_core_broker
    from wechat_decrypt_tool.native_core_client import NativeCoreComponentMissingError

    try:
        resolve_native_core_broker()
    except NativeCoreComponentMissingError:
        return False
    return True


def _has_built_ui() -> bool:
    from wechat_decrypt_tool.chat_export_service import _resolve_ui_public_dir

    return _resolve_ui_public_dir() is not None


def _is_windows() -> bool:
    return sys.platform.startswith("win")


# --- whole modules that cannot even be imported --------------------------------

_SKIP_MODULES: dict[str, tuple] = {
    name: (
        _has_tk,
        "imports macos-key-extractor's Tk app (key_extractor.app); this Python has no _tkinter",
    )
    for name in (
        "test_macos_manual_launch.py",
        "test_macos_prepared_lifecycle.py",
        "test_standalone_macos_key_extractor.py",
    )
}


# --- individual tests -------------------------------------------------------------
# (condition that makes the test runnable, reason, node ids). A condition of
# None means the test can never run in this fork.

_NO_WCE = "seals exports with upstream's closed wce_integrity extension (Windows-only .pyd, not shipped by the fork; docs/fork/exports.md)"
_NO_LIB = "loads upstream's closed wechatdb native client library, which the fork does not ship"
_NO_BROKER = "starts upstream's closed wechatdb_broker, which the fork does not ship"
_WIN_MANIFEST = (
    "builds a Windows native-core runtime (schemaVersion 2 manifest, .exe/.dll names); "
    "the platform check rejects it on macOS"
)
_WIN_OS_NAME = "simulates Windows by setting os.name='nt', which breaks pathlib on POSIX"
_WIN_PATH = "expects a drive-letter path (C:\\...) from the WeChat 4.x config; Windows only"
_NO_UI = "needs the built UI (frontend/.output/public, or WECHAT_TOOL_UI_DIR) for the emoji table and export assets"
_FORK_NO_AGREEMENT = "fork removed the first-use agreement gate and its page (fork commits c6e351b, 5ed349d)"
_FORK_NO_GUIDES = "fork removed upstream's auto-opening guide dialogs (fork commit 5ed349d)"
_FORK_LOCAL_EDITS = (
    "fork replaced upstream's '修改文字 -> advanced features dialog' with its own local edits "
    "(5ed349d removed the dialog, 636e63f added local edits; docs/fork/local-edits.md)"
)
_UPSTREAM_STALE = (
    "upstream's source-text test does not match upstream's own code: fails identically on "
    "upstream a481e32 without fork changes; recheck on the next upstream merge"
)

_SKIP_TESTS: list[tuple] = [
    (_has_wce_integrity, _NO_WCE, [
        "test_account_archive_cross_platform.py::TestAccountArchiveCrossPlatform::test_tampered_archive_is_rejected_without_replacing_existing_account",
        "test_chat_export_chat_history_modal.py::TestChatExportChatHistoryModal::test_chat_history_runtime_uses_video_map_for_video_links",
        "test_chat_export_html_format.py::TestChatExportHtmlFormat::test_html_export_runtime_keeps_native_integrity_payload_unchanged",
        "test_chat_export_html_paging.py::TestChatExportHtmlPaging::test_paged_runtime_verifies_fragments_only_when_loaded",
        "test_chat_incremental_export.py::TestChatIncrementalExport::test_html_folder_runtime_disables_zip_integrity_and_migrates_old_asset",
        "test_export_integrity.py::TestExportIntegrity::test_account_archive_contains_native_integrity_sidecars",
        "test_export_integrity.py::TestExportIntegrity::test_native_module_owns_every_export_stylesheet",
        "test_export_integrity.py::TestExportIntegrity::test_browser_export_seal_uses_native_manifest",
        "test_export_integrity.py::TestExportIntegrity::test_single_file_sidecars_cover_export_bytes",
        "test_export_integrity.py::TestExportIntegrity::test_sns_html_contains_active_integrity_runtime",
        "test_export_integrity.py::TestExportIntegrity::test_zip_sidecars_cover_written_entries",
        "test_native_core_export_integration.py::test_zip_seal_reuses_database_broker",
        "test_native_core_export_integration.py::test_zip_export_contains_raw_native_authoritative_sidecar",
        "test_native_core_export_integration.py::test_account_archive_explicit_encryption_publishes_only_wec1",
        "test_native_core_export_integration.py::test_encrypted_record_export_leaves_only_wec1",
        "test_native_core_export_integration.py::test_encrypted_record_export_failure_removes_every_artifact",
        "test_native_core_export_integration.py::test_encrypted_record_export_failure_preserves_existing_wec1",
        "test_native_core_export_integration.py::test_encrypted_contacts_export_leaves_only_wec1",
        "test_native_core_export_integration.py::test_encrypted_contacts_export_failure_removes_every_artifact",
        "test_native_core_export_integration.py::test_encrypted_favorites_archive_leaves_only_wec1",
    ]),
    (_has_native_core_library, _NO_LIB, [
        "test_native_core_export_decrypt.py::test_real_wec1_streaming_round_trip_at_chunk_boundaries",
        "test_native_core_export_decrypt.py::test_real_wec1_tampering_never_publishes_plaintext",
        "test_native_core_export_decrypt.py::test_real_wec1_wrong_key_preserves_existing_destination",
        "test_native_core_export_decrypt.py::test_real_wec1_truncation_and_trailing_data_leave_no_artifacts",
        "test_native_core_export_decrypt.py::test_empty_files_are_rejected_without_output_artifacts",
        "test_native_core_export_decrypt.py::test_decrypt_session_finish_abort_and_tamper_lifecycle",
    ]),
    (_has_native_core_broker, _NO_BROKER, [
        "test_native_core_export_verification.py::test_dev_local_wes1_verifier_refuses_to_accept_a_runtime_root",
        "test_native_core_export_verification.py::test_dev_local_export_seal_accepts_manifest_larger_than_legacy_limit",
        "test_native_core_export_verification.py::test_root_compiled_build_verifies_before_returning_a_new_seal",
    ]),
    (_is_windows, _WIN_MANIFEST, [
        "test_native_core_broker_lifecycle.py::test_broker_validates_controlled_distribution_against_client_artifact",
        "test_native_core_license_policy.py::test_controlled_client_revalidation_does_not_rehash_the_loaded_artifact",
        "test_native_core_license_policy.py::test_source_staging_manifest_uses_production_license_policy_when_opted_in",
        "test_native_core_license_policy.py::test_production_client_manifest_accepts_empty_user_license_environment",
        "test_wcdb_realtime_native_core_required.py::TestWCDBRealtimeNativeCoreRequired::test_entrypoint_authorization_policy_fails_before_broker_start",
        "test_wcdb_realtime_native_core_required.py::TestWCDBRealtimeNativeCoreRequired::test_entrypoint_rejects_legacy_mode_external_overrides_and_missing_triple",
        "test_wcdb_realtime_native_core_required.py::TestWCDBRealtimeNativeCoreRequired::test_failed_handshake_is_not_swallowed_and_is_cleaned_up",
        "test_wcdb_realtime_native_core_required.py::TestWCDBRealtimeNativeCoreRequired::test_source_and_frozen_manifest_profiles_cannot_be_swapped",
        "test_wcdb_realtime_native_core_required.py::TestWCDBRealtimeNativeCoreRequired::test_source_entrypoint_locks_exact_dev_runtime_and_handshakes",
    ]),
    (_is_windows, _WIN_OS_NAME, [
        "test_native_core_voice_asr.py::test_status_maps_version_mismatch_to_product_reason",
        "test_native_core_voice_asr.py::test_status_maps_policy_failure_to_protected_build_reason",
    ]),
    (_is_windows, _WIN_PATH, [
        "test_wechat_detection_auto_detect.py::TestWechatDetectionAutoDetect::test_xwechat_config_ini_real_path_returns_data_root",
    ]),
    (_has_built_ui, _NO_UI, [
        "test_chat_export_html_format.py::TestChatExportHtmlFormat::test_html_export_contains_index_and_conversation_page",
        "test_wrapped_emoji_universe.py::TestWrappedEmojiUniverse::test_index_counts_only_sent_messages",
        "test_wrapped_emoji_universe.py::TestWrappedEmojiUniverse::test_raw_db_counts_only_sent_messages",
        "test_wrapped_emoji_universe.py::TestWrappedEmojiUniverse::test_text_emoji_mapping_from_wechat_emojis_ts",
        "test_wrapped_emoji_universe.py::TestWrappedEmojiUniverse::test_tie_break_is_stable_by_key",
        "test_wrapped_emoji_universe.py::TestWrappedEmojiUniverse::test_wechat_builtin_emoji_from_packed_info_data",
    ]),
    (None, _FORK_NO_AGREEMENT, [
        "test_first_use_agreement_frontend.py::test_global_middleware_blocks_business_routes_until_agreement_is_accepted",
        "test_first_use_agreement_frontend.py::test_agreement_uses_versioned_acceptance_with_timestamp",
        "test_first_use_agreement_frontend.py::test_notice_and_disclaimer_are_expanded_with_one_twenty_second_countdown",
        "test_first_use_agreement_frontend.py::test_notice_uses_local_hand_drawn_annotations_with_humorous_plain_language",
        "test_first_use_agreement_frontend.py::test_body_copy_uses_selective_bold_and_marker_emphasis",
        "test_first_use_agreement_frontend.py::test_compact_agreement_uses_readable_type_sizes",
        "test_first_use_agreement_frontend.py::test_notice_covers_version_login_and_hook_risks",
        "test_first_use_agreement_frontend.py::test_app_uses_a_route_aware_guard_with_a_hard_navigation_fallback",
        "test_first_use_agreement_frontend.py::test_inline_bootstrap_can_reach_and_accept_the_notice_without_nuxt_mounting",
        "test_first_use_agreement_frontend.py::test_disclaimer_covers_authorization_compatibility_and_liability",
    ]),
    (None, _FORK_NO_GUIDES, [
        "test_guidance_dialog_frontend.py::test_detection_guides_cover_login_and_both_directory_types",
        "test_guidance_dialog_frontend.py::test_account_dependent_pages_share_the_no_account_guide",
    ]),
    (None, _FORK_LOCAL_EDITS, [
        "test_chat_edit_message_time_frontend.py::TestChatEditSurfaceFrontend::test_only_text_messages_expose_the_single_modify_text_action",
        "test_chat_edit_message_time_frontend.py::TestChatEditSurfaceFrontend::test_modify_text_closes_the_menu_and_opens_advanced_features",
    ]),
    (None, _UPSTREAM_STALE + " (decrypt.vue still uses window.confirm)", [
        "test_guidance_dialog_frontend.py::test_decrypt_guides_replace_native_confirms_and_cover_media_choices",
    ]),
    (None, _UPSTREAM_STALE + " (chatRealtime.js always opens the 'all' stream)", [
        "test_chat_realtime_scope_frontend.py::TestChatRealtimeScopeFrontend::test_realtime_store_pauses_stream_while_page_is_hidden",
        "test_chat_switch_performance_frontend.py::TestChatSwitchPerformanceFrontend::test_realtime_stream_is_singleton_and_burst_coalesced",
    ]),
    (None, _UPSTREAM_STALE + " (sns.vue has no 4-column format grid)", [
        "test_export_format_layout_frontend.py::TestExportFormatLayoutFrontend::test_sns_format_grid_is_stable",
    ]),
    (None, _UPSTREAM_STALE + " (desktop/src/main.cjs checks the three in-progress flags in a combined form)", [
        "test_wcdb_sidecar_watchdog_desktop.py::TestWcdbSidecarWatchdogDesktop::test_output_migration_and_backend_maintenance_remain_serialized",
    ]),
]


# Tests of upstream code the fork switched off in standalone mode but kept in the
# source. They run with standalone mode turned off for the named module only.
# These tests clear os.environ themselves, so WECHAT_TOOL_STANDALONE=0 would not
# survive; the module's own `is_standalone` binding is patched instead.
_UPSTREAM_MODE_TESTS: dict[str, tuple[str, str]] = {
    nodeid: (
        "wechat_decrypt_tool.native_core_lease",
        "upstream licence exchange (fork blocks it in standalone mode, 18f4dd1); HTTP is faked by the test",
    )
    for nodeid in (
        "test_native_core_license_policy.py::test_production_refresh_uses_challenge_and_device_proof",
        "test_native_core_license_policy.py::test_production_first_use_registers_anonymously_and_persists_credential_after_install",
        "test_native_core_license_policy.py::test_controlled_capsule_is_sent_only_with_an_anonymous_registration_challenge",
        "test_native_core_license_policy.py::test_production_renewal_uses_saved_device_credential_without_user_input",
        "test_native_core_license_policy.py::test_rejected_saved_credential_is_authoritative_and_disables_cache",
        "test_native_core_license_policy.py::test_production_refresh_rejects_broker_restart_after_challenge",
        "test_native_core_license_policy.py::test_production_refresh_rejects_proof_for_a_different_broker_state",
        "test_native_core_license_policy.py::test_license_http_response_is_strictly_validated",
    )
}


def _short_nodeid(item: pytest.Item) -> str:
    nodeid = item.nodeid.split("[", 1)[0]
    return nodeid[len("tests/"):] if nodeid.startswith("tests/") else nodeid


class _SkippedModule(pytest.Module):
    fork_skip_reason = ""

    def collect(self):
        pytest.skip(self.fork_skip_reason)


def pytest_pycollect_makemodule(module_path: Path, parent):
    entry = _SKIP_MODULES.get(module_path.name)
    if entry is None or entry[0]():
        return None
    module = _SkippedModule.from_parent(parent, path=module_path)
    module.fork_skip_reason = f"fork: {entry[1]}"
    return module


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skips: dict[str, str] = {}
    for condition, reason, nodeids in _SKIP_TESTS:
        if condition is not None and condition():
            continue
        for nodeid in nodeids:
            skips[nodeid] = f"fork: {reason}"

    modules = {}
    for item in items:
        nodeid = _short_nodeid(item)
        module = getattr(item, "module", None)
        if module is not None:
            modules[nodeid.split("::", 1)[0]] = module
        if nodeid in skips:
            item.add_marker(pytest.mark.skip(reason=skips[nodeid]))
        elif nodeid in _UPSTREAM_MODE_TESTS:
            item.add_marker(pytest.mark.fork_upstream_mode(_UPSTREAM_MODE_TESTS[nodeid][0]))

    # A renamed or deleted upstream test must not leave a stale entry behind.
    listed = set(_UPSTREAM_MODE_TESTS)
    for _, _, nodeids in _SKIP_TESTS:
        listed.update(nodeids)
    stale = []
    for nodeid in sorted(listed):
        file_name, *names = nodeid.split("::")
        target = modules.get(file_name)
        if target is None:
            continue
        for name in names:
            target = getattr(target, name, None)
        if target is None:
            stale.append(nodeid)
    if stale:
        raise pytest.UsageError("tests/fork_test_policy.py lists tests that no longer exist: " + ", ".join(stale))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "fork_upstream_mode(module): run with standalone mode off for that module (tests/fork_test_policy.py)",
    )


@pytest.fixture(autouse=True)
def _fork_upstream_mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    marker = request.node.get_closest_marker("fork_upstream_mode")
    if marker is not None:
        module = importlib.import_module(marker.args[0])
        monkeypatch.setattr(module, "is_standalone", lambda: False)
    yield


@pytest.fixture(autouse=True)
def _fork_isolated_key_store(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Keep every test away from the checkout's real `output/account_keys.json`.

    `key_store._KEY_STORE_PATH` is fixed when the module is first imported, usually before a
    test points WECHAT_TOOL_DATA_DIR at its own directory. In a checkout that holds real data
    the store then names the real account, which sorts first and becomes the default account
    of a synthetic world. A test that wants a key store sets this path itself.
    """
    from wechat_decrypt_tool import key_store

    monkeypatch.setattr(key_store, "_KEY_STORE_PATH", tmp_path_factory.mktemp("key-store") / "account_keys.json")
    yield
