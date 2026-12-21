# -*- coding: utf-8 -*-
"""参考片摘要：把标准分析结果压成能进规划提示词的几百字。

为什么单独一层：
规划要求「不把完整报告送进模型」。一份 breakdown 有 90 KB，其中 95% 是给人和
前端看的证据细节；文案/分镜规划只需要七件事：节奏、开场钩子、结构段落、字幕与转场
风格、可借鉴的做法、不能照搬的做法、证据不足点。

同时这里给出 `fingerprint`：同一份标准结果 + 同一套提取规则，摘要必须逐字节可复现。
否则"复现对比"这件事就无从谈起（P2 验收项）。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import schema

#: 摘要里每类列表的条数上限。提示词有成本，宁少不许滥。
MAX_BORROW = 6
MAX_AVOID = 6
MAX_UNSURE = 6
MAX_STRUCTURE = 6
MAX_CUES_SAMPLE = 8
#: 拼成提示词后的字符预算（中文按字算）。超了就继续裁剪，绝不让提示词无限长。
PROMPT_CHAR_BUDGET = 1600

#: 转场名 → 中文。上游给的是英文枚举（cut/fade/dissolve/mg_transition/start），
#: 直接拼进中文提示词会读起来很怪。
_TRANSITION_ZH = {
    "cut": "硬切",
    "start": "片头",
    "fade": "黑场淡入淡出",
    "dissolve": "叠化",
    "mg_transition": "版式切换",
}

#: 制作方式分组 → 复刻时必须做的事 / 绝不能做的事。
#: 这几句话是产品立场，不是分析结论：把"能借鉴"和"不能照搬"分开是合规要求，
#: 不能让模型自己发挥。
_GROUP_BORROW = {
    "film": "借鉴机位、景别与打光思路，用自己拍的素材重做",
    "generate": "借鉴构图、动作节奏与转场方式，用视频模型重新生成",
    "render": "借鉴版式、信息层级与动效节奏，用代码/图文模板重建",
    "static": "借鉴排版与推拉参数，用静态图本地重建",
    "unknown": "先确认这一镜怎么做的，再决定复刻方式",
}
_GROUP_AVOID = {
    "film": "不要直接裁切搬运原片画面",
    "generate": "不要用原片画面当成品镜头；需要时只作首帧/参考",
    "render": "不要截图贴图冒充动效，文字要重排",
    "static": "不要把原图当素材直接用",
    "unknown": "不要在确认制作方式前自动生成",
}


def _percent(value: Any) -> str:
    try:
        return "%d%%" % round(float(value) * 100)
    except (TypeError, ValueError):
        return "—"


def _secs(value: Any) -> str:
    try:
        return "%.1fs" % float(value)
    except (TypeError, ValueError):
        return "—"


def build_digest(analysis: dict) -> dict:
    """标准结果 → 结构化摘要。纯函数，不写盘、不读文件。"""
    if not isinstance(analysis, dict) or analysis.get("schema") != schema.SCHEMA:
        raise schema.AnalysisError("E_ANALYSIS_INVALID", "摘要输入不是标准分析结果")

    summary = analysis.get("summary") or {}
    shots = analysis.get("shots") or []
    audio = analysis.get("audio") or {}
    packaging = analysis.get("packaging") or {}
    degradations = analysis.get("degradations") or []

    # ---- 结构段落：按制作方式分组连续镜头 -----------------------------------
    structure: list[dict] = []
    for shot in shots:
        group = (shot.get("production") or {}).get("group", "unknown")
        label_zh = (shot.get("production") or {}).get("label_zh", "")
        last = structure[-1] if structure else None
        if last and last["group"] == group:
            last["end"] = shot["end"]
            last["shots"] = last["shots"] + 1
            last["seconds"] = round(last["end"] - last["start"], 2)
        else:
            structure.append({"group": group, "label_zh": label_zh, "start": shot["start"],
                              "end": shot["end"], "shots": 1,
                              "seconds": round(shot["duration"], 2)})
        if len(structure) > MAX_STRUCTURE:
            structure = structure[:MAX_STRUCTURE]
            break

    # ---- 可借鉴 / 不能照搬 ------------------------------------------------
    groups_seen: list[str] = []
    for shot in shots:
        group = (shot.get("production") or {}).get("group", "unknown")
        if group not in groups_seen:
            groups_seen.append(group)
    borrow = [_GROUP_BORROW.get(g, _GROUP_BORROW["unknown"]) for g in groups_seen][:MAX_BORROW]
    avoid = [_GROUP_AVOID.get(g, _GROUP_AVOID["unknown"]) for g in groups_seen][:MAX_AVOID]
    # 需要用户真实素材的镜头：这是最硬的"必须准备"清单。
    real_shots = [(shot.get("material") or {}) for shot in shots]
    needs_material = []
    for shot in shots:
        material = shot.get("material") or {}
        if material.get("has_real_material"):
            kinds = [i.get("kind_zh") or i.get("kind") for i in (material.get("items") or [])
                     if i.get("real_material")]
            needs_material.append({"shot_id": shot["shot_id"],
                                   "kinds": sorted({k for k in kinds if k})})
    refs = sorted({r.get("kind_zh") or r.get("kind") for shot in shots
                   for r in ((shot.get("material") or {}).get("references") or []) if r.get("kind")})
    if refs:
        borrow.append("需要准备参考物：" + "、".join(refs[:8]))

    # ---- 证据不足点 ------------------------------------------------------
    unsure = []
    for shot in shots:
        production = shot.get("production") or {}
        if "no_visual_model" in (shot.get("confirmation_reasons") or []):
            unsure.append("#%d 缺少逐镜看图证据" % shot["index"])
        if "visual_text_incomplete" in (shot.get("confirmation_reasons") or []):
            unsure.append("#%d 看图结果缺少具体画面描述" % shot["index"])
        reason = production.get("uncertain") or production.get("disputed")
        if reason:
            unsure.append("#%d %s" % (shot["index"], str(reason)[:80]))
        elif shot.get("needs_confirmation") and production.get("confidence", 1) < schema.CONFIRM_CONFIDENCE_THRESHOLD:
            unsure.append("#%d 置信度只有 %s" % (shot["index"], _percent(production.get("confidence"))))
    for item in degradations:
        code = item.get("code") if isinstance(item, dict) else ""
        if code in ("VLM_NOT_CONFIGURED", "VLM_ALL_FAILED", "VLM_PARTIAL", "OCR_DISABLED",
                    "OCR_UNAVAILABLE", "OCR_FAILED", "SHOT_COVERAGE_GAP", "FRAME_READ_DEGRADED"):
            unsure.append("（分析层）" + str(item.get("message") or "")[:90])
    deduped: list[str] = []
    for item in unsure:
        if item not in deduped:
            deduped.append(item)

    # ---- 字幕/包装风格 ---------------------------------------------------
    cues = packaging.get("text_cues") or []
    subtitle_count = sum(1 for c in cues if c.get("kind") == "subtitle")
    huazi_count = sum(1 for c in cues if c.get("kind") == "huazi")
    title_count = sum(1 for c in cues if c.get("kind") == "title")
    cue_samples = [str(c.get("text") or "")[:40] for c in cues[:MAX_CUES_SAMPLE] if c.get("text")]
    transition_counts = summary.get("transitions") or {}
    main_transition = max(transition_counts, key=transition_counts.get) if transition_counts else ""

    # ---- 声音 -------------------------------------------------------
    voice = audio.get("voice") or {}
    music = audio.get("music") or {}
    sfx = audio.get("sfx") or {}
    sound_bits = []
    if voice.get("present"):
        sound_bits.append("有人声")
    if music.get("present"):
        sound_bits.append("有配乐%s" % ("（%s BPM）" % int(audio["tempo_bpm"])
                                     if audio.get("tempo_bpm") else ""))
    if sfx.get("count"):
        sound_bits.append("音效 %d 处" % sfx["count"])
    if audio.get("beat_synced_edit"):
        sound_bits.append("剪辑卡在节拍上")

    digest = {
        "schema": "jiuri.reference_analysis.digest.v1",
        "analysis_id": analysis.get("analysis_id"),
        "reference_asset_id": analysis.get("reference_asset_id"),
        "duration": _secs((analysis.get("source") or {}).get("duration")),
        "shot_count": len(shots),
        "pacing": summary.get("pacing") or "",
        "avg_shot_seconds": summary.get("avg_shot_seconds") or 0,
        "hook": summary.get("hook") or "",
        "verdict": summary.get("verdict") or "",
        "confidence": summary.get("confidence") or 0,
        "structure": structure,
        "production_mix": summary.get("production_mix") or [],
        "subtitle": {"count": subtitle_count, "huazi": huazi_count, "title": title_count,
                     "samples": cue_samples,
                     "coverage": bool(cues)},
        "transitions": transition_counts,
        "main_transition": _TRANSITION_ZH.get(main_transition, main_transition),
        "sound": "；".join(sound_bits),
        "borrow": borrow,
        "avoid": avoid,
        "needs_material": needs_material[:MAX_BORROW],
        "unsure": deduped[:MAX_UNSURE],
        "degraded": bool(degradations),
        "vlm_used": any((s.get("visual_evidence") or {}).get("source") == "vlm" for s in shots),
        "visual_coverage": (analysis.get("analyzer") or {}).get("visual_coverage") or {},
    }
    digest["fingerprint"] = digest_fingerprint(digest)
    return digest


def digest_fingerprint(digest: dict) -> str:
    """摘要指纹：去掉易变字段（analysis_id / 时间戳）后取 sha256。

    同一段视频、同一分析模式、同一套规则 ⇒ 指纹相同。这条是 P2 验收项
    「同一输入、同一模式的规范化摘要可复现」的可执行判据。
    """
    stable = {k: v for k, v in digest.items()
              if k not in ("fingerprint", "analysis_id", "reference_asset_id")}
    payload = json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def digest_to_prompt(digest: dict) -> str:
    """拼成给规划提示词用的中文段落。控制在 `PROMPT_CHAR_BUDGET` 内。"""
    lines: list[str] = []
    # pacing 里已经带了「平均 X/镜」，这里不再重复平均值，避免读起来像两句一样的话。
    lines.append("【参考片拆解】时长 %s，%d 个镜头，%s。"
                 % (digest.get("duration"), digest.get("shot_count"),
                    digest.get("pacing") or "节奏未知"))
    if digest.get("hook"):
        lines.append("开场钩子：" + digest["hook"])
    if digest.get("verdict"):
        lines.append("整体判定：" + digest["verdict"])
    structure = digest.get("structure") or []
    if structure:
        parts = ["%s×%d镜（%s）" % (item.get("label_zh") or "未知", item.get("shots", 0),
                                   _secs(item.get("seconds"))) for item in structure[:MAX_STRUCTURE]]
        lines.append("结构段落（按时间）：" + " → ".join(parts))
    subtitle = digest.get("subtitle") or {}
    pack_bits = []
    if subtitle.get("count"):
        pack_bits.append("字幕 %d 句" % subtitle["count"])
    if subtitle.get("huazi"):
        pack_bits.append("花字 %d 处" % subtitle["huazi"])
    if subtitle.get("title"):
        pack_bits.append("标题 %d 处" % subtitle["title"])
    if digest.get("main_transition"):
        pack_bits.append("转场以%s为主" % digest["main_transition"])
    if pack_bits:
        lines.append("包装风格：" + "、".join(pack_bits))
    if subtitle.get("samples"):
        lines.append("字幕样例：" + " / ".join(subtitle["samples"][:5]))
    if digest.get("sound"):
        lines.append("声音：" + digest["sound"])
    if digest.get("needs_material"):
        bits = ["%s=%s" % (item["shot_id"], "、".join(item["kinds"]))
                for item in digest["needs_material"][:5]]
        lines.append("必须准备的真实素材：" + "；".join(bits))
    borrow = digest.get("borrow") or []
    if borrow:
        lines.append("可以借鉴：" + "；".join(borrow[:MAX_BORROW]))
    avoid = digest.get("avoid") or []
    if avoid:
        lines.append("不能照搬：" + "；".join(avoid[:MAX_AVOID]))
    unsure = digest.get("unsure") or []
    if unsure:
        lines.append("证据不足（不要当成事实写进文案）：" + "；".join(unsure[:MAX_UNSURE]))
    if digest.get("degraded"):
        coverage = digest.get("visual_coverage") or {}
        if coverage:
            lines.append("本次分析有降级项；逐镜看图覆盖 %d/%d 镜，画面描述 %d 镜。" % (
                coverage.get("observed_shots", 0), coverage.get("total_shots", 0),
                coverage.get("described_shots", 0)))
        else:
            lines.append("本次分析有降级项；按逐镜证据与确认状态使用结果。")

    text = "\n".join(lines)
    if len(text) <= PROMPT_CHAR_BUDGET:
        return text
    # 超预算：先砍最不影响规划的两段（样例、保证不了的部分），再硬截断。
    trimmed = [line for line in lines if not line.startswith(("字幕样例：", "整体判定："))]
    text = "\n".join(trimmed)
    return text if len(text) <= PROMPT_CHAR_BUDGET else text[:PROMPT_CHAR_BUDGET] + "…"


def summarize(analysis: dict) -> dict:
    """给 meta 用的三行摘要（列表页展示，不读整份结果）。

    `pending_shots` 是「还需要用户动手的镜头数」，不是「客观需要确认的镜头数」——
    两者差在"已经确认过的"。列表上显示 5 会让用户以为确认按钮没生效。
    """
    summary = analysis.get("summary") or {}
    shots = analysis.get("shots") or []
    confirmed = set((analysis.get("confirmation") or {}).get("confirmed_shot_ids") or [])
    pending = sum(1 for shot in shots
                  if shot.get("needs_confirmation") and shot.get("shot_id") not in confirmed)
    return {
        "verdict": (summary.get("verdict") or "")[:200],
        "shot_count": len(shots),
        "confidence": summary.get("confidence") or 0,
        "pending_shots": pending,
        "needs_confirmation": sum(1 for s in shots if s.get("needs_confirmation")),
        "state": analysis.get("state") or "",
        "degradation_codes": [d.get("code") for d in (analysis.get("degradations") or [])],
    }
