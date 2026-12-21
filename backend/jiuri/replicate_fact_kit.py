# -*- coding: utf-8 -*-
"""爆款复刻 stepkit 三层解耦引擎：
1. 固定 Schema 协议层（商品事实卡 ProductFactCard）；
2. 确定性事实锚点校验闸（纯代码规则检测：原片第三方品牌残留、平台违禁极限词、无依据夸大背书）；
3. 纯代码 VideoFormatter 层（按目标视频模型协议族拼装结构化视频生成提示词）。
"""
from __future__ import annotations

import re
from typing import Any

# 平台广告法与电商审核高频违禁极限词库
PROHIBITED_EXTREME_WORDS: tuple[tuple[str, str], ...] = (
    ("全网第一", "改为「人气热销款」或「口碑推荐」"),
    ("销量第一", "改为「广受好评」或列出事实卡登记的真实数据"),
    ("行业第一", "改为「品质之选」"),
    ("世界第一", "删去绝对化措辞，描述具体材质或工艺"),
    ("全网最低", "改为「性价比出众」或具体活动价"),
    ("最低价", "改为「限时优惠价」"),
    ("国家级", "无官方认证依据请删除"),
    ("最高级", "改为「高配版 / 旗舰款」"),
    ("最佳", "改为「优选 / 实用」"),
    ("极致", "改为「细腻 / 扎实」"),
    ("唯一", "改为「特色设计」"),
    ("绝对", "改为「更安心 / 更省心」"),
    ("100%有效", "改为具体使用体验描述"),
    ("百分之百有效", "改为具体使用体验描述"),
    ("包治百病", "医疗功效承诺违规，请删除"),
    ("根治", "医疗功效承诺违规，请改为日常护理体验"),
    ("永不反弹", "改为「配合日常坚持使用」"),
    ("永久有效", "改为「持久陪伴 / 耐用设计」"),
    ("秒杀一切", "改为「亮点突出」"),
    ("吊打", "避免贬损竞品，改为突出自身核心卖点"),
    ("必买", "改为「值得入手」"),
    ("史无前例", "改为「全新升级」"),
)

# 强背书关键词：若未出现在商品事实卡的 evidence / certifications / selling_points 中，则标红提醒
STRONG_CLAIM_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"临床(验证|测试|实测|证明)", "涉及临床背书，请确认事实卡中有对应检测依据或改为日常体验"),
    (r"(国家|国际|权威)?专利(技术|认证|配方)?", "涉及专利背书，请核对事实卡是否登记专利号/依据"),
    (r"(SGS|FDA|CMA|CNAS|质检报告|权威检测)", "涉及第三方质检认证，请先在商品事实卡登记依据"),
    (r"(\d+万\+|百万|千万)(家庭|宝妈|用户|家长)?(在用|选择|好评|销量)", "涉及具体销量/用户量数字，请确保事实卡已登记真实口径"),
    (r"(清华|北大|哈佛|中科院|三甲医院|院士|博士团队)(研发|推荐|背书|联合)", "涉及机构/专家背书，无事实依据请删除"),
)

# 常见竞品/参考片第三方品牌线索抽取词（用于辅助识别，在「同款/官方/旗舰/教材/产品/系列」前截断）
_BRAND_HINT_RE = re.compile(
    r"(?:品牌|牌子|来自|出自)[：:\s]*([A-Za-z0-9\u4e00-\u9fff]{2,12}?)(?=同款|旗舰|官方|教材|产品|系列|门店|的|[，,。！？!?\s]|$)"
)


