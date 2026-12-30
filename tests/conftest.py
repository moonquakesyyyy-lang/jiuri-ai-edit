"""全量测试的公共 fixture（v2 后端）。

`hypit_health.probe()` 的探测结果带 60 秒进程内缓存（一次自检要跑多次 `icacls`，
实测 232ms，健康检查不能每次都付这个代价）。但单测会 monkeypatch 探测输入后反复调
`probe()`，共享缓存会让后面的用例看到前面构造的环境。这里统一在每个用例前后清缓存，
让用例与执行顺序无关。
"""
from __future__ import annotations

import pytest

from jiuri import hypit_health


@pytest.fixture(autouse=True)
def _reset_hypit_health_cache():
    hypit_health.clear_cache()
    yield
    hypit_health.clear_cache()

from pathlib import Path as _Path

# 开源检出不含 legacy/（.gitignore 排除原引擎源码）：依赖它的用例在收集阶段
# 就会因模块级加载 legacy/app/src/*.py 报错中断全量收集。legacy 不在时
# 整文件忽略；本机有 legacy 时照常全跑。
collect_ignore = []
if not (_Path(__file__).resolve().parent.parent / "legacy" / "app" / "src").is_dir():
    collect_ignore = [
        "legacy",
        "backend/test_crun_tts_e2e.py",
        "backend/test_model_probe.py",
        "backend/test_story_draft_integration.py",
        "test_hypit_bootstrap.py",
        "test_hypit_direct_browser.py",
        "test_hypit_native_draft_gate.py",
        "test_hypit_native_policy.py",
        "test_hypit_replicate_orchestrator.py",
        "test_hypit_result_limits.py",
    ]

# 第二轮（CI build-release #3）：第一轮只挡住收集期报错，运行期还有整文件/
# 个别用例依赖 legacy（import bch_*、读 legacy 文件、字幕样式组件读
# legacy/app/src/bch_core.py、Hypit 随包模板/config.ini 等）。legacy 不在时
# 整文件依赖的加入 collect_ignore，个别用例集中在此 skip；本机有 legacy
# 时全部照常跑。不删用例、不放宽断言。
_LEGACY_SRC = _Path(__file__).resolve().parent.parent / "legacy" / "app" / "src"
if not _LEGACY_SRC.is_dir():
    collect_ignore += [
        "backend/test_creation_generation_api.py",
        "backend/test_models_roles.py",
        "integration/test_hypit_product_chain.py",
        "test_hypit_ui_template_contract.py",
    ]

