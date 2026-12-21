# -*- coding: utf-8 -*-
"""参考片深度拆解：分析器适配层。

分层（不要混）：

1. **上游原始结果** —— `rea-video` 写的 `breakdown.json`。只用于诊断，不直接给前端，
   也不进任务请求。上游字段随时可能变，谁直接依赖它，谁就在上游升级那天炸。
2. **九日标准分析结果** —— `jiuri.reference_analysis.v1`（本包产出）。前端和后续
   适配器的唯一输入；字段是我们自己的契约，不是上游的镜像。
3. **用户确认结果** —— 用户改过哪些镜头、采用了哪些区间。落盘保存，供采用链路读取；
   分批确认按 shot_id 合并，不做整条覆盖。

边界纪律：本包只做「读上游产物 → 产出标准结果」，不调用模型、不渲染、不写任务账本。
真正的进程调用在 `runner.py`，HTTP 在 `analysis_api.py`。

Hypit 草稿转换（原 P6）**没有落地**：`draft_bundle` 的上游契约未明，自造一份会被
出片链路当合法任务收下，等于绕开人工确认直接渲染一条没人核过的片子。等契约清楚、
前端的调用点真的存在了再做，不留无人调用的桥接代码。
"""
from __future__ import annotations

from .schema import (
    ANALYZER_COMMIT,
    ANALYZER_NAME,
    ANALYZER_VERSION,
    CONFIRM_CONFIDENCE_THRESHOLD,
    DEGRADATION_MESSAGES,
    PRODUCTION_LABELS,
    SCHEMA,
    SCHEMA_VERSION,
    AnalysisError,
)

__all__ = [
    "ANALYZER_COMMIT",
    "ANALYZER_NAME",
    "ANALYZER_VERSION",
    "CONFIRM_CONFIDENCE_THRESHOLD",
    "DEGRADATION_MESSAGES",
    "PRODUCTION_LABELS",
    "SCHEMA",
    "SCHEMA_VERSION",
    "AnalysisError",
]