def extract_product_fact_card(
    raw_text: str,
    *,
    source_transcript: str = "",
    known_source_brands: list[str] | None = None,
) -> dict[str, Any]:
    """从粘贴的商品资料文本中提取标准化商品事实卡，同时从参考片原台词抽取待排查第三方品牌与背书。"""
    text = str(raw_text or "").strip()
    lines = [re.sub(r"^[\-\*•\d\.\)\s]+", "", ln).strip() for ln in text.splitlines() if ln.strip()]

    def _pick(prefixes: tuple[str, ...]) -> str:
        for ln in lines:
            for p in prefixes:
                m = re.match(rf"^(?:{p})[：:\s]+(.+)$", ln, re.IGNORECASE)
                if m:
                    return m.group(1).strip()
        return ""

    product_name = _pick(("商品名称", "商品名", "产品名", "品名", "书名", "标题")) or (lines[0][:40] if lines else "")
    brand = _pick(("品牌", "自有品牌", "店铺品牌", "厂商"))
    price_spec = _pick(("价格", "售价", "规格", "活动价", "到手价", "价位"))
    audience = _pick(("适用人群", "受众", "适合", "对象", "年级"))
    evidence_raw = _pick(("背书依据", "资质", "认证", "检测", "专利", "依据"))
    forbidden_raw = _pick(("禁用词", "避雷词", "禁止出现", "敏感词"))

    # 提取卖点列表
    selling_points: list[str] = []
    for ln in lines:
        if any(re.match(rf"^(?:{p})[：:\s]+", ln) for p in ("商品名称", "商品名", "产品名", "品名", "品牌", "价格", "售价", "规格", "适用人群", "禁用词", "背书依据")):
            continue
        cleaned = re.sub(r"^(?:卖点|核心卖点|亮点)\d*[：:\s]*", "", ln).strip()
        if cleaned and cleaned != product_name and len(cleaned) >= 3:
            selling_points.append(cleaned[:120])
    if not selling_points and len(lines) > 1:
        selling_points = [ln[:120] for ln in lines[1:6]]

    evidences = [x.strip() for x in re.split(r"[，,、;；/|]+", evidence_raw) if x.strip()]
    custom_forbidden = [x.strip() for x in re.split(r"[，,、;；/|]+", forbidden_raw) if x.strip()]

    # 从参考片原文提取原片品牌与强背书话术
    src_text = str(source_transcript or "")
    source_brands = [b.strip() for b in (known_source_brands or []) if str(b).strip()]
    for m in _BRAND_HINT_RE.finditer(src_text):
        cand = m.group(1).strip()
        if cand and cand != brand and cand not in source_brands:
            source_brands.append(cand)

    source_claims: list[str] = []
    for pat, _tip in STRONG_CLAIM_PATTERNS:
        for m in re.finditer(pat, src_text):
            val = m.group(0).strip()
            if val and val not in source_claims:
                source_claims.append(val)

    return {
        "schema_version": 1,
        "product_name": product_name,
        "brand": brand,
        "price_spec": price_spec,
        "audience": audience,
        "selling_points": selling_points[:8],
        "evidences": evidences,
        "custom_forbidden": custom_forbidden,
        "source_brands": source_brands,
        "source_claims": source_claims,
    }


def audit_replicate_script(script_text: str, fact_card: dict[str, Any]) -> dict[str, Any]:
    """事实锚点校验闸：纯确定性规则扫描，输出精确定位标红的违规项与合规得分。"""
    text = str(script_text or "")
    card = fact_card if isinstance(fact_card, dict) else {}
    own_brand = str(card.get("brand") or "").strip().lower()
    source_brands = [str(b).strip() for b in (card.get("source_brands") or []) if str(b).strip()]
    custom_forbidden = [str(w).strip() for w in (card.get("custom_forbidden") or []) if str(w).strip()]

    evidence_corpus = " ".join([
        str(card.get("product_name") or ""),
        str(card.get("brand") or ""),
        str(card.get("price_spec") or ""),
        " ".join(str(x) for x in (card.get("selling_points") or [])),
        " ".join(str(x) for x in (card.get("evidences") or [])),
    ]).lower()

    issues: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int, int]] = set()

    def _add(kind: str, severity: str, matched: str, start: int, end: int, suggestion: str) -> None:
        key = (kind, start, end)
        if key in seen_spans:
            return
        seen_spans.add(key)
        issues.append({
            "kind": kind,
            "severity": severity,
            "matched": matched,
            "start": start,
            "end": end,
            "suggestion": suggestion,
        })

    # 1. 原片第三方品牌残留检查（高危）
    for sb in source_brands:
        if own_brand and sb.lower() == own_brand:
            continue
        for m in re.finditer(re.escape(sb), text, re.IGNORECASE):
            replace_hint = f"检测到原片品牌「{sb}」残留，请替换为自有品牌「{card.get('brand') or '你的品牌'}」"
            _add("brand_leak", "high", m.group(0), m.start(), m.end(), replace_hint)

    # 2. 平台广告法极限违禁词 + 用户自定义禁词（高危）
    for word, tip in PROHIBITED_EXTREME_WORDS:
        for m in re.finditer(re.escape(word), text, re.IGNORECASE):
            _add("prohibited_word", "high", m.group(0), m.start(), m.end(), tip)

    for cw in custom_forbidden:
        for m in re.finditer(re.escape(cw), text, re.IGNORECASE):
            _add("prohibited_word", "high", m.group(0), m.start(), m.end(), f"命中事实卡自定义禁用词「{cw}」，请删除或改写")

    # 3. 无事实卡依据的夸大背书检查（中危）
    for pat, tip in STRONG_CLAIM_PATTERNS:
        for m in re.finditer(pat, text):
            frag = m.group(0)
            if frag.lower() not in evidence_corpus:
                _add("unsupported_claim", "medium", frag, m.start(), m.end(), tip)

    issues.sort(key=lambda x: (x["start"], 0 if x["severity"] == "high" else 1))
    high_cnt = sum(1 for i in issues if i["severity"] == "high")
    med_cnt = sum(1 for i in issues if i["severity"] == "medium")
    score = max(0, 100 - high_cnt * 22 - med_cnt * 10)
    return {
        "passed": len(issues) == 0,
        "score": score,
        "summary": {
            "total": len(issues),
            "high": high_cnt,
            "medium": med_cnt,
            "brand_leak": sum(1 for i in issues if i["kind"] == "brand_leak"),
            "prohibited_word": sum(1 for i in issues if i["kind"] == "prohibited_word"),
            "unsupported_claim": sum(1 for i in issues if i["kind"] == "unsupported_claim"),
        },
        "issues": issues,
    }