_LEGACY_DEPENDENT_TESTS = frozenset({
    'tests/backend/test_legacy_facade.py::test_facade_requires_v2_credential',
    'tests/backend/test_legacy_readiness.py::test_bootstrap_copies_are_identical',
    'tests/backend/test_legacy_readiness.py::test_health_diagnostic_failure_remains_visible',
    'tests/backend/test_legacy_readiness.py::test_ready_keeps_identity_and_auth_without_calling_health',
    'tests/backend/test_legacy_readiness.py::test_ready_responds_while_diagnostic_health_is_blocked',
    'tests/backend/test_legacy_session.py::test_staged_bootstrap_matches_build_source',
    'tests/backend/test_legacy_startup_import_order.py::test_server_import_completes_before_sdk_warmup',
    'tests/backend/test_model_hub.py::test_projected_minimax_v2_profile_keeps_protocol_for_relay',
    'tests/backend/test_model_hub.py::test_projected_profile_really_resolves_to_chosen_protocol',
    'tests/backend/test_model_hub.py::test_protocol_table_maps_onto_real_legacy_protocols',
    'tests/backend/test_model_hub_audit.py::test_each_protocol_projects_every_supported_use_on_unknown_relay',
    'tests/backend/test_model_hub_audit.py::test_modelless_tts_roundtrips_and_resolves',
    'tests/backend/test_model_hub_roundtrip.py::test_changed_endpoint_clears_both_engine_credentials',
    'tests/backend/test_model_hub_roundtrip.py::test_clear_primary_does_not_destroy_secondary',
    'tests/backend/test_model_hub_roundtrip.py::test_clear_secondary_keeps_primary_and_stays_cleared',
    'tests/backend/test_model_hub_roundtrip.py::test_clear_then_replace_both_tts_credentials_survives_engine_roundtrip',
    'tests/backend/test_model_hub_roundtrip.py::test_cleared_video_key_cannot_restore_engine_key',
    'tests/backend/test_model_hub_roundtrip.py::test_engine_sentinel_is_not_kept_after_endpoint_switch',
    'tests/backend/test_model_hub_roundtrip.py::test_replace_primary_keeps_engine_only_secondary',
    'tests/backend/test_model_hub_roundtrip.py::test_unassigned_uses_clear_local_and_engine_configuration',
    'tests/backend/test_model_hub_roundtrip.py::test_unassigned_video_role_does_not_fall_back_to_paid_role',
    'tests/backend/test_model_settings_url_infer.py::test_url_infer_agrees_with_legacy_official_hosts',
    'tests/backend/test_model_settings_url_infer.py::test_url_provider_hosts_match_legacy_host_table',
    'tests/backend/test_model_settings_url_infer.py::test_whitelist_values_match_legacy_protocols',
    'tests/backend/test_precut_engine.py::test_missing_font_fails_before_any_output_is_published',
    'tests/backend/test_precut_engine.py::test_source_change_after_render_blocks_publish',
    'tests/backend/test_precut_engine.py::test_source_hash_reads_are_bounded_per_execution',
    'tests/backend/test_precut_engine.py::test_three_keep_ranges_burn_subtitles_keep_audio_and_publish_once',
    'tests/backend/test_precut_integration.py::test_confirmed_precut_render_decodes_burns_and_rejects_repeat',
    'tests/backend/test_speech_render.py::test_burn_reuses_style_and_preserves_literal_exported_text',
    'tests/backend/test_speech_render.py::test_odd_dimensions_are_padded_and_subtitle_style_uses_final_size',
    'tests/backend/test_subtitle_engine.py::test_ass_controls_and_backslashes_are_literal_only_in_render_copy',
    'tests/backend/test_subtitle_engine.py::test_cancel_from_render_progress_cleans_partial_output',
    'tests/backend/test_subtitle_engine.py::test_font_missing_reports_specific_error_and_no_published_partial',
    'tests/backend/test_subtitle_engine.py::test_frozen_layout_prefers_executable_sibling_legacy_source',
    'tests/backend/test_subtitle_engine.py::test_resource_layout_fallback_remains_available',
    'tests/backend/test_subtitle_engine.py::test_video_burns_chinese_with_libass_preserves_audio_and_decodes',
    'tests/backend/test_subtitle_engine.py::test_video_render_source_change_blocks_publish',
    'tests/backend/test_subtitle_integration.py::test_video_prepare_confirm_burn_decode_and_original_hash_preserved',
    'tests/test_hypit_health.py::test_integrity_check_flags_low_ancestor',
    'tests/test_hypit_health.py::test_probe_keeps_enabled_true_even_when_browser_broken',
    'tests/test_hypit_health.py::test_probe_surfaces_browser_code_when_low',
    'tests/test_hypit_health.py::test_read_ini_picks_up_shipped_switches',
    'tests/test_hypit_health.py::test_read_ini_requires_authoring_enabled_for_hypit_writes',
    'tests/test_hypit_native_preparation.py::test_native_bundle_preserves_text_and_includes_picture_and_audio',
})

# 依赖未入库产物（docs/api-samples、frontend/dist 均不在开源检出里，
# CI 测试步在前端构建步之前）的用例：产物不在时 skip，在时照常跑。
_ARTIFACT_DEPENDENT_TESTS = {
    "tests/backend/test_contract_dto.py::test_samples_match_contract":
        "docs/api-samples",
    "tests/backend/test_electron_bootstrap.py::test_real_static_assets_are_not_gated":
        "frontend/dist/index.html",
}


def pytest_collection_modifyitems(items):
    root = _Path(__file__).resolve().parent.parent
    legacy_missing = not _LEGACY_SRC.is_dir()
    for item in items:
        base = item.nodeid.split("[")[0]
        if legacy_missing and base in _LEGACY_DEPENDENT_TESTS:
            item.add_marker(pytest.mark.skip(
                reason="缺少 legacy/app/src（原引擎源码不在本检出里）"))
        artifact = _ARTIFACT_DEPENDENT_TESTS.get(base)
        if artifact and not (root / artifact).exists():
            item.add_marker(pytest.mark.skip(
                reason=f"缺少 {artifact}（未入库产物不在本检出里）"))
