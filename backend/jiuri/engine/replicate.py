# -*- coding: utf-8 -*-
"""逐镜复刻：参考视频 + 分镜映射 → 逐镜截取 → 拼接 → 校验 → 出片。

诚实边界：本版做「按映射精确截取与还原节奏」，不做自动镜头理解/自动匹配素材。
参考视频用于校验时间轴与给出镜序；未提供参考时按映射自身的镜序执行。
"""
from __future__ import annotations

from pathlib import Path
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from dataclasses import replace
import os

from .. import errors
from ..engine.ffmpeg import EngineError
from .base import Ctx, publish, unique_output
from .mix import render_plan

TOLERANCE = 0.08


class _SentenceAssets:
    def __init__(self, assets):
        self.assets = assets

    def require(self, asset_id):
        if asset_id not in self.assets:
            raise EngineError(errors.E_VALIDATION, '镜头使用了未冻结的选句素材')
        return deepcopy(self.assets[asset_id])


@contextmanager
def _sentence_guard(ctx, sources, protected_outputs=None):
    from ..media_fingerprint import verified_source_bindings, MediaFingerprintError
    groups = {}
    try:
        for asset_id, binding in sources.items():
            ctx.check_cancel()
            asset = ctx.assets.require(asset_id)
            source = str(Path(asset['path']).absolute())
            group = groups.setdefault(source, {})
            group[asset_id] = binding
        for index, binding in (protected_outputs or {}).items():
            source = binding['media']['path']
            groups.setdefault(source, {})['parent-output-' + index] = binding
    except OSError as exc:
        raise EngineError('E_SENTENCE_SOURCE_CHANGED', '选句来源已不可用，请重新核对句段', type(exc).__name__) from exc
    try:
        with ExitStack() as evidence:
            for source, bindings in groups.items():
                evidence.enter_context(verified_source_bindings(source, bindings))
            yield
    except MediaFingerprintError as exc:
        raise EngineError('E_SENTENCE_SOURCE_CHANGED', '选句来源已变化或不可用，请重新核对句段',
                          getattr(exc, 'code', type(exc).__name__)) from exc


def prepare(ctx: Ctx, request: dict) -> tuple[list[dict], dict | None]:
    shots = sorted(request["inputs"]["shot_mapping"],
                   key=lambda s: (s["reference_start_seconds"], s["shot_id"]))
    ref = None
    ref_id = request["inputs"].get("reference_asset_id")
    if ref_id:
        ref = ctx.assets.require(ref_id)
        if ref["duration"] + TOLERANCE < max(s["reference_end_seconds"] for s in shots):
            ctx.log(f"[复刻] 参考视频时长 {ref['duration']:.2f}s 短于映射末端 "
                    f"{max(s['reference_end_seconds'] for s in shots):.2f}s，按映射继续执行")
    plan: list[dict] = []
    for shot in shots:
        asset = ctx.assets.require(shot["source_asset_id"])
        start = float(shot["source_start_seconds"])
        end = float(shot["source_end_seconds"])
        dur = end - start
        if dur <= 0.05:
            raise EngineError(errors.E_VALIDATION, f"分镜 {shot['shot_id']} 时长无效")
        if start >= asset["duration"] - 0.05:
            raise EngineError(errors.E_VALIDATION,
                              f"分镜 {shot['shot_id']} 的源起点超出素材时长",
                              f"start={start:.2f} duration={asset['duration']:.2f}")
        if end > asset["duration"] + TOLERANCE:
            ctx.log(f"[复刻] 分镜 {shot['shot_id']} 源区间末端 {end:.2f}s 超出素材 "
                    f"{asset['duration']:.2f}s，已截断")
            end = asset["duration"]
            dur = end - start
        plan.append({
            "shot_id": shot["shot_id"],
            "asset_id": shot["source_asset_id"],
            "start": round(start, 3),
            "duration": round(dur, 3),
            "zoom": False,
            "fade_in": 0.0,
            "reference_start_seconds": shot["reference_start_seconds"],
            "reference_end_seconds": shot["reference_end_seconds"],
        })
    if not plan:
        raise EngineError(errors.E_VALIDATION, "分镜映射为空")
    return plan, ref