VIDEO_FORMATTERS: list[dict[str, str]] = [
    {"id": "seedance", "name": "豆包 Seedance", "hint": "分镜节拍 + 主体动作 + 景别自然中文描述"},
    {"id": "kling", "name": "可灵 Kling", "hint": "主体锁定 + 精准运镜指令 + 光影质感"},
    {"id": "sora", "name": "OpenAI Sora", "hint": "电影级连贯镜头叙事 + 物理光影与声音氛围"},
    {"id": "veo", "name": "Google Veo", "hint": "电影构图 + 镜头运动 + 同期声场提示"},
    {"id": "hailuo", "name": "海螺 MiniMax", "hint": "强主体表现 + 动态细节 + 清晰情绪氛围"},
    {"id": "wan", "name": "通义万相 Wan", "hint": "结构化主客体 + 场景光线 + 镜头时长节奏"},
]


def format_video_prompt(
    formatter_id: str,
    *,
    fact_card: dict[str, Any],
    shot: dict[str, Any],
) -> dict[str, Any]:
    """纯代码 VideoFormatter 层：把商品事实卡 + 单镜脚本按目标模型风格确定性组装提示词。"""
    fid = str(formatter_id or "seedance").strip().lower()
    card = fact_card if isinstance(fact_card, dict) else {}
    s = shot if isinstance(shot, dict) else {}

    product = str(card.get("product_name") or "商品主角").strip()
    brand = str(card.get("brand") or "").strip()
    selling = "、".join(str(x) for x in (card.get("selling_points") or [])[:2])
    visual = str(s.get("visual") or "").strip() or f"清晰展示{product}的外观质感与使用场景"
    shot_size = str(s.get("shot_size") or "中景").strip()
    camera = str(s.get("camera_move") or "平稳推进").strip()
    dialogue = str(s.get("dialogue") or "").strip()
    duration = s.get("duration_sec") or 5
    ratio = str(s.get("ratio") or "9:16").strip()

    subject_line = f"{brand}{product}".strip() if brand and brand not in product else product

    if fid == "kling":
        prompt = (
            f"【主体】{subject_line}（外观细节保持稳定不变形）。"
            f"【景别与运镜】{shot_size}，镜头{camera}。"
            f"【画面动作】{visual}。"
            + (f"【核心特征】突出{selling}。" if selling else "")
            + "【光影质感】自然商业棚拍柔光，浅景深，4K 商业广告级清晰度，无文字水印。"
        )
        negative = "画面畸变、品牌文字乱码、手指变形、闪烁、低画质水印"
    elif fid == "sora":
        prompt = (
            f"Commercial product cinematography ({ratio}, ~{duration}s). "
            f"Subject: {subject_line}. Shot scale: {shot_size}, camera motion: {camera}. "
            f"Action & framing: {visual}. "
            + (f"Key visual highlights: {selling}. " if selling else "")
            + (f"Ambient voice/mood cue: {dialogue}. " if dialogue else "")
            + "Clean natural lighting, realistic textures, smooth motion continuity, no overlaid subtitles."
        )
        negative = "watermarks, garbled text overlays, morphing product shape"
    elif fid == "veo":
        prompt = (
            f"A crisp {duration}-second commercial shot ({ratio}) featuring {subject_line}. "
            f"Composition: {shot_size} with {camera} camera movement. "
            f"Visual scene: {visual}. "
            + (f"Product focus: {selling}. " if selling else "")
            + "Soft studio key light, tactile surface detail, natural ambient soundscape, cinematic realism."
        )
        negative = "blurry edges, distorted logos, synthetic flicker"
    elif fid == "hailuo":
        prompt = (
            f"{shot_size}，{camera}。画面中心聚焦{subject_line}，{visual}。"
            + (f"清晰呈现{selling}细节。" if selling else "")
            + "光线干净通透，主体动作自然流畅，质感真实细腻，无杂乱字幕与水印。"
        )
        negative = "变形、模糊、多手、水印、乱码"
    elif fid == "wan":
        prompt = (
            f"商业短视频实拍质感，{ratio} 竖屏构图，{shot_size}，镜头{camera}。"
            f"主体为{subject_line}，{visual}。"
            + (f"重点表现：{selling}。" if selling else "")
            + "高动态范围自然光，色彩真实干净，细节锐利。"
        )
        negative = "低分辨率、画面抖动、畸形文字、水印"
    else:  # seedance 默认
        fid = "seedance"
        prompt = (
            f"【{shot_size} · {camera} · {duration}秒】主角商品：{subject_line}。"
            f"画面：{visual}。"
            + (f"视觉卖点：{selling}。" if selling else "")
            + (f"情绪与口播节奏参考：{dialogue}。" if dialogue else "")
            + "商业实拍光影，主体结构全程一致，丝滑运镜，画面干净无字幕水印。"
        )
        negative = "商品变形、字幕乱码、水印、闪烁跳帧"

    return {
        "formatter_id": fid,
        "prompt": prompt,
        "negative_prompt": negative,
        "recommended_params": {
            "ratio": ratio,
            "duration": int(max(4, min(15, round(float(duration))))),
            "resolution": "1080P",
        },
    }
