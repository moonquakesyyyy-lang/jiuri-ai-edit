# -*- coding: utf-8 -*-
"""九日标准分析结果的契约常量：版本、状态、降级码、制作方式枚举。

一、为什么要有自己的 schema
`rea-video` 的 `breakdown.json` 是它的内部结构（`rea_video.breakdown.v1`），字段会随
上游演进。前端若直接消费它，上游改一个键名就会击穿界面。这里定义
`jiuri.reference_analysis.v1` 作为稳定契约：上游怎么变，都由 `adapter.py` 翻译。

二、三种"结果状态"必须分开（不能只有一个成功/失败）
- `succeeded`：全部分析步骤完成。
- `partial`  ：有可用结果，但存在降级（VLM 未配置、OCR 缺失、部分镜头失败…）。
- `failed`   ：拿不到可用结果（连镜头表都没有）。

界面必须区分这三类 + "待人工确认"。把 `partial` 显示成"成功"是欺骗：用户会以为
实拍/AI 的判断是模型看图得出的，实际上只是像素统计。

三、确认门槛
置信度低于 `CONFIRM_CONFIDENCE_THRESHOLD` 的镜头标记 `needs_confirmation=True`。
这**不是**说不能采用，而是说必须让人看一眼再采用；采用链路只接受已确认镜头。
"""
from __future__ import annotations

#: 标准结果的 schema 标识。前端按它判断版本，不兼容就拒绝渲染。
SCHEMA = "jiuri.reference_analysis.v1"
SCHEMA_VERSION = 1

#: 上游分析器身份。写死在这里，是为了让「同一份结果是谁产出的」可追溯；
#: 运行时以 runner 探测到的实际版本覆盖，这里的值是缺失时的兜底。
ANALYZER_NAME = "rea-video"
ANALYZER_VERSION = "0.1.0"
#: 上游 commit（P0 审计锁定）。升级上游必须同步改这里并重跑对比样本。
ANALYZER_COMMIT = "f831fc5e089ab85943bce95a765545d4b52bffd4"

#: 分析任务状态（与任务账本的状态名保持一致，便于复用现有任务中心 UI）。
STATES = ("queued", "running", "cancelling", "succeeded", "partial", "failed",
          "cancelled")
TERMINAL_STATES = ("succeeded", "partial", "failed", "cancelled")

#: 低于这个置信度就必须人工确认后才能采用。
CONFIRM_CONFIDENCE_THRESHOLD = 0.65

#: 制作方式枚举（upstream `classify.LABEL_ZH` 的稳定子集）。
#: 只收录九日需要区分的类别；上游新增类别在这里映射成 `unknown` 并记降级，
#: 不让未定义的字符串流到前端。
PRODUCTION_LABELS: dict[str, str] = {
    "live_action": "实拍",
    "ai_video": "AI 生成视频",
    "avatar": "数字人",
    "cg_3d": "3D 渲染",
    "code_render": "代码动效",
    "screen_capture": "录屏/截图",
    "still_motion": "静态图推拉",
    "static_hold": "静帧",
    "anim_2d": "2D 动画",
    "stop_motion": "定格动画",
    "unknown": "待确认",
}

#: 制作方式分组：决定"复刻靠拍、靠生成，还是靠代码重建"。
#: 采用链路按组给默认建议，不逐镜猜。
PRODUCTION_GROUPS: dict[str, str] = {
    "live_action": "film",
    "stop_motion": "film",
    "avatar": "generate",
    "ai_video": "generate",
    "cg_3d": "generate",
    "anim_2d": "generate",
    "code_render": "render",
    "screen_capture": "render",
    "still_motion": "static",
    "static_hold": "static",
    "unknown": "unknown",
}

