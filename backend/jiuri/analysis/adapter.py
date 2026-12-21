# -*- coding: utf-8 -*-
"""把上游 `breakdown.json` 翻译成 `jiuri.reference_analysis.v1`。

三条硬规则（改动前先读）：

1. **白名单提取，不做深拷贝透传。** 每个字段都是显式挑出来的。上游加字段不会自动
   出现在我们的结果里 —— 这是故意的：未定义字段流到前端，等于把上游的内部结构
   变成我们的公开契约。
2. **路径只出相对引用。** 素材绝对路径（`source.path`）、分析目录绝对路径一律不出。
   前端拿到的只是 `shots/shot_001.jpg` 这种相对于分析产物根的字符串。
3. **降级要如实说。** 没跑 VLM、没装 OCR、模型下载失败、镜头没覆盖整条片，都要写成
   `degradations` 里的一条；`state` 变成 `partial` 而不是 `succeeded`。
   "分析成功但视觉模型未启用"和"分析完整成功"是两件事，界面必须能分辨。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from . import schema

#: 证据条数上限。上游某些镜头会给十几条证据，全塞给前端只是噪音。
MAX_EVIDENCE = 8
#: 单条证据的字符上限。
MAX_EVIDENCE_CHARS = 240
#: label_probs 只保留前 N 名，其余丢弃（前端只画前几名）。
MAX_PROB_ENTRIES = 4
#: 包装层文本条目上限（字幕可能上百句）。
MAX_TEXT_CUES = 400
#: 生产单元上限。
MAX_PRODUCTION_UNITS = 120

_ABSOLUTE_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_text(value: Any, limit: int = MAX_EVIDENCE_CHARS) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _as_text_list(value: Any, limit: int = MAX_EVIDENCE) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out = [_as_text(v) for v in value if str(v or "").strip()]
    return [t for t in out if t][:limit]


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def rel_path(raw: Any) -> str:
    """上游给的相对引用 → 安全的相对引用。

    拒绝：绝对路径（盘符 / UNC / 根）、带 `..` 的逃逸、反斜杠路径分隔。
    返回空串表示"这个引用不可用"，调用方据此标降级，绝不猜一个路径出来。
    """
    text = str(raw or "").strip().replace("\\", "/")
    if not text or _ABSOLUTE_PATH_RE.match(text):
        return ""
    path = PurePosixPath(text)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        return ""
    return str(path)


def _top_probs(probs: Any) -> dict[str, float]:
    if not isinstance(probs, dict):
        return {}
    items = [(_as_text(k, 32), _as_float(v)) for k, v in probs.items()]
    items = [(k, v) for k, v in items if k and v > 0]
    items.sort(key=lambda kv: -kv[1])
    return {k: v for k, v in items[:MAX_PROB_ENTRIES]}


def file_sha256(path: Path, limit: int = 4 << 20) -> str:
    """取前若干 MB 的 sha256：够用来判断"是不是同一条视频"，不必读完整文件。"""
    try:
        h = hashlib.sha256()
        with Path(path).open("rb") as fh:
            h.update(fh.read(limit))
        return h.hexdigest()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# 降级收集
# ---------------------------------------------------------------------------
class _Degradations:
    """降级清单。同一个码只记一次（上游可能逐镜报同一条降级）。"""

    def __init__(self) -> None:
        self._codes: list[str] = []
        self._extra: dict[str, str] = {}

    def add(self, code: str, detail: str = "") -> None:
        if code not in schema.DEGRADATION_MESSAGES:
            return                      # 未登记的码不进结果，避免前端渲染空白文案
        if code not in self._codes:
            self._codes.append(code)
        if detail:
            self._extra[code] = _as_text(detail)

    def has(self, code: str) -> bool:
        return code in self._codes

    def to_list(self) -> list[dict]:
        return [{"code": c, "message": schema.DEGRADATION_MESSAGES[c],
                 "detail": self._extra.get(c, "")} for c in self._codes]


# ---------------------------------------------------------------------------
# 逐镜
# ---------------------------------------------------------------------------
def _shot_visual(rec: dict) -> dict:
    """画面维度：景别、机位、运镜、打光、调色、剪辑节奏。

    只取上游 `aspects[*]["result"]`（已经人话化的结论），不取 `measured`：
    测量值是调试用的，前端要的是"这镜怎么拍"。
    """
    aspects = _dict(rec.get("aspects"))
    out: dict[str, Any] = {}
    for key in ("framing", "camera", "lighting", "grade", "editing"):
        block = _dict(aspects.get(key))
        result = _dict(block.get("result"))
        out[key] = {_as_text(k, 32): (_as_text(v) if not isinstance(v, (int, float, bool)) else v)
                    for k, v in result.items() if v not in (None, "", [], {})}
    features = _dict(rec.get("features"))
    out["motion"] = {
        "temporal_family": _as_text(_dict(_dict(rec.get("deterministic")).get("facts")).get("temporal_family"), 32),
        "zoom_per_s": _as_float(features.get("zoom_per_s")),
        "pan_px_per_s": _as_float(features.get("pan_px_per_s")),
        "pan_dir_deg": _as_float(features.get("pan_dir_deg")),
        "rot_deg_per_s": _as_float(features.get("rot_deg_per_s")),
    }
    out["faces"] = _as_float(rec.get("faces"))
    return out


def _shot_overlay(rec: dict) -> dict:
    """叠加层：字幕、标题、花字、贴纸、画中画。

    上游把字幕/花字等放在 `layers`，把 OCR 原文放在 `text`。这里合并成一份
    "这一镜画面上有什么文字/图形"，并保留每层的文字内容（截断）。
    """
    layers = []
    for layer in _list(rec.get("layers")):
        if not isinstance(layer, dict):
            continue
        kind = _as_text(layer.get("kind"), 32)
        if not kind:
            continue
        layers.append({
            "kind": kind,
            "kind_zh": _as_text(layer.get("kind_zh") or kind, 32),
            "texts": _as_text_list(layer.get("texts"), 12),
            "bbox": [round(v, 3) for v in _list(layer.get("bbox"))[:4]
                     if isinstance(v, (int, float))],
        })
    text = _dict(rec.get("text"))
    return {
        "layers": layers,
        "kinds": sorted({layer["kind"] for layer in layers}),
        "text_coverage": _as_float(text.get("text_coverage")),
    }


def _shot_material(rec: dict) -> dict:
    """复刻需要的真实素材：整帧实拍、局部截图、产品图、Logo 等。"""
    material = _dict(rec.get("material"))
    items = []
    for item in _list(material.get("items")):
        if not isinstance(item, dict):
            continue
        items.append({
            "kind": _as_text(item.get("kind"), 32),
            "kind_zh": _as_text(item.get("kind_zh") or item.get("kind"), 32),
            "region": _as_text(item.get("region"), 32),
            "real_material": bool(item.get("real_material")),
            "description": _as_text(item.get("description"), 200),
        })
    refs = []
    for ref in _list(material.get("references")):
        if not isinstance(ref, dict):
            continue
        refs.append({"kind": _as_text(ref.get("kind"), 32),
                     "kind_zh": _as_text(ref.get("kind_zh") or ref.get("kind"), 32),
                     "description": _as_text(ref.get("description"), 200)})
    return {
        "origin": _as_text(material.get("origin"), 32),
        "origin_zh": _as_text(material.get("origin_zh"), 32),
        "has_real_material": bool(material.get("has_real_material")),
        "items": items[:20],
        "references": refs[:20],
    }


_VISUAL_PROMPT_EXAMPLES = frozenset({
    "镜头内容：主体、动作、场景、景别、运镜、光线",
    "复刻首帧的中文图像提示词（主体、构图、光线、风格，具体可执行）",
    "复刻该镜头的中文视频提示词：写清动作过程和结束状态、运镜；只写想要的内容，不写否定句",
    "same video prompt in English",
})


def _visual_text(value, limit: int) -> str:
    if not isinstance(value, str) or value.strip() in _VISUAL_PROMPT_EXAMPLES:
        return ""
    return _as_text(value, limit)


def _shot_replication(rec: dict) -> dict:
    """上游的复刻建议。**只作参考**，不作为九日的执行指令。

    规划里明确不复用上游的最终拼片与胶囊编排：这里的 executor/candidates 只是让
    人看到"上游认为这类镜头该怎么重建"，真正的出片仍走九日现有任务链。
    """
    rep = _dict(rec.get("replication"))
    capsule = _dict(rep.get("capsule"))
    prompts = {}
    for name in ("image_prompt", "video_prompt"):
        candidates = [(_dict(_dict(rec.get(source)).get("replication")).get(name), source)
                      for source in ("review", "vlm")]
        candidates.append((capsule.get("prompt" if name == "video_prompt" else name), "capsule"))
        for value, source in candidates:
            text = _visual_text(value, 4000)
            if text:
                prompts[name] = text
                if name == "video_prompt":
                    prompts["prompt_source"] = source
                break
    return {
        "executor": _as_text(rep.get("executor"), 32),
        "rule": _as_text(rep.get("rule"), 40),
        "route": _as_text_list(rep.get("route"), 8),
        "note": _as_text(rep.get("note"), 300),
        "generation_type": _as_text(capsule.get("generation_type"), 32) or None,
        "suggested_seconds": _as_float(capsule.get("duration")) or None,
        "needs_split": bool(capsule.get("needs_split")),
        **prompts,
    }


def _shot_preview(rec: dict) -> dict:
    assets = _dict(rec.get("assets"))
    return {
        "sheet": rel_path(assets.get("sheet")),
        "first": rel_path(assets.get("first_frame")),
        "last": rel_path(assets.get("last_frame")),
    }


def _confirmation_reasons(production: dict, vlm_used: bool) -> list[str]:
    """为什么这一镜要人工确认。

    判定不掺主观：只有四个客观来源 —— 置信度不够、上游自己标了不确定、
    制作方式不在枚举内、没有视觉模型看画面（纯像素统计）。
    """
    reasons: list[str] = []
    if production["confidence"] < schema.CONFIRM_CONFIDENCE_THRESHOLD:
        reasons.append("confidence_below_threshold")
    if production.get("uncertain"):
        reasons.append("upstream_uncertain")
    if production.get("disputed"):
        reasons.append("readers_disagree")
    if not schema.known_label(production["label"]):
        reasons.append("unknown_label")
    if not vlm_used:
        reasons.append("no_visual_model")
    return reasons


def _adapt_shot(rec: dict) -> dict:
    base = _dict(rec.get("base"))
    label = _as_text(base.get("label"), 32) or "unknown"
    if not schema.known_label(label):
        label = "unknown"
    production = {
        "label": label,
        "label_zh": schema.label_zh(label),
        "group": schema.production_group(label),
        "confidence": _as_float(base.get("confidence")),
        # decided_by: deterministic（只有像素统计）/ fused（与 VLM 融合）/ user（用户纠正）
        "decided_by": _as_text(base.get("decided_by"), 24) or "deterministic",
        "evidence": _as_text_list(base.get("evidence"), MAX_EVIDENCE),
        "uncertain": _as_text(base.get("uncertain")) or None,
        "disputed": _as_text(base.get("disputed")) or None,
        "label_probs": _top_probs(base.get("probs")),
    }
    evidence_source = ("review" if _dict(rec.get("review")) else
                       "vlm" if _dict(rec.get("vlm")) else "deterministic")
    visual_observed = evidence_source != "deterministic"
    reasons = _confirmation_reasons(production, visual_observed)
    index = _as_int(rec.get("index"))
    description = ""
    for source in ("review", "vlm"):
        text = _visual_text(_dict(rec.get(source)).get("description"), 1600)
        if text:
            description = text
            break
    if visual_observed and not description:
        reasons.append("visual_text_incomplete")
    return {
        "shot_id": _as_text(rec.get("id"), 40) or f"shot_{index:03d}",
        "index": index,
        "start": _as_float(rec.get("start")),
        "end": _as_float(rec.get("end")),
        "duration": _as_float(rec.get("duration")),
        "description": description,
        "visual_evidence": {"observed": visual_observed, "source": evidence_source,
                            "description_available": bool(description)},
        "transition_in": _as_text(rec.get("transition_in"), 24),
        "production": production,
        "visual": _shot_visual(rec),
        "overlay": _shot_overlay(rec),
        "material": _shot_material(rec),
        "verdict": _as_text(rec.get("verdict"), 400),
        "replication_hint": _shot_replication(rec),
        "preview": _shot_preview(rec),
        "needs_confirmation": bool(reasons),
        "confirmation_reasons": reasons,
    }


# ---------------------------------------------------------------------------
# 顶层片段
# ---------------------------------------------------------------------------
def _adapt_source(raw: dict, asset: dict) -> dict:
    """视频本身。**不输出 `path`**：前端不需要，也不该拿到真实物理路径。"""
    source = _dict(raw)
    return {
        "filename": _as_text(asset.get("name") or source.get("filename"), 260),
        "duration": _as_float(source.get("duration") or asset.get("duration")),
        "width": _as_int(source.get("width") or asset.get("width")),
        "height": _as_int(source.get("height") or asset.get("height")),
        "fps": _as_float(source.get("fps") or asset.get("fps")),
        "aspect_ratio": _as_text(source.get("aspect_ratio"), 16),
        "vcodec": _as_text(source.get("vcodec"), 32),
        "has_audio": bool(source.get("has_audio")),
        "rotation": _as_int(source.get("rotation")),
        "sha256_head": _as_text(source.get("sha256_head"), 64),
    }


def _adapt_provenance(raw: dict) -> dict:
    prov = _dict(raw)
    hints = _dict(prov.get("hints"))
    evidence = []
    for item in _list(prov.get("evidence"))[:12]:
        if isinstance(item, dict):
            evidence.append({"kind": _as_text(item.get("kind"), 40),
                             "detail": _as_text(item.get("detail"), 200),
                             "weight": _as_text(item.get("weight"), 16)})
    aigc = prov.get("aigc")
    return {
        "container": _as_text(prov.get("container"), 80),
        "encoder": _as_text(prov.get("encoder"), 120),
        "creation_time": _as_text(prov.get("creation_time"), 40),
        "aigc": ({"label": _as_text(_dict(aigc).get("label"), 8),
                  "meaning": _as_text(_dict(aigc).get("meaning"), 60),
                  "content_producer": _as_text(_dict(aigc).get("content_producer"), 80)}
                 if isinstance(aigc, dict) else None),
        "hints": {k: _as_text_list(v, 8) for k, v in hints.items() if _list(v)},
        "evidence": evidence,
    }


def _adapt_summary(raw: dict, shots: list[dict], source: dict) -> dict:
    """整片结论 + 给分镜规划用的结构摘要。

    上游 summary 已经有一份人话结论（verdict / production_mix / aspects / packaging）。
    这里保留它，另加三样九日自己算的东西：
    - `hook`：开场钩子（前 3 秒里做了什么），文案规划最需要；
    - `structure`：按制作方式和时长切出的结构段落；
    - `shot_pacing`：镜头时长分布，决定复刻节奏。
    """
    summary = _dict(raw)
    durations = [s["duration"] for s in shots if s["duration"] > 0]
    total = sum(durations) or 0.0
    hook_shots = [s for s in shots if s["start"] < 3.0]
    hook_parts = []
    for shot in hook_shots:
        hook_parts.append("第%d镜 %s（%.1fs）" % (shot["index"], shot["production"]["label_zh"],
                                                shot["duration"]))
    pacing = "匀速"
    if durations:
        shortest, longest = min(durations), max(durations)
        if longest > 0 and shortest / longest < 0.4:
            pacing = "长短镜头交替（%.1f–%.1fs）" % (shortest, longest)
        elif total and len(durations) / total > 0.8:
            pacing = "快切（平均 %.1fs/镜）" % (total / len(durations))
        else:
            pacing = "中等节奏（平均 %.1fs/镜）" % (total / len(durations))
    structure = []
    for item in _list(summary.get("production_mix"))[:6]:
        if isinstance(item, dict):
            structure.append({"label": _as_text(item.get("label"), 32),
                              "label_zh": schema.label_zh(_as_text(item.get("label"), 32)),
                              "seconds": _as_float(item.get("seconds")),
                              "ratio": _as_float(item.get("ratio"))})
    return {
        "verdict": _as_text(summary.get("verdict"), 1200),
        "shot_count": len(shots),
        "avg_shot_seconds": _as_float(summary.get("avg_shot_s") or
                                      (total / len(shots) if shots else 0.0)),
        "confidence": _as_float(summary.get("confidence")),
        "pacing": pacing,
        "hook": "；".join(hook_parts) if hook_parts else "",
        "production_mix": structure,
        "overlay_kinds": _as_text_list(summary.get("overlay_kinds"), 12),
        "transitions": {k: _as_int(v) for k, v in _dict(summary.get("transitions")).items()},
        "real_material": _dict(summary.get("real_material")),
        "aspects": _as_text_list(summary.get("aspects"), 12),
        "packaging": _as_text_list(summary.get("packaging"), 12),
        "vlm_note": _as_text(summary.get("vlm"), 600),
    }


def _adapt_audio(raw: dict, per_clip: dict) -> dict:
    audio = _dict(raw)
    voice = _dict(audio.get("voice"))
    music = _dict(audio.get("music"))
    sfx = _dict(audio.get("sfx"))
    events = []
    for ev in _list(sfx.get("events"))[:60]:
        if isinstance(ev, dict):
            events.append({"t": _as_float(ev.get("t")), "type": _as_text(ev.get("type"), 32),
                           "type_zh": _as_text(ev.get("type_zh"), 32),
                           "confidence": _as_text(ev.get("confidence"), 16)})
    return {
        "has_audio": bool(audio.get("has_audio")),
        "duration": _as_float(audio.get("duration")),
        "speech_likely": bool(audio.get("speech_likely")),
        "music_likely": bool(audio.get("music_likely")),
        "tempo_bpm": _as_float(audio.get("tempo_bpm")) or None,
        "beat_synced_edit": bool(audio.get("beat_synced_edit")),
        "voice": {"present": bool(voice.get("present")),
                  "ratio": _as_float(voice.get("ratio")),
                  "segments": [[_as_float(a), _as_float(b)] for a, b in
                               (s for s in _list(voice.get("segments")) if isinstance(s, (list, tuple)) and len(s) >= 2)][:30],
                  "gender_hint": _as_text(voice.get("gender_hint"), 24)},
        "music": {"present": bool(music.get("present")),
                  "ratio": _as_float(music.get("ratio")),
                  "segments": [[_as_float(a), _as_float(b)] for a, b in
                               (s for s in _list(music.get("segments")) if isinstance(s, (list, tuple)) and len(s) >= 2)][:30]},
        "sfx": {"present": bool(sfx.get("present")),
                "count": _as_int(sfx.get("count")),
                "types_zh": {k: _as_int(v) for k, v in _dict(sfx.get("types_zh")).items()},
                "events": events},
        "per_clip": {k: _as_float(v) for k, v in _dict(per_clip).items()
                     if isinstance(v, (int, float))},
    }


def _adapt_packaging(raw: dict | None) -> dict:
    pack = _dict(raw)
    cues = []
    for cue in _list(pack.get("text_cues"))[:MAX_TEXT_CUES]:
        if not isinstance(cue, dict):
            continue
        cues.append({"start": _as_float(cue.get("t0", cue.get("start"))),
                     "end": _as_float(cue.get("t1", cue.get("end"))),
                     "kind": _as_text(cue.get("kind"), 24),
                     "kind_zh": _as_text(cue.get("kind_zh"), 24),
                     "text": _as_text(cue.get("text"), 200)})
    stickers = []
    for st in _list(pack.get("stickers"))[:120]:
        if isinstance(st, dict):
            stickers.append({"start": _as_float(st.get("start")), "end": _as_float(st.get("end")),
                             "kind": _as_text(st.get("kind"), 24),
                             "kind_zh": _as_text(st.get("kind_zh"), 24),
                             "confidence": _as_text(st.get("confidence"), 16)})
    return {
        "present": bool(pack),
        "text_cues": cues,
        "stickers": stickers,
        "counts": {k: _as_int(v) for k, v in _dict(pack.get("counts")).items()},
        "summary": _as_text_list(pack.get("summary_zh"), 10),
    }


def _adapt_production_plan(raw: dict) -> dict:
    """上游的生产计划。只保留"要几个生成单元、大致多少次调用"这种能帮人估算的信息。

    明确不带 `prompt` / `refs`：那是上游对着它自己的 capsule-cinema 编排器写的，
    九日不复用那套编排（规划里已裁决），带过来只会诱导误用。
    """
    plan = _dict(raw)
    units = []
    for unit in _list(plan.get("units"))[:MAX_PRODUCTION_UNITS]:
        if not isinstance(unit, dict):
            continue
        units.append({"id": _as_text(unit.get("id"), 16),
                      "kind": _as_text(unit.get("kind"), 24),
                      "label": _as_text(unit.get("label"), 32),
                      "label_zh": schema.label_zh(_as_text(unit.get("label"), 32)),
                      "shots": [_as_int(s) for s in _list(unit.get("shots"))[:40]],
                      "start": _as_float(unit.get("start")),
                      "end": _as_float(unit.get("end")),
                      "calls": _as_int(unit.get("calls")),
                      "note": _as_text(unit.get("note"), 200)})
    return {
        "model": _as_text(plan.get("model"), 48),
        "model_name": _as_text(plan.get("model_name"), 60),
        "calls": _as_int(plan.get("calls")),
        "gen_shots": _as_int(plan.get("gen_shots")),
        "summary": _as_text(plan.get("summary"), 400),
        "engine_note": _as_text(plan.get("engine_note"), 400),
        "units": units,
    }


def _adapt_artifacts(entries: dict[str, Any]) -> dict:
    """产物相对引用。全部过 `rel_path`，绝对路径一律丢弃。"""
    out: dict[str, str] = {}
    for key, raw in entries.items():
        safe = rel_path(raw)
        if safe:
            out[key] = safe
    return out


# ---------------------------------------------------------------------------
# 时间轴校验
# ---------------------------------------------------------------------------
def check_timeline(shots: list[dict], duration: float) -> list[dict]:
    """校验镜头表：有序、不重叠、不越界、覆盖整条视频。

    返回问题列表（空 = 正常）。问题分两类：
    - `error`：镜头表不可用（重叠 / 越界 / 时长为负），调用方应把 state 降为 failed；
    - `warn` ：可用但不完整（首尾没覆盖），降为 partial 并记降级。

    为什么不"自动修正"：把重叠的镜头悄悄裁开会改变用户的复刻结果。宁可如实报。
    """
    issues: list[dict] = []
    if not shots:
        return [{"level": "error", "code": "NO_SHOTS", "message": "没有镜头"}]
    for i, shot in enumerate(shots):
        if shot["end"] <= shot["start"]:
            issues.append({"level": "error", "code": "SHOT_RANGE_INVALID",
                           "message": "第%d镜区间非法：%.3f → %.3f"
                                      % (shot["index"], shot["start"], shot["end"])})
        if shot["start"] < -0.001:
            issues.append({"level": "error", "code": "SHOT_NEGATIVE_START",
                           "message": "第%d镜起点为负：%.3f" % (shot["index"], shot["start"])})
        if duration > 0 and shot["end"] > duration + 0.5:
            issues.append({"level": "error", "code": "SHOT_OUT_OF_BOUNDS",
                           "message": "第%d镜越过片尾：%.3f > %.3f"
                                      % (shot["index"], shot["end"], duration)})
        if i:
            prev = shots[i - 1]
            overlap = prev["end"] - shot["start"]
            if overlap > schema.TIMELINE_GAP_TOLERANCE:
                issues.append({"level": "error", "code": "SHOT_OVERLAP",
                               "message": "第%d镜与第%d镜重叠 %.3fs"
                                          % (prev["index"], shot["index"], overlap)})
            elif overlap < -schema.TIMELINE_GAP_TOLERANCE:
                issues.append({"level": "warn", "code": "SHOT_GAP",
                               "message": "第%d镜与第%d镜之间有 %.3fs 空档"
                                          % (prev["index"], shot["index"], -overlap)})
    if duration > 0:
        if shots[0]["start"] > schema.TIMELINE_GAP_TOLERANCE:
            issues.append({"level": "warn", "code": "HEAD_GAP",
                           "message": "开头 %.3fs 没有镜头" % shots[0]["start"]})
        tail = duration - shots[-1]["end"]
        if tail > schema.TIMELINE_GAP_TOLERANCE:
            issues.append({"level": "warn", "code": "TAIL_GAP",
                           "message": "结尾 %.3fs 没有镜头" % tail})
    return issues


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def _flag_suspicious_shot_count(shots: list[dict], duration: float,
                                degradations: "_Degradations") -> None:
    """镜头数明显偏少时，把整份结果标成"切点可能漏检"，并压全部镜头进待确认。

    判据（来自 P1 实测，不是拍脑袋）：时长 ≥10 秒却只有 1 镜，或平均镜长 >8 秒。
    这两种情况在真实短片里几乎不出现，出现就说明分析器的内容门把切点整片漏掉了。
    """
    if not shots or duration < schema.SUSPICIOUS_MIN_DURATION:
        return
    average = duration / len(shots)
    if len(shots) > 1 and average <= schema.SUSPICIOUS_AVG_SHOT_SECONDS:
        return
    degradations.add(
        "SHOT_COVERAGE_SUSPICIOUS",
        "%.1f 秒只切出 %d 镜（平均 %.1f 秒/镜），切点可能整片漏检；"
        "低对比度硬切、纯色底动效是已知的失败场景，建议人工核对或改用快速拆镜"
        % (duration, len(shots), average))
    for shot in shots:
        shot["needs_confirmation"] = True
        reasons = shot.setdefault("confirmation_reasons", [])
        if "shots_suspicious" not in reasons:
            reasons.append("shots_suspicious")


def adapt(breakdown: dict, *, analysis_id: str, reference_asset_id: str,
          asset: dict | None = None, mode: dict | None = None,
          analyzer_version: str = "", elapsed_seconds: float = 0.0) -> dict:
    """上游 breakdown → 标准分析结果。

    参数：
    - `breakdown`: 上游 `breakdown.json` 解析后的 dict；
    - `analysis_id` / `reference_asset_id`: 九日自己的标识；
    - `asset`: 九日素材库里的素材记录（用于补文件名/时长，避免依赖上游 source.path）；
    - `mode`: 本次分析模式 `{"vlm":bool,"ocr":bool,"stems":bool,"packaging":bool}`；
    - `analyzer_version`: 实际探测到的上游版本（空则用 schema 常量）。
    """
    if not isinstance(breakdown, dict):
        raise schema.AnalysisError("E_ANALYSIS_INVALID", "上游结果不是 JSON 对象")

    asset = asset or {}
    mode = dict(mode or {})
    degradations = _Degradations()

    tool = _dict(breakdown.get("tool"))
    upstream_schema = _as_text(breakdown.get("schema"), 64)
    if upstream_schema and upstream_schema != "rea_video.breakdown.v1":
        degradations.add("UPSTREAM_SCHEMA_MISMATCH", upstream_schema)

    analysis_block = _dict(breakdown.get("analysis"))
    vlm_info = _dict(analysis_block.get("vlm"))
    vlm_status = _as_text(vlm_info.get("status"), 32) or "off"
    if vlm_status == "not_configured":
        degradations.add("VLM_NOT_CONFIGURED")
    elif vlm_status == "failed":
        degradations.add("VLM_ALL_FAILED")
    elif vlm_status == "partial":
        degradations.add("VLM_PARTIAL")
    elif vlm_status == "off" and mode.get("vlm"):
        degradations.add("VLM_REQUESTED_NO_CONFIG")
    if mode.get("vlm") and vlm_info.get("whole_ok") is False:
        degradations.add("VLM_WHOLE_FAILED")

    ocr_flag = analysis_block.get("ocr")
    if mode.get("ocr") is False:
        degradations.add("OCR_DISABLED")
    elif ocr_flag is False and mode.get("ocr") is not False:
        degradations.add("OCR_DISABLED")
    if not mode.get("stems"):
        degradations.add("STEMS_SKIPPED")
    if _dict(breakdown.get("packaging")) and _as_int(_dict(breakdown.get("packaging")).get("version")) == 0:
        degradations.add("PACKAGING_FAILED")

    source = _adapt_source(breakdown.get("source"), asset)
    raw_shots = _list(breakdown.get("shots"))
    shots = [_adapt_shot(rec) for rec in raw_shots if isinstance(rec, dict)]
    shots.sort(key=lambda s: (s["start"], s["index"]))
    for position, shot in enumerate(shots, start=1):
        shot["index"] = position                       # 上游 index 可能与排序不一致，以时间顺序为准

    if not shots:
        degradations.add("NO_SHOTS")
    timeline = check_timeline(shots, source["duration"])
    for issue in timeline:
        if issue["level"] == "warn":
            degradations.add("SHOT_COVERAGE_GAP",
                             "；".join(i["message"] for i in timeline
                                       if i["level"] == "warn")[:300])

    # 预览图缺失 ⇒ 上游在这个路径下读图失败（非 ASCII 路径的 cv2 限制），如实记降级。
    missing_preview = sum(1 for s in shots if not s["preview"]["first"])
    if missing_preview:
        degradations.add("FRAME_READ_DEGRADED", "%d 镜缺少首帧图" % missing_preview)

    # 镜头数可疑（P1 实测：低对比度硬切/纯色动效上，分析器会整片漏检并诚实返回 1 镜）。
    # 这种结果"能用"是假象——它把一个 24 秒的片子报成一镜到底。必须显式标出，
    # 并且把每一镜压进待确认：不这么做，用户会以为"AI 说这片子没剪过"。
    _flag_suspicious_shot_count(shots, source["duration"], degradations)

    artifacts = _adapt_artifacts({
        "storyboard": _dict(breakdown.get("assets")).get("storyboard"),
        "audio_timeline": _dict(breakdown.get("assets")).get("audio_timeline"),
        "packaging_timeline": _dict(_dict(breakdown.get("packaging")).get("files")).get("timeline"),
    })

    has_error = any(issue["level"] == "error" for issue in timeline)
    pending = sum(1 for s in shots if s["needs_confirmation"])
    if has_error:
        state = "failed"
    elif degradations.to_list() or pending:
        state = "partial"
    else:
        state = "succeeded"

    return {
        "schema": schema.SCHEMA,
        "schema_version": schema.SCHEMA_VERSION,
        "analysis_id": analysis_id,
        "reference_asset_id": reference_asset_id,
        "state": state,
        "analyzer": {
            "name": _as_text(tool.get("name"), 40) or schema.ANALYZER_NAME,
            "version": _as_text(tool.get("version"), 40) or analyzer_version or schema.ANALYZER_VERSION,
            "commit": schema.ANALYZER_COMMIT,
            "upstream_schema": upstream_schema,
            "mode": {"vlm": bool(mode.get("vlm")), "ocr": bool(mode.get("ocr")),
                     "stems": bool(mode.get("stems")), "packaging": bool(mode.get("packaging", True))},
            "elapsed_seconds": _as_float(elapsed_seconds or analysis_block.get("seconds")),
            "visual_coverage": {
                "observed_shots": sum(bool(s["visual_evidence"]["observed"]) for s in shots),
                "total_shots": len(shots),
                "described_shots": sum(bool(s["description"]) for s in shots),
                "status": vlm_status,
            },
        },
        "source": source,
        "provenance": _adapt_provenance(breakdown.get("provenance")),
        "summary": _adapt_summary(breakdown.get("summary"), shots, source),
        "shots": shots,
        "packaging": _adapt_packaging(breakdown.get("packaging")),
        "audio": _adapt_audio(breakdown.get("audio"), breakdown.get("per_clip_audio")),
        "production_plan": _adapt_production_plan(breakdown.get("production_plan")),
        "artifacts": artifacts,
        "timeline_issues": timeline,
        "confirmation": {
            "pending_shots": pending,
            "total_shots": len(shots),
            "threshold": schema.CONFIRM_CONFIDENCE_THRESHOLD,
            "confirmed": False,
        },
        "degradations": degradations.to_list(),
        "created_at": now_iso(),
    }


def load_breakdown(path: str | Path) -> dict:
    """读上游 breakdown.json。解析失败给出明确错误，不返回半个结果。"""
    target = Path(path)
    if not target.is_file():
        raise schema.AnalysisError("E_ANALYSIS_MISSING", "分析结果文件不存在", str(target.name))
    try:
        with target.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise schema.AnalysisError("E_ANALYSIS_INVALID", "分析结果无法解析",
                                   f"{type(exc).__name__}: {exc}")
    if not isinstance(raw, dict):
        raise schema.AnalysisError("E_ANALYSIS_INVALID", "分析结果不是对象")
    return raw
