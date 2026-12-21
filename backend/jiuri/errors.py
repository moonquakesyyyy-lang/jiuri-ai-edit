# -*- coding: utf-8 -*-
"""稳定错误码。前端按 code 分支，message 只给人看。"""

# 请求/校验
E_VALIDATION = "E_VALIDATION"
E_NOT_FOUND = "E_NOT_FOUND"
E_CONFLICT = "E_CONFLICT"
E_UNAUTHORIZED = "E_UNAUTHORIZED"
E_RATE_LIMITED = "E_RATE_LIMITED"

# 素材
E_ASSET_MISSING = "E_ASSET_MISSING"
E_ASSET_UNREADABLE = "E_ASSET_UNREADABLE"
E_ASSET_UNSUPPORTED = "E_ASSET_UNSUPPORTED"
E_ASSET_NO_VIDEO = "E_ASSET_NO_VIDEO"

# 能力
E_CAPABILITY_UNAVAILABLE = "E_CAPABILITY_UNAVAILABLE"
E_FFMPEG_MISSING = "E_FFMPEG_MISSING"
E_FFPROBE_MISSING = "E_FFPROBE_MISSING"

# 执行
E_ENGINE = "E_ENGINE"
E_FFMPEG_FAILED = "E_FFMPEG_FAILED"
E_TIMEOUT = "E_TIMEOUT"
E_CANCELLED = "E_CANCELLED"
E_OUTPUT_UNWRITABLE = "E_OUTPUT_UNWRITABLE"
E_OUTPUT_INVALID = "E_OUTPUT_INVALID"
E_DISK_FULL = "E_DISK_FULL"
E_INTERRUPTED = "E_INTERRUPTED"
E_INTERNAL = "E_INTERNAL"

# Hypit 主力化（P3）：一键出片的九类可复现失败，与施工契约 2.3 表一一对应。
# 前端按这张表映射中文文案（frontend/src/components/replicate/hypit-errors.ts），
# 所以名字一旦发布就不能改；新增只能加。
E_HYPIT_RUNTIME_MISSING = "E_HYPIT_RUNTIME_MISSING"   # 运行时缺失/被裁剪
# 浏览器所在目录/文件被标记为 Low 完整性级别（< Medium），Chrome 启动即崩 0x80000003。
# 依据：6 组对照实验（hypothesis-confirmed，见 hypit_health.py 模块头）。DACL 上的
# Everyone DENY(DeleteSubdirectoriesAndFiles) 实测无害，别按它归因改代码。
E_HYPIT_BROWSER_ACL = "E_HYPIT_BROWSER_ACL"
E_HYPIT_DISABLED = "E_HYPIT_DISABLED"                 # 开关关闭 / 非 local_only
E_HYPIT_DRAFT_INVALID = "E_HYPIT_DRAFT_INVALID"       # 3 轮自修仍不过校验
E_HYPIT_PREFLIGHT = "E_HYPIT_PREFLIGHT"               # 预检门禁拒绝
E_HYPIT_SUBMIT = "E_HYPIT_SUBMIT"                     # Build 提交失败
E_HYPIT_OBSERVE = "E_HYPIT_OBSERVE"                   # 轮询超时 / Build 失败
E_HYPIT_SYNC = "E_HYPIT_SYNC"                         # sync-local 落账失败
E_HYPIT_ARTIFACT = "E_HYPIT_ARTIFACT"                 # 产物导出/校验失败
# 任务上下文不合法（legacy 编排器 409：任务已存在但授权/项目上下文不合规）。
# 单独成一码，不再并入 E_HYPIT_SUBMIT——那会让用户去重试一个重试不好的问题。
E_HYPIT_CONTEXT = "E_HYPIT_CONTEXT"

MESSAGES = {
    E_VALIDATION: "请求参数不合法",
    E_NOT_FOUND: "对象不存在",
    E_CONFLICT: "状态冲突",
    E_UNAUTHORIZED: "缺少或无效的访问令牌",
    E_ASSET_MISSING: "素材文件不存在",
    E_ASSET_UNREADABLE: "素材无法读取",
    E_ASSET_UNSUPPORTED: "素材格式不受支持",
    E_ASSET_NO_VIDEO: "素材不含视频流",
    E_CAPABILITY_UNAVAILABLE: "当前环境缺少该能力",
    E_FFMPEG_MISSING: "未找到 ffmpeg",
    E_FFPROBE_MISSING: "未找到 ffprobe",
    E_ENGINE: "剪辑引擎执行失败",
    E_FFMPEG_FAILED: "FFmpeg 执行失败",
    E_TIMEOUT: "执行超时",
    E_CANCELLED: "任务已取消",
    E_OUTPUT_UNWRITABLE: "输出目录不可写",
    E_OUTPUT_INVALID: "输出文件校验未通过",
    E_DISK_FULL: "磁盘空间不足",
    E_INTERRUPTED: "服务重启导致任务中断，未自动恢复",
    E_INTERNAL: "内部错误",
    E_HYPIT_RUNTIME_MISSING: "Hypit 运行时缺失或不可用",
    E_HYPIT_BROWSER_ACL: "Hypit 浏览器所在目录被安全策略禁用，无法启动 Chrome",
    E_HYPIT_DISABLED: "Hypit 执行开关未开启或不是本地模式",
    E_HYPIT_DRAFT_INVALID: "Hypit 草稿校验未通过（自动修复 3 轮后仍未通过）",
    E_HYPIT_PREFLIGHT: "Hypit 预检门禁未通过",
    E_HYPIT_SUBMIT: "Hypit Build 提交失败",
    E_HYPIT_OBSERVE: "Hypit Build 执行失败或轮询超时",
    E_HYPIT_SYNC: "Hypit 本地账本同步失败",
    E_HYPIT_ARTIFACT: "Hypit 产物导出或校验失败",
    E_HYPIT_CONTEXT: "Hypit 任务上下文不合规（项目或授权与已有任务不一致）",
}