#: 降级码 → 给人看的说明。前端不自己编文案，按码取这句。
#: 新增只能加，不能改已发布码的语义。
DEGRADATION_MESSAGES: dict[str, str] = {
    "VLM_NOT_CONFIGURED": "未配置视觉模型：制作方式只由像素与元数据统计判断，实拍/AI 的区分可信度有限",
    "VLM_REQUESTED_NO_CONFIG": "要求了视觉模型但没找到配置，已按离线模式继续",
    "VLM_ALL_FAILED": "视觉模型全部调用失败：已保留确定性结果，未编造画面结论",
    "VLM_PARTIAL": "部分镜头的视觉模型未返回结果",
    "VLM_WHOLE_FAILED": "整片结构的视觉分析失败",
    "OCR_DISABLED": "本次未启用 OCR：字幕/花字的时间轴缺失",
    "OCR_UNAVAILABLE": "OCR 组件不可用：只保留贴纸/图形检测，字幕与花字时间轴缺失",
    "OCR_FAILED": "OCR 执行失败：字幕与花字时间轴缺失",
    "STEMS_SKIPPED": "未做人声/配乐分离：人声与配乐只在混音层区分",
    "STEMS_FAILED": "人声/配乐分离失败：音频结论按混音层给出",
    "PACKAGING_FAILED": "剪辑包装层分析失败：字幕、花字、贴纸结果缺失",
    "FACE_MODEL_DOWNLOADED": "首次运行下载了人脸模型（联网行为，绿色包需预置或显式同意）",
    "FACE_MODEL_UNAVAILABLE": "人脸模型不可用：使用本地回退检测；缺少回退组件时跳过人脸与景别测量",
    "FRAME_READ_DEGRADED": "部分预览图读取失败：故事板与画质测量结果可能缺失（非 ASCII 路径限制）",
    "SHOT_COVERAGE_GAP": "镜头区间未完整覆盖整条视频",
    "SHOT_COVERAGE_SUSPICIOUS": "镜头数偏少，切点可能漏检",
    "UPSTREAM_LABEL_UNKNOWN": "上游返回了未定义制作方式，已归为待确认",
    "UPSTREAM_SCHEMA_MISMATCH": "上游结果版本与本适配器不一致，字段可能缺失",
    "NO_SHOTS": "没有拆出任何镜头",
    "AUDIO_ANALYSIS_FAILED": "音频分析失败：声音结论缺失",
}

#: 时间轴容差：相邻镜头首尾允许的缝隙（秒）。超过就是真断档，如实记降级。
TIMELINE_GAP_TOLERANCE = 0.05

#: 单条视频的分析时长上限（秒）。超过按超时失败，不无限等待。
MAX_ANALYSIS_SECONDS = 30 * 60

#: 「镜头数可疑」判定（来自 P1 实测，`docs/施工报告_参考片拆解P1样本验证_2026-11-03.md`）：
#: 在低对比度硬切、纯色底动效上，分析器的内容门会整片漏检，**诚实**地返回 1 个镜头。
#: 诚实是好事，但把"24 秒 1 镜"当结果交给用户，等于告诉他"这片子没剪过"。
#: 所以超过这个时长却只有这么几镜时，明确标成"切点可能漏检"，并把每一镜都压进待确认。
SUSPICIOUS_MIN_DURATION = 10.0
#: 平均镜长超过这个值，大概率是漏检（正常短视频平均 1~3 秒）。
SUSPICIOUS_AVG_SHOT_SECONDS = 8.0


class AnalysisError(RuntimeError):
    """分析层错误。`code` 走稳定错误码表，message 给人看。

    `status` 是给 HTTP 层用的映射，直接挂在异常上：分析链路有自己的错误语义
    （分析器缺失=503、结果缺失=404、结果损坏=502），塞进共享的 `_status_for`
    会让出片链路的错误码表也变得含糊。
    """

    #: code → HTTP 状态。未列出的按 500。
    STATUS = {
        "E_VALIDATION": 422,
        "E_VISUAL_FEE_CONFIRM": 422,
        "E_CONFLICT": 409,
        "E_NOT_FOUND": 404,
        "E_ANALYSIS_MISSING": 404,
        "E_ANALYSIS_ID_INVALID": 422,
        "E_ANALYSIS_INVALID": 502,
        "E_ANALYSIS_PATH_ESCAPE": 400,
        "E_ANALYZER_MISSING": 503,
        "E_ANALYZER_START_FAILED": 503,
        "E_ANALYZER_FAILED": 502,
        "E_TIMEOUT": 504,
        "E_CANCELLED": 409,
        "E_ASSET_MISSING": 404,
        "E_INTERRUPTED": 409,
        "E_INTERNAL": 500,
    }

    def __init__(self, code: str, message: str, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        self.status = self.STATUS.get(code, 500)

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


def label_zh(label: str) -> str:
    """上游制作方式 → 中文名。未收录的一律归「待确认」，绝不原样透出。"""
    return PRODUCTION_LABELS.get(label, PRODUCTION_LABELS["unknown"])


def production_group(label: str) -> str:
    return PRODUCTION_GROUPS.get(label, "unknown")


def known_label(label: str) -> bool:
    """上游类别是否在九日枚举内。不在就说明上游扩展了，需要同步适配。"""
    return label in PRODUCTION_LABELS and label != "unknown"
