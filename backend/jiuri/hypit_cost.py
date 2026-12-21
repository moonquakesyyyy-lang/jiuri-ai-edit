# -*- coding: utf-8 -*-
"""P4：出片费用预估与付费生成模型状态（诚实版，不假装能付费）。

**本项目的现实**（施工任务书 P4 + 施工契约）：Hypit 的云端生成模型（Seedance、GPT Image
等）需要商户凭据，我们**还没有真实接入**。所以这一层不做任何「看起来能付费」的假象：

* `estimate()` 恒为 0 元，把成本逐项摊开，并说明「全程本地渲染」；
* `providers()` 恒为 `enabled=false` + 空列表 + 明确的 reason。

判据来自 P2/P3 实测：Hypit 本地渲染路线的 `providerRequestCount=0`，画面、字幕、动效都由
本机 rasterize 完成，素材预处理走本地 ffmpeg，不产生任何云端请求。

红线：**不联网、不读凭据、不新增依赖**；响应里不出现任何密钥或绝对路径。
等真正接入付费 Provider 时，才有资格在这里返回非 0 的 `total` 与 `billable=true`，
并且必须先按 skill `paid-api-probe-disclosure` 的规范做报价确认。
"""
from __future__ import annotations

from typing import Any

from . import validation

#: 当前路线的成本条目。`cost` 一律 0.0：这些动作全在本机完成。
LOCAL_ITEMS: tuple[str, ...] = (
    "画面渲染（本地 rasterize）",
    "字幕与动效（本地模板）",
    "素材预处理（本地 ffmpeg 抽帧/转码）",
)

#: 模板枚举与 `validation.HYPIT_TEMPLATES` 同源，这里只做只读转出。
TEMPLATES: tuple[str, ...] = validation.HYPIT_TEMPLATES
DEFAULT_TEMPLATE: str = validation.HYPIT_DEFAULT_TEMPLATE

CURRENCY = "CNY"

#: 付费生成模型接入状态：还没接。别把这里改成 True，除非真的接了且有商户凭据。
PAID_PROVIDERS_ENABLED = False
PAID_PROVIDERS_REASON = "未配置云端生成模型凭据；当前出片走纯本地渲染，零费用"


def template_of(request: Any) -> str:
    """从预估请求里取模板 id。

    唯一的调用点（`legacy_hypit` 的 `/hypit/cost`）只传 `{"template_id": ...}`，
    所以这里只认这一个位置：取不到或不在枚举里就回默认模板。预估本来也不受模板
    影响（两条路线当前都是 0 元）；真正 fail closed 的是任务提交侧的枚举校验
    （`validation.normalize_hypit`）。
    """
    value = request.get("template_id") if isinstance(request, dict) else None
    text = str(value or "").strip()
    return text if text in TEMPLATES else DEFAULT_TEMPLATE


def estimate(request: Any = None) -> dict:
    """出片前费用预估。当前路线**必须为 0**，`billable` 恒为 False。

    返回：
        {"currency":"CNY","total":0.0,"billable":False,
         "breakdown":[{"item":"画面渲染（本地 rasterize）","cost":0.0,"kind":"local"}, ...],
         "paid_providers":[],                # 当前没有可用付费 Provider
         "note":"本次出片全程本地渲染，不产生云服务费用"}
    """
    return {
        "template_id": template_of(request),
        "currency": CURRENCY,
        "total": 0.0,
        "billable": False,
        "breakdown": [{"item": item, "cost": 0.0, "kind": "local"}
                      for item in LOCAL_ITEMS],
        "paid_providers": [],
        "note": "本次出片全程本地渲染，不产生云服务费用",
    }


def providers() -> dict:
    """付费生成模型的可用性。没接入就如实说没有，绝不编造一个假 Provider。"""
    return {
        "enabled": bool(PAID_PROVIDERS_ENABLED),
        "configured": False,
        "items": [],
        "reason": PAID_PROVIDERS_REASON,
    }
