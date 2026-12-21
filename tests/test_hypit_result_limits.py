# -*- coding: utf-8 -*-
"""Result 复验上限：视频产物必须按视频口径，否则成功的成片会被判超限。

默认上限（16 MiB / 文件）是给文本、图片产物定的；原生出片默认 1080p、最长 120 秒，
一条这样的 mp4 轻松超过它。用默认上限复验，门禁会把**已经渲染成功**的片子判成
「证据不完整」，编排口只能轮询到超时，用户拿不到成品。

判据必须认模板真实声明的目标名 `final.video`：那是逻辑目标名、不是扩展名，只认
`.mp4` 的话正式出片一次都命不中。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SRC = ROOT / "legacy" / "app" / "src"


def _load(name: str):
    """按文件路径加载原引擎模块（不把整个 legacy/app/src 永久塞进 sys.path）。"""
    if name in sys.modules:
        return sys.modules[name]
    sys.path.insert(0, str(LEGACY_SRC))
    try:
        spec = importlib.util.spec_from_file_location(name, LEGACY_SRC / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        assert spec.loader is not None
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(LEGACY_SRC))
    return module


lr = _load("bch_hypit_local_result")


def test_shipped_template_target_gets_video_limits():
    """三套随包模板都声明 <target output="final.video"/>，这个必须命中。"""
    assert lr.DEFAULT_LIMITS.max_output_bytes == 16_777_216
    assert lr.VIDEO_LIMITS.max_output_bytes > lr.DEFAULT_LIMITS.max_output_bytes
    assert lr.limits_for_outputs(["final.video"]) is lr.VIDEO_LIMITS
    assert lr.limits_for_outputs(["final.mp4"]) is lr.VIDEO_LIMITS
    assert lr.limits_for_outputs(["FINAL.MP4"]) is lr.VIDEO_LIMITS, "扩展名大小写不该影响判断"
    assert lr.limits_for_outputs(["clip.mov", "poster.png"]) is lr.VIDEO_LIMITS


def test_non_video_outputs_keep_strict_limits():
    """别把文本/图片产物的校验一起放松：那层的 16 MiB 是有意义的。"""
    for name in ("final.value", "main.svml", "poster.png", "result.json"):
        assert lr.limits_for_outputs([name]) is lr.DEFAULT_LIMITS
    assert lr.limits_for_outputs([]) is lr.DEFAULT_LIMITS
    assert lr.limits_for_outputs(None) is lr.DEFAULT_LIMITS


def test_completion_evidence_limits_are_per_output_too():
    """完成证据那层要按产物类型逐项取上限，不能一律用视频上限。"""
    ops = _load("bch_hypit_operations")
    assert ops.completion_output_limit("final.video") == lr.VIDEO_LIMITS.max_output_bytes
    assert ops.completion_output_limit("poster.png") == lr.DEFAULT_LIMITS.max_output_bytes
    assert ops.completion_total_limit(["final.video"]) == lr.VIDEO_LIMITS.max_total_output_bytes
    assert ops.completion_total_limit(["poster.png"]) == lr.DEFAULT_LIMITS.max_total_output_bytes
