# -*- coding: utf-8 -*-
"""批量混剪：素材 → 分镜计划 → 逐段标准化 → 拼接 → 校验 → 出片。

「黄金三秒」的真实语义（写清楚，不玩概念）：
    第 1 段强制不超过 3 秒，并叠加 1.00→1.05 的缓推微变焦 + 0.3 秒音频淡入。
    关闭时不做任何特殊处理。它不承诺平台判定结果，只承诺成片前 3 秒的画面动作。
「微变焦防重」同理：全片每段都叠加缓推，肉眼可见但不夸张，不承诺过审。
"""
from __future__ import annotations

from contextlib import ExitStack
import math
import time
from pathlib import Path

from .. import errors
from ..engine.ffmpeg import EngineError
from ..media_fingerprint import verified_source_bindings
from ..partial_mix import verify_resume_outputs
from .base import (Ctx, concat_segments, publish, render_segment, safe_stem,
                   seeded_shuffle, unique_output)

GOLDEN_SECONDS = 3.0
GOLDEN_FADE = 0.3
SHUFFLE_SHOT_SECONDS = 4.0


def build_plan(assets: list[dict], options: dict, seed: str,
               max_segments: int = 200, variant: int = 0,
               base_seed: str = "") -> list[dict]:
    """按目标时长铺镜头。素材不够长就顺延下一段，素材用尽就循环复用（换起始点）。"""
    target = float(options.get("target_duration_seconds") or 30.0)
    fps = max(1, int(options.get("fps") or 30))
    target_frames = max(1, int(round(target * fps)))
    min_shot_frames = max(1, int(math.ceil(0.2 * fps - 1e-9)))
    order = [
        asset for asset in assets
        if int(float(asset.get("duration") or 0) * fps + 1e-9) >= min_shot_frames
    ]
    if options.get("shuffle_shots"):
        order = seeded_shuffle(order, base_seed or seed)
    if not order:
        if assets:
            raise EngineError(errors.E_ENGINE, "分镜计划为空：素材时长均不足")
        raise EngineError(errors.E_VALIDATION, "没有可用素材")
    # 一个镜头至少覆盖 0.2 秒且对齐输出帧；仅保留本条成片可容纳的素材数。
    max_shots = min(max_segments, target_frames // min_shot_frames)
    if max_shots < 1:
        raise EngineError(errors.E_VALIDATION, "目标时长不足以容纳最短镜头")
    order = order[:max_shots]
    max_shot_frames = max(int(float(asset.get("duration") or 0) * fps + 1e-9)
                          for asset in order)
    if options.get("shuffle_shots"):
        max_shot_frames = min(max_shot_frames, int(SHUFFLE_SHOT_SECONDS * fps))
    golden = bool(options.get("golden_three_seconds"))
    micro = bool(options.get("micro_zoom"))
    first_shot_limit = min(max_shot_frames, int(GOLDEN_SECONDS * fps)) if golden else max_shot_frames
    shots_for_duration = 1 + math.ceil(max(0, target_frames - first_shot_limit) /
                                        max(1, max_shot_frames)) if golden else math.ceil(
                                            target_frames / max(1, max_shot_frames))
    shot_count = max(len(order), shots_for_duration)
    if shot_count > max_shots:
        raise EngineError(
            errors.E_VALIDATION,
            "当前素材数量或镜头上限无法达到目标时长",
            "目标 %.2f 秒，最短镜头 %.2f 秒，镜头上限 %d"
            % (target, min_shot_frames / fps, max_shots),
        )

    plan: list[dict] = []
    remaining_frames = target_frames
    rounds = 0
    for shot_index in range(shot_count):
        slots_left = shot_count - shot_index
        want_frames = (remaining_frames + slots_left - 1) // slots_left
        if options.get("shuffle_shots"):
            # 保留乱序镜头长度上限，同时让每段落在输出帧边界。
            want_frames = min(want_frames, int(SHUFFLE_SHOT_SECONDS * fps))
        if shot_index == 0 and golden:
            want_frames = min(want_frames, int(GOLDEN_SECONDS * fps))
        # 保持确定性轮换；若当前素材无法承载该镜头，则沿池顺序取下一条可用素材。
        start_index = shot_index % len(order)
        candidate_indices = [(start_index + offset) % len(order) for offset in range(len(order))]
        asset_index = next((index for index in candidate_indices
                            if int(float(order[index].get("duration") or 0) * fps + 1e-9)
                            >= want_frames), None)
        if asset_index is None:
            raise EngineError(errors.E_VALIDATION, "当前素材时长无法达到目标镜头长度")
        asset = order[asset_index]
        duration_frames = int(float(asset.get("duration") or 0) * fps + 1e-9)
        rounds = shot_index // len(order)
        # 循环复用时换起始点，避免同一条素材出两次一模一样的画面
        offset_frames = 0
        if rounds > 0:
            span_frames = max(0, duration_frames - want_frames)
            offset_frames = ((rounds * max(1, int(round(0.37 * fps))))
                             % (span_frames + 1)) if span_frames else 0
        offset = offset_frames / fps
        want = want_frames / fps
        plan.append({
            "asset_id": asset["asset_id"],
            "start": round(offset, 6),
            "duration": round(want, 6),
            "zoom": bool(micro or (golden and len(plan) == 0)),
            "fade_in": GOLDEN_FADE if (golden and len(plan) == 0) else 0.0,
        })
        remaining_frames -= want_frames
    if not plan:
        raise EngineError(errors.E_ENGINE, "分镜计划为空：素材时长均不足")
    if remaining_frames > 0:
        raise EngineError(
            errors.E_VALIDATION,
            "当前素材数量或镜头上限无法达到目标时长",
            "目标 %.2f 秒，计划 %.2f 秒，尚缺 %.2f 秒；请增加素材或降低目标时长"
            % (target, target_frames / fps - remaining_frames / fps, remaining_frames / fps),
        )
    if options.get("shuffle_shots"):
        plan = _reorder_shots(plan, base_seed or seed, variant, keep_first=golden)
    return plan


def _reorder_shots(plan: list[dict], seed: str, variant: int, keep_first: bool) -> list[dict]:
    """乱序只打乱「素材顺序」不够：只有一条素材时每条成片切点、顺序完全一样（10/30 验收：
    两条成片字节相同）。镜头顺序 = 同一任务内固定的打乱 + 按成片序号轮转，
    所以只要可换位的镜头数 ≥ 成片数，各条成片的镜头顺序一定不同。
    黄金三秒的首镜（带淡入/变焦）保留在开头。"""
    head = plan[:1] if keep_first else []
    tail = seeded_shuffle(plan[len(head):], seed + ":shots")
    if len(tail) > 1 and variant:
        k = variant % len(tail)
        tail = tail[k:] + tail[:k]
    return head + tail


def preview_plan(plan: list[dict], seconds: float) -> list[dict]:
    selected = []
    remaining = seconds
    for shot in plan:
        if remaining <= 0:
            break
        duration = min(float(shot["duration"]), remaining)
        selected.append({**shot, "duration": duration,
                         "zoom_duration": float(shot["duration"])})
        remaining = round(remaining - duration, 6)
    return selected


def mapped_plan(ctx: Ctx, request: dict, variant: int) -> list[dict]:
    from .replicate import prepare

    plan, _ = prepare(ctx, request)
    golden = bool(request["options"].get("golden_three_seconds"))
    micro = bool(request["options"].get("micro_zoom"))
    if golden and plan[0]["duration"] > GOLDEN_SECONDS:
        first = plan[0]
        plan[:1] = [{**first, "duration": GOLDEN_SECONDS},
                    {**first, "start": first["start"] + GOLDEN_SECONDS,
                     "duration": round(first["duration"] - GOLDEN_SECONDS, 3)}]
    if request["options"].get("shuffle_shots") and variant:
        head = plan[:1] if golden else []
        tail = plan[len(head):]
        if len(tail) > 1:
            offset = variant % len(tail)
            plan = head + tail[offset:] + tail[:offset]
    for index, shot in enumerate(plan):
        shot["zoom"] = bool(micro or (golden and index == 0))
        shot["fade_in"] = GOLDEN_FADE if golden and index == 0 else 0.0
    return plan


def render_plan(ctx: Ctx, plan: list[dict], options: dict, work: Path,
                out_path: Path, on_progress=None, label: str = "") -> dict:
    """执行分镜计划：逐段渲染 → 拼接 → 校验。返回统计信息。

    on_progress(fraction, message)：fraction 是本次输出内部的 0~1 进度，
    由调用方映射成整体百分比——引擎不猜全局权重。
    """
    width = int(options["width"])
    height = int(options["height"])
    fps = int(options["fps"])
    total = len(plan)
    segments: list[Path] = []
    for k, shot in enumerate(plan):
        ctx.check_cancel()
        asset = ctx.assets.require(shot["asset_id"])
        seg = work / f"seg_{k:03d}.mp4"
        note = f"{label}片段 {k + 1}/{total}: {asset['name']} [{shot['start']:.2f}s +{shot['duration']:.2f}s]"
        ctx.log(note)
        if on_progress:
            on_progress(k / max(1, total), f"{label}正在渲染第 {k + 1}/{total} 个片段：{asset['name']}")

        # ffmpeg 每个 tick 都回调一次，原样转发会刷出几百条同文事件（前端只能事后合并）。
        # 源头节流：整体进度涨够 2% 或距上次超过 0.5s 才发；百分比由 fraction 带，文案保持不变。
        last_sent = {"frac": -1.0, "at": 0.0}

        def seg_progress(frac: float, k: int = k, last_sent: dict = last_sent) -> None:
            if not on_progress:
                return
            overall = (k + frac) / max(1, total)
            now = time.monotonic()
            if overall - last_sent["frac"] < 0.02 and now - last_sent["at"] < 0.5:
                return
            last_sent.update(frac=overall, at=now)
            on_progress(overall, f"{label}渲染中（第 {k + 1}/{total} 段）")

        render_segment(ctx, Path(asset["path"]), seg, shot["start"], shot["duration"],
                       width, height, fps, bool(asset.get("has_audio")),
                       zoom=bool(shot.get("zoom")), fade_in=float(shot.get("fade_in") or 0.0),
                       on_progress=seg_progress, zoom_duration=shot.get("zoom_duration"))
        segments.append(seg)

    if on_progress:
        on_progress(1.0, f"{label}正在拼接 {total} 个片段")
    concat_segments(ctx, segments, out_path, on_progress=None)
    info = ctx.runner.verify_video(out_path, min_duration=0.2)
    return {
        "duration": round(info.duration, 3),
        "width": info.width,
        "height": info.height,
        "fps": round(info.fps, 3),
        "segments": total,
        "size_bytes": info.size_bytes,
    }


def run_mix(ctx: Ctx, request: dict) -> dict:
    with ExitStack() as resume_stack:
        return _run_mix(ctx, request, resume_stack)


def _run_mix(ctx: Ctx, request: dict, resume_stack: ExitStack) -> dict:
    options = request["options"]
    asset_ids = request["inputs"]["asset_ids"]
    assets = [ctx.assets.require(a) for a in asset_ids]
    count = int(options["output_count"])
    out_dir = Path(request["output_dir"])
    work = ctx.work_dir / ctx.task_id
    resume = request.get('mix_resume')
    if resume:
        from ..partial_mix import verified_resume_sources, verify_resume_outputs
        verify_resume_outputs(ctx, resume)
        resume_stack.enter_context(verified_resume_sources(resume))
    outputs: list[dict] = [dict(item['output']) for item in resume['completed_outputs']] if resume else []
    plan_snapshot: list[dict] = [dict(item['plan_snapshot']) for item in resume['completed_outputs']] if resume else []
    total_shots = sum(len(item.get('plan') or []) for item in outputs)
    target = float(options["target_duration_seconds"])
    duration_tolerance = 0.5
    task_seed = str(request.get("seed") or ctx.task_id)
    remaining_indices = set(resume['remaining_output_indices']) if resume else set(range(count))
    for i in range(count):
        if i not in remaining_indices:
            continue
        base = i * 100.0 / count
        span = 100.0 / count
        output_seed = f"{task_seed}:{i}"
        planning_options = dict(options)
        preview = request.get("mix_preview")
        if preview:
            planning_options["target_duration_seconds"] = preview["plan_duration_seconds"]
        if request["inputs"].get("shot_mapping"):
            plan = mapped_plan(ctx, request, i)
        else:
            plan = build_plan(assets, planning_options, seed=output_seed,
                              variant=i, base_seed=task_seed)
        if preview:
            plan = preview_plan(plan, target)
        planned_duration = sum(float(shot["duration"]) for shot in plan)
        if abs(planned_duration - target) > duration_tolerance:
            raise EngineError(
                errors.E_VALIDATION,
                "镜头计划时长与目标时长不一致",
                "目标 %.2f 秒，计划 %.2f 秒，允许偏差 %.2f 秒"
                % (target, planned_duration, duration_tolerance),
            )
        plan_snapshot.append({
            "output_index": i,
            "seed": output_seed,
            "shots": [dict(shot) for shot in plan],
            "planned_duration": round(planned_duration, 3),
        })
        total_shots += len(plan)
        ctx.emit("preparing", base + span * 0.04,
                 f"第 {i + 1}/{count} 个视频：已生成 {len(plan)} 个镜头")
        tmp = work / f"out_{i:02d}" / "final.mp4"
        stats = render_plan(
            ctx, plan, options, work / f"out_{i:02d}", tmp,
            on_progress=lambda f, msg="", base=base, span=span: ctx.emit(
                "rendering", base + span * (0.06 + 0.88 * f), msg or "渲染中"),
            label=f"第 {i + 1}/{count} 个视频：")
        if abs(float(stats["duration"]) - target) > duration_tolerance:
            raise EngineError(
                errors.E_OUTPUT_INVALID,
                "成片实际时长未达到目标",
                "目标 %.2f 秒，实际 %.2f 秒，允许偏差 %.2f 秒"
                % (target, float(stats["duration"]), duration_tolerance),
            )
        ctx.emit("verifying", base + span * 0.97, "校验输出文件")
        dst = unique_output(out_dir, "九日AI剪辑_混剪", i + 1)
        try:
            publish(tmp, dst)
            ctx.runner.verify_video(dst, min_duration=0.2)
        except Exception:
            dst.unlink(missing_ok=True)
            raise
        outputs.append({
            "output_index": i,
            "path": str(dst),
            "name": dst.name,
            "duration": stats["duration"],
            "width": stats["width"],
            "height": stats["height"],
            "fps": stats["fps"],
            "size_bytes": dst.stat().st_size,
            "segments": stats["segments"],
            "seed": output_seed,
            "plan": plan,
        })
        ctx.log(f"第 {i + 1}/{count} 个视频生成成功: {dst}")
        partial_result = {
            "output_files": [item["path"] for item in outputs],
            "outputs": list(outputs),
            "partial": len(outputs) < count,
            "plan_snapshot": list(plan_snapshot),
            "seed": task_seed,
            "summary": {
                "outputs": len(outputs),
                "requested_outputs": count,
                "segments": total_shots,
                "width": int(options["width"]),
                "height": int(options["height"]),
                "fps": int(options["fps"]),
                "target_duration_seconds": target,
                "golden_three_seconds": bool(options["golden_three_seconds"]),
                "shuffle_shots": bool(options["shuffle_shots"]),
                "micro_zoom": bool(options["micro_zoom"]),
                "seed": task_seed,
            },
        }
        if ctx.report_result:
            ctx.report_result(partial_result)
        if resume:
            resume_stack.close()
            verify_resume_outputs(ctx, resume)
            resume_stack.enter_context(verified_resume_sources(resume))

    return {
        "output_files": [item["path"] for item in sorted(outputs, key=lambda item: item['output_index'])],
        "outputs": sorted(outputs, key=lambda item: item['output_index']),
        "plan_snapshot": sorted(plan_snapshot, key=lambda item: item['output_index']),
        "summary": {
            "outputs": len(outputs),
            "segments": total_shots,
            "width": int(options["width"]),
            "height": int(options["height"]),
            "fps": int(options["fps"]),
            "target_duration_seconds": options["target_duration_seconds"],
            "golden_three_seconds": bool(options["golden_three_seconds"]),
            "shuffle_shots": bool(options["shuffle_shots"]),
            "micro_zoom": bool(options["micro_zoom"]),
        },
    }