def run_replicate(ctx: Ctx, request: dict) -> dict:
    sentence_sources = None
    if 'sentence_sources' in request:
        from ..validation import normalize_request
        request = normalize_request(deepcopy(request))
        sentence_sources = request['sentence_sources']['sources']
        frozen_assets = {asset_id: deepcopy(ctx.assets.require(asset_id)) for asset_id in sentence_sources}
        ctx = replace(ctx, assets=_SentenceAssets(frozen_assets))
        with _sentence_guard(ctx, sentence_sources, request.get('protected_outputs')):
            pass
        for shot in request['inputs']['shot_mapping']:
            if shot['source_end_seconds'] > frozen_assets[shot['source_asset_id']]['duration']:
                raise EngineError(errors.E_VALIDATION, '选句区间超出冻结素材时长，请重新核对')
    options = request["options"]
    plan, ref = prepare(ctx, request)
    operation_label = '逐镜复刻' if ref else '逐镜剪辑'
    out_dir = Path(request["output_dir"])
    work = ctx.work_dir / ctx.task_id
    ctx.emit("preparing", 2.0, f"已解析 {len(plan)} 个分镜"
                               + (f"，参考视频：{ref['name']}" if ref else "，未提供参考视频"))
    tmp = work / "out_00" / "final.mp4"
    stats = render_plan(
        ctx, plan, options, work / "out_00", tmp,
        on_progress=lambda f, msg="": ctx.emit("rendering", 4.0 + 90.0 * f, msg or operation_label + '渲染中'),
        label=operation_label + '：')
    ctx.emit("verifying", 96.0, "校验输出文件")
    dst = unique_output(out_dir, '九日AI剪辑_' + ('复刻' if ref else '剪辑'), 1)
    if sentence_sources is not None:
        ctx.check_cancel()
        if any(dst.resolve() == Path(asset['path']).resolve() for asset in frozen_assets.values()):
            raise EngineError(errors.E_OUTPUT_INVALID, '选句输出不能覆盖源素材')
        if any(dst.resolve() == Path(binding['media']['path']).resolve()
               for binding in request.get('protected_outputs', {}).values()):
            raise EngineError(errors.E_OUTPUT_INVALID, '派生输出不能覆盖父批次产物')
        dst.parent.mkdir(parents=True, exist_ok=True)
        staged = tmp.stat()
        with dst.open('xb') as reservation:
            reserved = os.fstat(reservation.fileno())
        owned = {(reserved.st_dev, reserved.st_ino), (staged.st_dev, staged.st_ino)}
        try:
            with _sentence_guard(ctx, sentence_sources, request.get('protected_outputs')):
                current = dst.lstat()
                if dst.is_symlink() or (current.st_dev, current.st_ino) != (reserved.st_dev, reserved.st_ino):
                    raise EngineError(errors.E_OUTPUT_INVALID, '选句发布目标已变化')
                publish(tmp, dst)
                ctx.runner.verify_video(dst, min_duration=0.2)
                ctx.check_cancel()
        except BaseException:
            try:
                current = dst.lstat()
                if not dst.is_symlink() and (current.st_dev, current.st_ino) in owned:
                    dst.unlink()
            except FileNotFoundError:
                pass
            raise
    else:
        publish(tmp, dst)
        ctx.runner.verify_video(dst, min_duration=0.2)
    ctx.log(f"{operation_label}生成成功: {dst}")
    return {
        "output_files": [str(dst)],
        "outputs": [{
            "path": str(dst), "name": dst.name, "duration": stats["duration"],
            "width": stats["width"], "height": stats["height"], "fps": stats["fps"],
            "size_bytes": dst.stat().st_size, "segments": stats["segments"],
        }],
        "summary": {
            "shots": len(plan),
            "reference_asset_id": request["inputs"].get("reference_asset_id"),
            "reference_duration": round(ref["duration"], 3) if ref else None,
            "width": int(options["width"]),
            "height": int(options["height"]),
            "fps": int(options["fps"]),
            "mapping": [{k: s[k] for k in ("shot_id", "reference_start_seconds",
                                          "reference_end_seconds", "asset_id",
                                          "start", "duration")} for s in plan],
        },
    }
