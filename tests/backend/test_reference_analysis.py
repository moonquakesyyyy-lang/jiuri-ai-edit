# -*- coding: utf-8 -*-
"""参考片深度拆解：适配层 / 存储 / 状态机 / 接口。

设计原则（照着写，别退化成"能跑就行"）：
- 上游字段变了不会击穿这里：所有用例都从"上游 JSON 的原始形状"出发，断言的是
  **九日标准结果的形状**，不是上游的。
- 失败要能被看见：不完整镜头表、时间轴重叠、非法路径，必须变成明确的降级或失败，
  **绝不能**渲染成"分析成功"。
- 不 mock 分析器进程：本文件只测纯逻辑与接口；真跑分析器的用例在最后一节，
  没有 `JIURI_REA_VIDEO_ROOT` 就跳过（不假装通过）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from jiuri.analysis import (adapter, runner, schema, store,
                            summary as summary_mod)


# ---------------------------------------------------------------------------
# 上游样本（形状与 rea-video 0.1.0 的真实 breakdown.json 一致）
# ---------------------------------------------------------------------------
def _shot(index: int, start: float, end: float, label: str = "ai_video",
          confidence: float = 0.78, **extra) -> dict:
    data = {
        "id": "shot_%03d" % index,
        "index": index,
        "start": start,
        "end": end,
        "duration": round(end - start, 3),
        "start_frame": int(start * 30),
        "end_frame": int(end * 30),
        "transition_in": "cut" if index > 1 else "start",
        "boundary_score": 0.0,
        "beats": [],
        "features": {"zoom_per_s": 0.02, "pan_px_per_s": 3.0,
                     "pan_dir_deg": 12.0, "rot_deg_per_s": 0.0},
        "faces": 0.0,
        "aspects": {
            "framing": {"measured": {"shot_size": "中景"}, "result": {"shot_size": "中景"}},
            "camera": {"measured": {"support": "moving"}, "result": {"support_zh": "移动机位"}},
            "lighting": {"result": {"quality": "柔光"}},
            "grade": {"result": {}},
            "editing": {"result": {}},
        },
        "overlay": {"background_changes": False, "boxes": []},
        "text": {"tracks": [], "text_coverage": 0.0, "items": []},
        "layers": [],
        "embedded_assets": [],
        "deterministic": {"facts": {"temporal_family": "dynamic"}, "probs": {}, "evidence": []},
        "assets": {"sheet": "shots/shot_%03d.jpg" % index,
                   "first_frame": "shots/shot_%03d_first.jpg" % index,
                   "last_frame": "shots/shot_%03d_last.jpg" % index},
        "vlm": None,
        "base": {"label": label, "label_zh": schema.label_zh(label),
                 "confidence": confidence, "probs": {label: confidence},
                 "decided_by": "deterministic", "evidence": ["纹理呈照片特征"],
                 "uncertain": None, "disputed": None},
        "material": {"origin": "ai_generated", "origin_zh": "AI 生成",
                     "has_real_material": False, "items": [], "references": []},
        "verdict": "AI 生成视频",
        "replication": {"label": label, "rule": "R07-product-hero",
                        "executor": "capsule_cinema",
                        "capsule": {"generation_type": "first_last_frame", "duration": 4}},
    }
    data.update(extra)
    return data


def _breakdown(shots: list[dict], duration: float = 7.5, **extra) -> dict:
    data = {
        "schema": "rea_video.breakdown.v1",
        "tool": {"name": "rea-video", "version": "0.1.0"},
        "source": {
            # 注意：上游会给绝对路径，适配层必须丢掉它
            "path": r"D:\九日AI剪辑输出\参考片.mp4",
            "filename": "参考片.mp4",
            "sha256_head": "a" * 64,
            "width": 720, "height": 1280, "fps": 30.0, "duration": duration,
            "vcodec": "h264", "aspect_ratio": "9:16", "has_audio": True, "rotation": 0,
        },
        "provenance": {"container": "mov,mp4", "encoder": "Lavf61.7.100",
                       "handlers": ["VideoHandler"], "creation_time": "",
                       "aigc": None, "hints": {}, "evidence": []},
        "summary": {"duration": duration, "shots": len(shots),
                    "verdict": "混合制作：AI 生成视频 100%",
                    "production_mix": [{"label": "ai_video", "label_zh": "AI 生成视频",
                                        "seconds": duration, "ratio": 1.0}],
                    "overlay_kinds": [], "confidence": 0.78,
                    "transitions": {"cut": max(0, len(shots) - 1), "start": 1},
                    "avg_shot_s": round(duration / max(1, len(shots)), 3),
                    "real_material": {}, "references": {}, "vlm": "未开 VLM",
                    "aspects": [], "packaging": [], "production": ""},
        "audio": {"has_audio": True, "duration": duration, "voice": {"present": True,
                                                                    "ratio": 0.6, "segments": [[0.0, 2.0]]},
                  "music": {"present": False, "ratio": 0.0, "segments": []},
                  "sfx": {"present": True, "count": 2, "types_zh": {"嗖/转场呼啸": 2},
                          "events": [{"t": 0.2, "type": "whoosh", "confidence": "low"}]},
                  "speech_likely": True, "music_likely": False, "tempo_bpm": None,
                  "beat_synced_edit": False},
        "global_layers": {"frozen_ratio": 0.0, "boxes": []},
        "whole_video_vlm": None,
        "shots": shots,
        "analysis": {"vlm": {"used": False, "status": "not_configured"}, "ocr": False,
                     "seconds": 14.1},
        "assets": {"storyboard": "storyboard.jpg", "audio_timeline": "audio.png"},
        "packaging": {"text_cues": [], "stickers": [], "counts": {}, "version": 2,
                      "summary_zh": [], "files": {"timeline": "packaging/timeline.json"}},
        "production_plan": {"model": "seedance-2.5", "model_name": "Seedance 2.5",
                            "calls": len(shots), "gen_shots": len(shots),
                            "summary": "AI 视频 %d 镜" % len(shots),
                            "units": [{"id": "G1", "kind": "generate", "label": "ai_video",
                                       "shots": [1], "start": 0.0, "end": duration,
                                       "calls": 1, "prompt": "不该出现",
                                       "refs": [{"tag": "@视频1"}]}]},
        "per_clip_audio": {"ratio": 2.0},
        "aspects": {}, "shooting_plan": {}, "audio_plan": {}, "sound_sources": {},
    }
    data.update(extra)
    return data


def _adapt(raw: dict, mode: dict | None = None) -> dict:
    return adapter.adapt(raw, analysis_id="ana_0123456789ab",
                         reference_asset_id="asset_abc",
                         asset={"name": "参考片.mp4", "duration": 7.5},
                         mode=mode or {"vlm": False, "ocr": False, "stems": False,
                                       "packaging": True})


# ---------------------------------------------------------------------------
# 适配层
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cue", [
    {"t0": 1.25, "t1": 3.5},
    {"start": 1.25, "end": 3.5},
    {"t0": 1.25, "t1": 3.5, "start": 0, "end": 0},
])
def test_packaging_cues_keep_upstream_times(cue):
    raw = _breakdown([_shot(1, 0, 7.5)])
    raw["packaging"]["text_cues"] = [{**cue, "kind": "subtitle", "text": "每天读书十分钟"}]
    result = _adapt(raw)
    assert result["packaging"]["text_cues"][0] == {
        "start": 1.25, "end": 3.5, "kind": "subtitle", "kind_zh": "", "text": "每天读书十分钟"}

def test_adapt_produces_standard_schema():
    raw = _breakdown([_shot(1, 0.0, 3.0), _shot(2, 3.0, 7.5)])
    result = _adapt(raw)
    assert result["schema"] == schema.SCHEMA
    assert result["schema_version"] == schema.SCHEMA_VERSION
    assert result["analysis_id"] == "ana_0123456789ab"
    assert result["reference_asset_id"] == "asset_abc"
    assert len(result["shots"]) == 2
    shot = result["shots"][0]
    assert shot["shot_id"] == "shot_001"
    assert shot["start"] == 0.0 and shot["end"] == 3.0
    assert shot["production"]["label"] == "ai_video"
    assert shot["production"]["label_zh"] == "AI 生成视频"
    assert shot["production"]["group"] == "generate"
    assert shot["preview"]["first"] == "shots/shot_001_first.jpg"


def test_adapt_never_leaks_absolute_paths():
    """上游给了 `D:\\...\\参考片.mp4`，标准结果里不能出现它。"""
    raw = _breakdown([_shot(1, 0.0, 7.5)])
    result = _adapt(raw)
    payload = json.dumps(result, ensure_ascii=False)
    assert "D:\\" not in payload
    assert "D:/" not in payload
    assert result["source"].get("path") is None
    # 文件名可以留（它不是路径）
    assert result["source"]["filename"] == "参考片.mp4"


def test_adapt_retains_visual_description_and_generation_prompts():
    shot = _shot(1, 0, 7.5, vlm={"description": "手指翻开书页，桌面柔光",
        "replication": {"video_prompt": "镜头推进，书页翻到下一页", "image_prompt": "桌面上的书，近景"}})
    shot["replication"]["capsule"]["prompt"] = "上游胶囊的后备提示词"
    result = _adapt(_breakdown([shot]))["shots"][0]
    assert result["description"] == "手指翻开书页，桌面柔光"
    assert result["replication_hint"]["video_prompt"] == "镜头推进，书页翻到下一页"
    assert result["replication_hint"]["prompt_source"] == "vlm"
    assert result["material"]["items"] == []
    shot["review"] = {"description": "人工复核的画面描述", "replication": {"video_prompt": "复核后的翻页动作"}}
    reviewed = _adapt(_breakdown([shot]))["shots"][0]
    assert reviewed["description"] == "人工复核的画面描述"
    assert reviewed["replication_hint"]["video_prompt"] == "复核后的翻页动作"


def test_adapt_generation_text_rejects_objects_and_bounds_length():
    shot = _shot(1, 0, 7.5, vlm={"description": {"unexpected": True},
        "replication": {"video_prompt": {"unexpected": True}}})
    analysis = _adapt(_breakdown([shot]))
    result = analysis["shots"][0]
    assert result["description"] == ""
    assert "video_prompt" not in result["replication_hint"]
    shot["replication"]["capsule"]["prompt"] = "镜头" * 3000
    result = _adapt(_breakdown([shot]))["shots"][0]
    assert len(result["replication_hint"]["video_prompt"]) == 4001


def test_adapt_rejects_visual_prompt_examples_copied_by_local_model():
    shot = _shot(1, 0, 7.5, vlm={
        "description": "镜头内容：主体、动作、场景、景别、运镜、光线",
        "replication": {
            "image_prompt": "复刻首帧的中文图像提示词（主体、构图、光线、风格，具体可执行）",
            "video_prompt": "复刻该镜头的中文视频提示词：写清动作过程和结束状态、运镜；只写想要的内容，不写否定句",
        },
    })
    shot["replication"]["capsule"]["prompt"] = shot["vlm"]["replication"]["video_prompt"]
    analysis = _adapt(_breakdown([shot]))
    result = analysis["shots"][0]
    assert result["description"] == ""
    assert "video_prompt" not in result["replication_hint"]
    assert "image_prompt" not in result["replication_hint"]
    assert result["needs_confirmation"]
    assert "visual_text_incomplete" in result["confirmation_reasons"]
    assert "#1 看图结果缺少具体画面描述" in summary_mod.build_digest(analysis)["unsure"]
    assert result["visual_evidence"] == {"observed": True, "source": "vlm", "description_available": False}
    shot["review"] = {"description": "彩色竖条占满画面，左上角显示计时数字",
                      "replication": {"video_prompt": "彩色竖条背景，底部斜带横向移动"}}
    reviewed = _adapt(_breakdown([shot]))["shots"][0]
    assert reviewed["description"] == shot["review"]["description"]
    assert reviewed["replication_hint"]["video_prompt"] == shot["review"]["replication"]["video_prompt"]
    assert "visual_text_incomplete" not in reviewed["confirmation_reasons"]


def test_adapt_rejects_path_escape_in_previews():
    shot = _shot(1, 0.0, 7.5)
    shot["assets"] = {"sheet": "../../etc/passwd", "first_frame": "D:\\abs\\x.jpg",
                      "last_frame": "/etc/hosts"}
    result = _adapt(_breakdown([shot]))
    preview = result["shots"][0]["preview"]
    assert preview["sheet"] == ""
    assert preview["first"] == ""
    assert preview["last"] == ""
    # 三张图全丢 ⇒ 必须报降级，不能静默
    assert any(d["code"] == "FRAME_READ_DEGRADED" for d in result["degradations"])


def test_adapt_unknown_label_degrades_to_unknown():
    shot = _shot(1, 0.0, 7.5, label="hologram_render")
    result = _adapt(_breakdown([shot]))
    production = result["shots"][0]["production"]
    assert production["label"] == "unknown"
    assert production["label_zh"] == "待确认"
    assert result["shots"][0]["needs_confirmation"] is True
    assert "unknown_label" in result["shots"][0]["confirmation_reasons"]


def test_adapt_marks_partial_when_vlm_off():
    raw = _breakdown([_shot(1, 0.0, 7.5)])
    result = _adapt(raw)
    assert result["state"] == "partial", "没跑视觉模型绝不能报 succeeded"
    codes = [d["code"] for d in result["degradations"]]
    assert "VLM_NOT_CONFIGURED" in codes
    assert "OCR_DISABLED" in codes
    # 没有视觉模型 ⇒ 每镜都要人工确认
    assert all(shot["needs_confirmation"] for shot in result["shots"])
    assert "no_visual_model" in result["shots"][0]["confirmation_reasons"]


def test_adapt_reports_vlm_failure_explicitly():
    raw = _breakdown([_shot(1, 0.0, 7.5)])
    raw["analysis"]["vlm"] = {"used": False, "status": "failed"}
    result = _adapt(raw, mode={"vlm": True, "ocr": True, "stems": False, "packaging": True})
    codes = [d["code"] for d in result["degradations"]]
    assert "VLM_ALL_FAILED" in codes


def test_partial_visual_success_keeps_missing_shot_pending():
    raw = _breakdown([
        _shot(1, 0, 3, vlm={"description": "手指翻书", "label_probs": {"live_action": 1}}),
        _shot(2, 3, 7.5),
    ])
    raw["analysis"]["vlm"] = {"used": True, "status": "partial", "ok_shots": 1, "whole_ok": True}
    result = _adapt(raw, mode={"vlm": True, "ocr": True, "stems": True})
    first, second = result["shots"]
    assert "no_visual_model" not in first["confirmation_reasons"]
    assert second["needs_confirmation"] and "no_visual_model" in second["confirmation_reasons"]
    assert first["visual_evidence"] == {"observed": True, "source": "vlm", "description_available": True}
    assert second["visual_evidence"] == {"observed": False, "source": "deterministic", "description_available": False}
    assert result["analyzer"]["visual_coverage"] == {
        "observed_shots": 1, "total_shots": 2, "described_shots": 1, "status": "partial"}
    digest = summary_mod.build_digest(result)
    assert digest["vlm_used"] is True
    assert "#2 缺少逐镜看图证据" in digest["unsure"]
    assert "逐镜看图覆盖 1/2 镜" in summary_mod.digest_to_prompt(digest)


def test_whole_visual_result_does_not_mark_unseen_shots_observed():
    raw = _breakdown([_shot(1, 0, 7.5)])
    raw["analysis"]["vlm"] = {"used": True, "status": "partial", "whole_ok": True, "ok_shots": 0}
    result = _adapt(raw, mode={"vlm": True, "stems": True})
    assert "no_visual_model" in result["shots"][0]["confirmation_reasons"]
    assert summary_mod.build_digest(result)["vlm_used"] is False


def test_requested_visual_failure_and_review_have_distinct_evidence():
    raw = _breakdown([_shot(1, 0, 7.5, review={"description": "复核的书本镜头"})])
    raw["analysis"]["vlm"] = {"used": False, "status": "failed"}
    result = _adapt(raw, mode={"vlm": True, "stems": True})
    assert result["shots"][0]["visual_evidence"]["source"] == "review"
    assert "no_visual_model" not in result["shots"][0]["confirmation_reasons"]
    assert summary_mod.build_digest(result)["vlm_used"] is False


def test_adapt_overlapping_shots_must_fail():
    """两镜重叠 1 秒：绝对不能悄悄裁开当成功，必须 failed。"""
    raw = _breakdown([_shot(1, 0.0, 4.0), _shot(2, 3.0, 7.5)])
    result = _adapt(raw)
    assert result["state"] == "failed"
    codes = [issue["code"] for issue in result["timeline_issues"]]
    assert "SHOT_OVERLAP" in codes


def test_adapt_out_of_bounds_must_fail():
    raw = _breakdown([_shot(1, 0.0, 7.5), _shot(2, 7.5, 12.0)])
    result = _adapt(raw)
    assert result["state"] == "failed"
    assert "SHOT_OUT_OF_BOUNDS" in [i["code"] for i in result["timeline_issues"]]


def test_adapt_empty_shot_table_is_failure_not_success():
    raw = _breakdown([])
    result = _adapt(raw)
    assert result["state"] == "failed"
    assert result["shots"] == []
    assert any(d["code"] == "NO_SHOTS" for d in result["degradations"])


def test_adapt_records_gap_as_warning_only():
    raw = _breakdown([_shot(1, 0.0, 3.0), _shot(2, 4.0, 7.5)])
    result = _adapt(raw)
    assert result["state"] == "partial"      # 有洞但结果仍可用
    assert "SHOT_COVERAGE_GAP" in [d["code"] for d in result["degradations"]]


def test_adapt_rejects_non_object():
    with pytest.raises(schema.AnalysisError) as exc:
        _adapt(["not", "a", "dict"])         # type: ignore[arg-type]
    assert exc.value.code == "E_ANALYSIS_INVALID"


def test_suspicious_shot_count_flags_single_shot_long_clip():
    """P1 实测：24 秒只切出 1 镜 = 内容门整片漏检。必须显式标出来，不能当"一镜到底"。"""
    raw = _breakdown([_shot(1, 0.0, 24.0)], duration=24.0)
    result = _adapt(raw)
    codes = {d["code"] for d in result["degradations"]}
    assert "SHOT_COVERAGE_SUSPICIOUS" in codes
    assert result["state"] == "partial"
    assert result["shots"][0]["needs_confirmation"] is True
    assert "shots_suspicious" in result["shots"][0]["confirmation_reasons"]


def test_suspicious_shot_count_flags_long_average():
    raw = _breakdown([_shot(1, 0.0, 12.0), _shot(2, 12.0, 24.0), _shot(3, 24.0, 36.0)],
                     duration=36.0)
    result = _adapt(raw)
    assert "SHOT_COVERAGE_SUSPICIOUS" in {d["code"] for d in result["degradations"]}


def test_suspicious_shot_count_ignores_short_clip():
    """短片子只有 1 镜是正常的（7 秒成片常是一条），不能误报。"""
    raw = _breakdown([_shot(1, 0.0, 7.5)], duration=7.5)
    result = _adapt(raw)
    assert "SHOT_COVERAGE_SUSPICIOUS" not in {d["code"] for d in result["degradations"]}


def test_suspicious_shot_count_ignores_dense_cuts():
    shots = [_shot(i + 1, i * 1.0, (i + 1) * 1.0) for i in range(30)]
    raw = _breakdown(shots, duration=30.0)
    result = _adapt(raw)
    assert "SHOT_COVERAGE_SUSPICIOUS" not in {d["code"] for d in result["degradations"]}


def test_adapt_sorts_shots_by_time_not_index():
    raw = _breakdown([_shot(2, 3.0, 7.5), _shot(1, 0.0, 3.0)])
    result = _adapt(raw)
    assert [s["index"] for s in result["shots"]] == [1, 2]
    assert result["shots"][0]["start"] == 0.0


def test_adapt_does_not_carry_upstream_prompts():
    """上游生产计划的 prompt/refs 是给它自己的编排器的，不能带过来诱导误用。"""
    raw = _breakdown([_shot(1, 0.0, 7.5)])
    result = _adapt(raw)
    unit = result["production_plan"]["units"][0]
    assert "prompt" not in unit and "refs" not in unit
    assert result["production_plan"]["calls"] == 1


def test_adapt_reconfirmation_reasons_are_objective():
    shot = _shot(1, 0.0, 7.5, confidence=0.4)
    shot["base"]["uncertain"] = "画面疑似混合"
    shot["base"]["disputed"] = "两个读取器结论不同"
    result = _adapt(_breakdown([shot]))
    reasons = set(result["shots"][0]["confirmation_reasons"])
    assert {"confidence_below_threshold", "upstream_uncertain",
            "readers_disagree", "no_visual_model"} <= reasons


# ---------------------------------------------------------------------------
# 摘要
# ---------------------------------------------------------------------------
def test_digest_is_reproducible():
    raw = _breakdown([_shot(1, 0.0, 3.0), _shot(2, 3.0, 7.5)])
    first = summary_mod.build_digest(_adapt(raw))
    second = summary_mod.build_digest(_adapt(raw))
    assert first["fingerprint"] == second["fingerprint"]


def test_digest_changes_when_content_changes():
    a = summary_mod.build_digest(_adapt(_breakdown([_shot(1, 0.0, 7.5)])))
    b = summary_mod.build_digest(_adapt(_breakdown([_shot(1, 0.0, 3.0),
                                                    _shot(2, 3.0, 7.5)])))
    assert a["fingerprint"] != b["fingerprint"]


def test_digest_prompt_stays_within_budget():
    shots = [_shot(i + 1, i * 1.0, (i + 1) * 1.0) for i in range(40)]
    digest = summary_mod.build_digest(_adapt(_breakdown(shots, duration=40.0)))
    prompt = summary_mod.digest_to_prompt(digest)
    assert len(prompt) <= summary_mod.PROMPT_CHAR_BUDGET + 1
    assert "【参考片拆解】" in prompt


def test_digest_separates_borrow_and_avoid():
    """合规立场：可借鉴的做法与不能照搬的做法必须分开给，不能让模型自己发挥。"""
    digest = summary_mod.build_digest(_adapt(_breakdown([_shot(1, 0.0, 7.5)])))
    assert digest["borrow"] and digest["avoid"]
    assert not set(digest["borrow"]) & set(digest["avoid"])


def test_digest_lists_evidence_gaps():
    digest = summary_mod.build_digest(_adapt(_breakdown([_shot(1, 0.0, 7.5)])))
    assert digest["degraded"] is True
    assert digest["unsure"], "降级分析必须在摘要里给出证据不足点"


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def test_store_rejects_bad_analysis_id(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    for bad in ("../etc", "ana_xyz", "", "ana_0123456789abc"):
        with pytest.raises(schema.AnalysisError):
            store.analysis_dir(bad)


def test_store_rejects_artifact_escape(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    for bad in ("../../x.jpg", "D:\\x.jpg", "/etc/hosts", ""):
        with pytest.raises(schema.AnalysisError):
            store.artifact_path(analysis_id, bad)


def test_store_roundtrip_and_atomic_write(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    result = _adapt(_breakdown([_shot(1, 0.0, 7.5)]))
    result["analysis_id"] = analysis_id
    store.write_meta(analysis_id, {"analysis_id": analysis_id, "state": "partial",
                                   "reference_asset_id": "asset_abc",
                                   "created_at": "2026-11-03T00:00:00+08:00",
                                   "mode": {"vlm": False}})
    store.write_analysis(analysis_id, result)
    loaded = store.read_analysis(analysis_id)
    assert loaded["schema"] == schema.SCHEMA
    assert loaded["shots"][0]["shot_id"] == "shot_001"
    # 没有残留 .tmp 文件
    leftovers = list(store.analysis_dir(analysis_id).glob("*.tmp"))
    assert leftovers == []


def test_store_rejects_wrong_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    with pytest.raises(schema.AnalysisError):
        store.write_analysis(analysis_id, {"schema": "something.else.v9"})


def test_confirmation_rejects_unknown_shot(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    result = _adapt(_breakdown([_shot(1, 0.0, 7.5)]))
    result["analysis_id"] = analysis_id
    store.write_analysis(analysis_id, result)
    with pytest.raises(schema.AnalysisError):
        store.write_confirmation(analysis_id, {"confirmed_shot_ids": ["shot_999"]})


def test_confirmation_rejects_invalid_range(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    result = _adapt(_breakdown([_shot(1, 0.0, 7.5)]))
    result["analysis_id"] = analysis_id
    store.write_analysis(analysis_id, result)
    with pytest.raises(schema.AnalysisError):
        store.write_confirmation(analysis_id, {"adopted_shots": [
            {"shot_id": "shot_001", "reference_start_seconds": 5.0,
             "reference_end_seconds": 2.0}]})
    with pytest.raises(schema.AnalysisError):
        store.write_confirmation(analysis_id, {"adopted_shots": [
            {"shot_id": "shot_001", "reference_start_seconds": 0.0,
             "reference_end_seconds": 999.0}]})


def test_confirmation_updates_summary_in_result(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    analysis_id = store.new_analysis_id()
    result = _adapt(_breakdown([_shot(1, 0.0, 3.0), _shot(2, 3.0, 7.5)]))
    result["analysis_id"] = analysis_id
    store.write_analysis(analysis_id, result)
    record = store.write_confirmation(analysis_id, {
        "confirmed_shot_ids": ["shot_001"],
        "adopted_shots": [{"shot_id": "shot_001"}],
    })
    assert record["confirmed_shot_ids"] == ["shot_001"]
    reloaded = store.read_analysis(analysis_id)
    assert reloaded["confirmation"]["confirmed"] is True
    assert reloaded["confirmation"]["pending_shots"] == 1     # shot_002 还没确认


def test_list_analyses_filters_by_asset(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    ids = []
    for asset_id in ("asset_1", "asset_2"):
        analysis_id = store.new_analysis_id()
        ids.append(analysis_id)
        store.write_meta(analysis_id, {"analysis_id": analysis_id, "state": "partial",
                                       "reference_asset_id": asset_id,
                                       "created_at": "2026-11-03T00:00:0%d+08:00" % len(ids)})
    items = store.list_analyses(reference_asset_id="asset_2")
    assert len(items) == 1
    assert items[0]["reference_asset_id"] == "asset_2"


def test_find_by_client_request_ignores_list_display_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    target = "analysis-idempotency-201"
    for index in range(201):
        analysis_id = store.new_analysis_id()
        store.write_meta(analysis_id, {
            "analysis_id": analysis_id,
            "state": "queued",
            "reference_asset_id": "asset-%d" % index,
            "client_request_id": target if index == 200 else "other-%d" % index,
            "created_at": "2026-11-03T00:00:%02d+08:00" % (index % 60),
        })
    found = store.find_by_client_request(target)
    assert found is not None
    assert found["client_request_id"] == target


def test_recover_interrupted_scans_beyond_200_records(service, tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    target = ""
    for index in range(201):
        analysis_id = store.new_analysis_id()
        state = "running" if index == 200 else "succeeded"
        store.write_meta(analysis_id, {
            "analysis_id": analysis_id,
            "state": state,
            "stage": "analyzing" if state == "running" else "done",
            "reference_asset_id": "asset-%d" % index,
            "created_at": "2026-11-03T00:00:%02d+08:00" % (index % 60),
        })
        if state == "running":
            target = analysis_id
    assert target
    recovered = service.analysis.recover_interrupted()
    assert target in recovered
    assert store.read_meta(target)["state"] == "failed"


# ---------------------------------------------------------------------------
# 运行器（不启进程）
# ---------------------------------------------------------------------------
def test_build_argv_offline_mode():
    config = runner.RunnerConfig(python="python", source_root=Path("C:/x"),
                                 ffmpeg_dir="C:/ff", models_dir="C:/m")
    argv = runner.build_argv(config, "C:/v.mp4", Path("C:/out"),
                             runner.AnalysisMode(vlm=False, ocr=False, packaging=False,
                                                 stems=False))
    assert argv[:4] == ["python", "-m", "rea_video", "decompose"]
    assert "C:/v.mp4" in argv
    assert "--no-vlm" in argv and "--vlm" not in argv
    assert "--no-ocr" in argv
    assert "--no-packaging" in argv
    assert "--no-stems" in argv


def test_build_argv_vlm_mode_has_no_negations():
    config = runner.RunnerConfig(python="python", source_root=Path("C:/x"))
    argv = runner.build_argv(config, "C:/v.mp4", Path("C:/out"),
                             runner.AnalysisMode(vlm=True, ocr=True, packaging=True,
                                                 stems=True, workers=2))
    assert "--vlm" in argv and "--no-vlm" not in argv
    assert "--no-ocr" not in argv and "--no-packaging" not in argv
    assert "--workers" in argv


def test_runner_env_isolates_pythonpath():
    config = runner.RunnerConfig(python="python", source_root=Path("C:/upstream"),
                                 ffmpeg_dir="C:/ff/bin", models_dir="C:/models")
    env = config.env()
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(Path("C:/upstream"))
    assert env["PATH"].split(os.pathsep)[0] == "C:/ff/bin"
    assert env["REA_VIDEO_MODELS"] == "C:/models"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_ascii_work_dir_is_ascii():
    """上游 cv2.imread 只认 ANSI 路径：工作目录必须是纯 ASCII。"""
    path = runner._ascii_dir()
    try:
        assert str(path).isascii(), str(path)
    finally:
        runner.cleanup(path)


def test_unicode_image_bridge_reads_and_writes_real_jpeg(tmp_path):
    # cv2/numpy 只在 legacy/vendor 嵌入式 Python 里，CI 依赖不含 opencv；
    # 本机有完整环境时照常跑真实桥接。
    pytest.importorskip("cv2")
    pytest.importorskip("numpy")
    import subprocess
    import sys
    directory = tmp_path / "中文 工作目录"
    directory.mkdir()
    source = tmp_path / "modules"
    source.mkdir()
    (source / "rea_video.py").write_text(
        "import cv2, numpy as np, sys\nfrom pathlib import Path\n"
        "out = Path(sys.argv[sys.argv.index('-o') + 1])\nout.mkdir(exist_ok=True)\n"
        "image = np.full((32, 48, 3), 128, dtype=np.uint8)\n"
        "assert cv2.imwrite(str(out/'预览.jpg'), image)\n"
        "loaded = cv2.imread(str(out/'预览.jpg'))\n"
        "assert loaded.shape == image.shape\n"
        "assert abs(float(loaded.mean()) - 128) < 1\n"
        "assert cv2.imread(str(out/'missing.jpg')) is None\n", encoding="utf-8")
    config = runner.RunnerConfig(sys.executable, source)
    argv = runner.build_argv(config, "input.mp4", directory, runner.AnalysisMode.from_dict({}))
    result = subprocess.run(argv, env=config.env(), capture_output=True, timeout=15,
                            creationflags=runner.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stderr


def test_probe_reports_unavailable_without_source(tmp_path):
    report = runner.probe_environment(runner.resolve_config(source_root=tmp_path / "nope"))
    assert report["available"] is False
    assert report["reason"]


def test_analysis_mode_from_dict_clamps_workers():
    mode = runner.AnalysisMode.from_dict({"workers": 99, "vlm": 1, "ocr": "0"})
    assert mode.workers == 8
    assert mode.vlm is True
    assert mode.ocr is False


def test_analysis_mode_parses_string_booleans():
    """`"0"` / `"false"` 在 Python 里是真值：不收敛会把"关"理解成"开"。"""
    for raw, expected in (("0", False), ("false", False), ("no", False), ("off", False),
                          ("1", True), ("true", True), ("yes", True)):
        assert runner.AnalysisMode.from_dict({"ocr": raw}).ocr is expected, raw
    assert runner.AnalysisMode.from_dict({}).ocr is True          # 默认开
    assert runner.AnalysisMode.from_dict({"vlm": None}).vlm is False


def test_offline_mode_disables_vlm_and_defaults_to_network_isolation():
    assert runner.AnalysisMode.from_dict({}).offline_only is True
    assert runner.AnalysisMode.from_dict({"vlm": True}).offline_only is False
    mode = runner.AnalysisMode.from_dict({"vlm": "true", "offline_only": "true"})
    assert mode.vlm is False
    assert mode.to_dict()["offline_only"] is True
    assert runner.AnalysisMode.from_dict({"offline_only": "false"}).offline_only is False


def test_offline_analyzer_process_blocks_real_socket_connection(tmp_path):
    import socket
    import subprocess
    import sys
    source = tmp_path / "source"
    source.mkdir()
    (source / "rea_video.py").write_text(
        "import socket, sys\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', int(sys.argv[-1])), timeout=1)\n"
        "except OSError as exc:\n"
        "    assert 'Offline analysis: network access disabled' in str(exc), str(exc)\n"
        "    print('BLOCKED', flush=True)\n"
        "else:\n"
        "    raise AssertionError('connection reached listening server')\n", encoding="utf-8")
    listener = socket.socket()
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        config = runner.RunnerConfig(sys.executable, source)
        mode = runner.AnalysisMode.from_dict({})
        argv = runner.build_argv(config, "input.mp4", tmp_path / "out", mode)
        argv.append(str(listener.getsockname()[1]))
        result = subprocess.run(argv, env=config.env(), capture_output=True,
                                timeout=10, creationflags=runner.CREATE_NO_WINDOW)
        assert result.returncode == 0, result.stderr
        assert b"BLOCKED" in result.stdout
        listener.settimeout(0.1)
        with pytest.raises(socket.timeout):
            listener.accept()
    finally:
        listener.close()


def test_resolve_python_never_returns_frozen_exe(monkeypatch):
    """打包后 sys.executable 是 jiuri-backend.exe，拿它当 python 必然失败。"""
    monkeypatch.setattr(runner.sys, "frozen", True, raising=False)
    monkeypatch.delenv("JIURI_ANALYSIS_PYTHON", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: r"C:\fake\python.exe"
                        if name == "python" else None)
    resolved = runner.resolve_python()
    assert resolved.lower().endswith("python.exe")
    assert "jiuri-backend" not in resolved.lower()


def test_resolve_python_honours_explicit_override(monkeypatch, tmp_path):
    fake = tmp_path / "python.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("JIURI_ANALYSIS_PYTHON", str(fake))
    assert runner.resolve_python() == str(fake)


def test_resolve_python_returns_empty_when_frozen_without_python(monkeypatch):
    monkeypatch.setattr(runner.sys, "frozen", True, raising=False)
    monkeypatch.delenv("JIURI_ANALYSIS_PYTHON", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: None)
    assert runner.resolve_python() == ""


def test_analysis_error_status_mapping():
    assert schema.AnalysisError("E_ANALYZER_MISSING", "x").status == 503
    assert schema.AnalysisError("E_ANALYSIS_MISSING", "x").status == 404
    assert schema.AnalysisError("E_VALIDATION", "x").status == 422
    assert schema.AnalysisError("E_SOMETHING_NEW", "x").status == 500


# ---------------------------------------------------------------------------
# HTTP 接口
# ---------------------------------------------------------------------------
def test_health_reports_reference_analysis_capability(api):
    status, body, _ = api.get("/api/v1/health")
    assert status == 200
    cap = body["capabilities"]["reference_analysis"]
    assert "available" in cap
    # 出厂包带 vendor/rea-video，开发机可能没还原；这里只锁"如实上报"这一条契约：
    # 报可用就必须真有配置，报不可用就必须给出原因 —— 不允许假装能跑。
    if cap["available"]:
        assert runner.resolve_config() is not None
    else:
        assert cap["reason"]


def test_capability_endpoint_never_500(api):
    status, body, _ = api.get("/api/v1/analyses/capability")
    assert status == 200
    assert "available" in body and "modes" in body


def test_create_analysis_rejects_unknown_asset(api):
    status, body, _ = api.post("/api/v1/analyses", {"reference_asset_id": "asset_nope"})
    assert status == 404
    assert body["error"]["code"] == "E_ASSET_MISSING"


def test_create_analysis_requires_asset_id(api):
    status, body, _ = api.post("/api/v1/analyses", {})
    assert status == 422
    assert body["error"]["code"] == "E_VALIDATION"


@pytest.mark.parametrize("confirmed", [None, False, "true", 1])
def test_visual_analysis_requires_explicit_fee_confirmation(api, confirmed):
    status, body, _ = api.post("/api/v1/analyses", {"reference_asset_id": "asset_nope",
        "mode": {"vlm": True}, "offline_only": False, "visual_fee_confirmed": confirmed})
    assert status == 422 and body["error"]["code"] == "E_VISUAL_FEE_CONFIRM"


def test_visual_confirmation_allows_existing_creation_path(api):
    status, body, _ = api.post("/api/v1/analyses", {"reference_asset_id": "asset_nope",
        "mode": {"vlm": True}, "offline_only": False, "visual_fee_confirmed": True})
    assert status == 404 and body["error"]["code"] == "E_ASSET_MISSING"


def test_unknown_analysis_id_is_404(api):
    status, body, _ = api.get("/api/v1/analyses/ana_ffffffffffff")
    assert status == 404


def test_malformed_analysis_id_is_422(api):
    status, body, _ = api.get("/api/v1/analyses/not-an-id")
    assert status == 422
    assert body["error"]["code"] == "E_ANALYSIS_ID_INVALID"


def _seed_result(service, asset_id: str = "asset_abc") -> str:
    """手工种一份"已完成的分析"，用来测接口而不跑真实分析器。"""
    analysis_id = store.new_analysis_id()
    result = _adapt(_breakdown([_shot(1, 0.0, 3.0), _shot(2, 3.0, 7.5)]))
    result["analysis_id"] = analysis_id
    result["reference_asset_id"] = asset_id
    store.write_meta(analysis_id, {"analysis_id": analysis_id, "state": "partial",
                                   "reference_asset_id": asset_id,
                                   "created_at": "2026-11-03T00:00:00+08:00",
                                   "mode": {"vlm": False}})
    store.write_analysis(analysis_id, result)
    return analysis_id


def test_result_endpoint_exposes_signed_preview_urls(service, api):
    analysis_id = _seed_result(service)
    status, body, _ = api.get("/api/v1/analyses/%s/result" % analysis_id)
    assert status == 200
    assert body["schema"] == schema.SCHEMA
    shot = body["shots"][0]
    urls = shot["preview"]["urls"]
    assert set(urls) == {"sheet", "first", "last"}
    assert all("/api/v1/analyses/%s/" % analysis_id in url for url in urls.values())
    assert "sig=" in urls["first"]


def test_artifact_requires_valid_signature(service, api):
    analysis_id = _seed_result(service)
    status, body, _ = api.get("/api/v1/analyses/%s/artifacts/storyboard" % analysis_id)
    assert status == 422
    assert "sig" in body["error"]["message"] or "无效" in body["error"]["message"]


def test_adopt_plan_blocks_everything_before_confirmation(service, api):
    analysis_id = _seed_result(service)
    status, body, _ = api.get("/api/v1/analyses/%s/adopt-plan" % analysis_id)
    assert status == 200
    assert body["ready"] is False
    assert body["ready_count"] == 0
    assert body["shot_mapping"] == []
    assert {b["reason"] for b in body["blocked"]} == {"unconfirmed"}


def test_adopt_plan_only_returns_range_and_never_picks_source(service, api):
    analysis_id = _seed_result(service)
    status, body, _ = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                               {"confirmed_shot_ids": ["shot_001", "shot_002"]})
    assert status == 200, body
    status, body, _ = api.get("/api/v1/analyses/%s/adopt-plan" % analysis_id)
    assert status == 200
    assert body["ready"] is True
    assert len(body["shot_mapping"]) == 2
    assert all(item["source_asset_id"] == "" for item in body["shot_mapping"])
    assert body["shot_mapping"][0]["reference_start_seconds"] == 0.0
    assert body["shot_mapping"][0]["reference_end_seconds"] == 3.0


def test_adopt_plan_marks_generate_strategy_with_warning(service, api):
    analysis_id = _seed_result(service)
    api.post("/api/v1/analyses/%s/confirm" % analysis_id,
             {"confirmed_shot_ids": ["shot_001", "shot_002"]})
    status, body, _ = api.get("/api/v1/analyses/%s/adopt-plan" % analysis_id)
    shot = body["shots"][0]
    assert shot["source_strategy"] == "generate"
    assert any("生成本镜素材" in w and "确认单次费用后提交" in w for w in shot["warnings"])


def test_digest_endpoint_returns_prompt(service, api):
    analysis_id = _seed_result(service)
    status, body, _ = api.get("/api/v1/analyses/%s/digest" % analysis_id)
    assert status == 200
    assert body["digest"]["fingerprint"]
    assert body["prompt"].startswith("【参考片拆解】")


def test_log_is_redacted(service, api):
    analysis_id = _seed_result(service)
    store.append_log(analysis_id, r"读取 D:\九日AI剪辑输出\参考片.mp4 失败")
    status, body, _ = api.get("/api/v1/analyses/%s/log" % analysis_id)
    assert status == 200
    assert "D:\\九日AI剪辑输出" not in body["log"]
    assert "<本地路径>" in body["log"]


def test_cancel_rejects_finished_analysis(service, api):
    analysis_id = _seed_result(service)      # state = partial（终态）
    status, body, _ = api.post("/api/v1/analyses/%s/cancel" % analysis_id)
    assert status == 409
    assert body["error"]["code"] == "E_CONFLICT"


def test_list_analyses_returns_seeded_item(service, api):
    analysis_id = _seed_result(service, asset_id="asset_list")
    status, body, _ = api.get("/api/v1/analyses?reference_asset_id=asset_list")
    assert status == 200
    assert body["count"] == 1
    assert body["analyses"][0]["analysis_id"] == analysis_id


def test_list_and_snapshot_use_same_summary_field(service, api):
    """列表项与单条快照的摘要字段名必须一致（早期一个叫 summary 一个叫 summary_brief）。"""
    analysis_id = _seed_result(service, asset_id="asset_field")
    status, body, _ = api.get("/api/v1/analyses?reference_asset_id=asset_field")
    item = body["analyses"][0]
    assert "summary_brief" in item
    assert item["summary_brief"] == item["summary"]      # 兼容别名指向同一份
    for key in ("stage", "progress", "message"):        # 列表也要能显示"正在拆解 40%"
        assert key in item
    status, snap, _ = api.get("/api/v1/analyses/" + analysis_id)
    assert "summary_brief" in snap["analysis"]


def test_with_result_decorates_preview_urls(service, api):
    """`with_result=true` 的结果也必须带签名 URL，否则截图全空。"""
    analysis_id = _seed_result(service)
    status, body, _ = api.get("/api/v1/analyses/%s?with_result=true" % analysis_id)
    assert status == 200
    result = body["analysis"]["analysis"]
    assert result["schema"] == schema.SCHEMA
    urls = result["shots"][0]["preview"]["urls"]
    assert set(urls) == {"sheet", "first", "last"}
    assert "sig=" in urls["first"]
    assert "sig=" in result["artifacts"]["storyboard"]["url"]


def test_confirm_returns_updated_snapshot(service, api):
    """确认后要能直接看到 pending_shots 减少，不用再拉一次 /result。"""
    analysis_id = _seed_result(service)
    status, body, _ = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                               {"confirmed_shot_ids": ["shot_001"]})
    assert status == 200
    assert body["confirmation"]["confirmed_shot_ids"] == ["shot_001"]
    assert body["analysis"]["analysis_id"] == analysis_id
    assert body["analysis"]["summary_brief"]["pending_shots"] == 1



# ---------------------------------------------------------------------------
# 分批确认与部分采用（评审 01M6FEF1WH1F / 01M6FDH4HRMS 的回归）
# ---------------------------------------------------------------------------
def test_pending_only_filters_out_confirmed_shots(service, api):
    """确认过的镜头不该再出现在「只看待确认」里。

    `needs_confirmation` 是分析器盖的章，用户确认之后不会消失，已确认的镜头单独记在
    `confirmed_shot_ids` 里。只看前者的话，全部确认完之后「只看待确认」里还是满屏，
    用户会以为确认没生效。
    """
    analysis_id = _seed_result(service)
    confirmed = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                         {"confirmed_shot_ids": ["shot_001"]})
    assert confirmed[0] == 200, confirmed[1]

    status, body, _ = api.get("/api/v1/analyses/%s/shots?pending_only=1" % analysis_id)
    assert status == 200
    shot_ids = [shot["shot_id"] for shot in body["shots"]]
    assert "shot_001" not in shot_ids, "已确认的镜头还在待确认列表里"
    assert "shot_002" in shot_ids, "没确认的镜头不能被一起过滤掉"


def test_partial_confirm_merges_without_losing_earlier_shots(service, api):
    """分批确认必须按 shot_id 合并。

    前端是"勾一镜存一次、存完清空选择"，整条覆盖会让先确认的镜头反复回滚：
    确认第 2 镜把第 1 镜冲掉，采用计划又整条锁死，用户永远走不完。
    """
    analysis_id = _seed_result(service)
    first = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                     {"confirmed_shot_ids": ["shot_001"]})
    assert first[0] == 200, first[1]
    second = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                      {"confirmed_shot_ids": ["shot_002"]})
    assert second[0] == 200, second[1]
    record = second[1]["confirmation"]
    assert record["confirmed_shot_ids"] == ["shot_001", "shot_002"]
    assert len(record["adopted_shots"]) == 2      # 两条都要有区间，否则采用计划缺镜
    assert second[1]["analysis"]["summary_brief"]["pending_shots"] == 0


def test_revoke_removes_only_named_shots(service, api):
    """光靠并集没法撤回：撤第 2 镜不能连带撤掉第 1 镜。"""
    analysis_id = _seed_result(service)
    api.post("/api/v1/analyses/%s/confirm" % analysis_id,
             {"confirmed_shot_ids": ["shot_001", "shot_002"]})
    status, body, _ = api.post("/api/v1/analyses/%s/confirm" % analysis_id,
                               {"revoke_shot_ids": ["shot_002"]})
    assert status == 200, body
    assert body["confirmation"]["confirmed_shot_ids"] == ["shot_001"]
    assert body["analysis"]["summary_brief"]["pending_shots"] == 1


def test_adopt_plan_blocks_partial_confirmation(service, api):
    """部分确认 → 整条不放行，shot_mapping 必须是空数组。

    只带半条片子进渲染，用户会以为整条都核对过了，出片后才发现没确认的镜头是瞎猜的。
    """
    analysis_id = _seed_result(service)
    api.post("/api/v1/analyses/%s/confirm" % analysis_id,
             {"confirmed_shot_ids": ["shot_001"]})
    status, body, _ = api.get("/api/v1/analyses/%s/adopt-plan" % analysis_id)
    assert status == 200, body
    assert body["ready"] is False
    assert body["shot_mapping"] == []
    assert body["ready_count"] == 1               # 已就绪镜数仍要能显示给用户
    assert any(b["reason"] == "unconfirmed" for b in body["blocked"])


def test_adopt_plan_ready_only_when_every_shot_confirmed(service, api):
    """全部确认 → 放行，且源素材一律留空（那是用户的选择，不是我们的推测）。"""
    analysis_id = _seed_result(service)
    api.post("/api/v1/analyses/%s/confirm" % analysis_id,
             {"confirmed_shot_ids": ["shot_001", "shot_002"]})
    status, body, _ = api.get("/api/v1/analyses/%s/adopt-plan" % analysis_id)
    assert status == 200, body
    assert body["ready"] is True
    assert body["blocked"] == []
    assert len(body["shot_mapping"]) == 2
    assert all(item["source_asset_id"] == "" for item in body["shot_mapping"])


# ---------------------------------------------------------------------------
# 能力探测与临时目录（评审 01M6FEF1X93Y / 01M6FEF1WXW2 的回归）
# ---------------------------------------------------------------------------
def test_missing_required_modules_make_capability_unavailable(monkeypatch, tmp_path):
    """缺 numpy/cv2 时 available 必须是 false。

    前端门禁是 `available && ffmpeg_write_ok !== false`。设成 true 会让"深度拆解"
    按钮可点，用户点下去必然失败，而真正原因（缺依赖）只躺在 reason 里没人看。
    """
    class _Proc:
        def __init__(self, payload):
            self.stdout = payload.encode("utf-8")

    monkeypatch.setattr(runner, "python_version", lambda _py: (3, 12))
    monkeypatch.setattr(runner, "find_tools",
                        lambda: ("C:/ffmpeg.exe", "C:/ffprobe.exe"))
    monkeypatch.setattr(runner.subprocess, "run",
                        lambda *a, **k: _Proc('{"missing": ["numpy", "cv2"]}'))
    config = runner.RunnerConfig(python="python", source_root=tmp_path / "src",
                                 ffmpeg_bin="C:/ffmpeg.exe", ffmpeg_write_ok=True)
    report = runner.probe_environment(config)
    assert report["available"] is False
    assert report["ready"] is False
    assert "numpy" in report["reason"]
    assert {"numpy", "cv2"} <= set(report["missing_modules"])


def test_failed_run_removes_its_temp_directory(tmp_path, monkeypatch):
    """失败/取消路径必须自己收拾临时目录。

    `AnalysisService` 只有在 run() 正常返回时才能拿到 work_dir；抛异常时它手上是
    None，清理空转，于是每次失败都在 %TEMP% 留几十 MB 抽帧和切片。
    """
    import sys

    video = tmp_path / "ref.mp4"
    video.write_bytes(b"\x00" * 16)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(runner, "_ascii_dir", lambda _base=None: work)
    config = runner.RunnerConfig(python=sys.executable,
                                 source_root=tmp_path / "src", timeout=10.0)
    with pytest.raises(runner.RunnerError):
        runner.run(config, str(video), runner.AnalysisMode(),
                   work_base=str(tmp_path))
    assert not work.exists(), "失败后临时目录必须被清理"


def test_analyzer_start_failure_removes_work_directory(tmp_path, monkeypatch):
    video = tmp_path / "ref.mp4"
    video.write_bytes(b"fixture")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(runner, "_ascii_dir", lambda _base=None: work)
    def fail_start(*args, **kwargs):
        raise PermissionError("process blocked")
    monkeypatch.setattr(runner.subprocess, "Popen", fail_start)
    with pytest.raises(runner.RunnerError) as error:
        runner.run(runner.RunnerConfig("python", tmp_path), str(video), runner.AnalysisMode())
    assert error.value.code == "E_ANALYZER_START_FAILED"
    assert not work.exists()


# ---------------------------------------------------------------------------
# 真实分析器（没有配置就跳过；绝不假装通过）
# ---------------------------------------------------------------------------
def test_download_attempt_is_not_reported_as_completed(tmp_path, monkeypatch):
    import sys
    import json
    script = tmp_path / "fake_analyzer.py"
    model = tmp_path / "models" / runner.FACE_MODEL_NAME
    script.write_text(
        "from pathlib import Path\nimport json\n"
        + f"print('INFO downloading face model {runner.FACE_MODEL_NAME} -> {model.as_posix()}', flush=True)\n"
        + "print('WARNING no face detector available: measurement skipped', flush=True)\n"
        + "print('WARNING OCR disabled: missing optional dependency', flush=True)\n"
        + "Path('out/breakdown.json').write_text(json.dumps({'shots': []}))\n", encoding="utf-8")
    monkeypatch.setattr(runner, "build_argv", lambda *args: [sys.executable, str(script)])
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fixture")
    config = runner.RunnerConfig(sys.executable, tmp_path)
    first = runner.run(config, str(video), runner.AnalysisMode(), timeout=5)
    try:
        assert first.downloads == []
        assert first.failed_downloads == [runner.FACE_MODEL_NAME]
        assert first.unavailable_components == ["FACE_MODEL_UNAVAILABLE", "OCR_UNAVAILABLE"]
    finally:
        runner.cleanup(first.work_dir)
    model.parent.mkdir()
    model.write_bytes(b"partial")
    partial = runner.run(config, str(video), runner.AnalysisMode(), timeout=5)
    try:
        assert partial.downloads == []
        assert partial.failed_downloads == [runner.FACE_MODEL_NAME]
    finally:
        runner.cleanup(partial.work_dir)
    model.write_bytes(b"0" * runner.FACE_MODEL_BYTES)
    second = runner.run(config, str(video), runner.AnalysisMode(), timeout=5)
    try:
        assert second.downloads == [runner.FACE_MODEL_NAME]
        assert second.failed_downloads == []
    finally:
        runner.cleanup(second.work_dir)


@pytest.mark.skipif(not os.environ.get("JIURI_REA_VIDEO_ROOT"),
                    reason="未配置 JIURI_REA_VIDEO_ROOT：跳过真实分析器集成用例")
def test_real_analyzer_end_to_end(service, api, media):
    """真跑一遍上游：导入 → 分析 → 标准结果 → 确认 → 采用计划。"""
    body = api.import_assets([str(media["ref"])])
    asset_id = body["assets"][0]["asset_id"]
    status, created, _ = api.post("/api/v1/analyses",
                                  {"reference_asset_id": asset_id,
                                   "mode": {"vlm": False, "ocr": False, "stems": False},
                                   "client_request_id": "pytest-real-1"})
    assert status == 200, created
    analysis_id = created["analysis"]["analysis_id"]

    deadline = 600
    import time
    started = time.time()
    final = None
    while time.time() - started < deadline:
        status, snap, _ = api.get("/api/v1/analyses/" + analysis_id)
        if snap["analysis"]["state"] in ("succeeded", "partial", "failed", "cancelled"):
            final = snap["analysis"]
            break
        time.sleep(1.0)
    assert final is not None, "分析在 %ss 内未结束" % deadline
    assert final["state"] in ("succeeded", "partial"), final.get("error")
    status, result, _ = api.get("/api/v1/analyses/%s/result" % analysis_id)
    assert status == 200, result
    assert len(result["shots"]) >= 1
    assert all(shot["end"] > shot["start"] for shot in result["shots"])
