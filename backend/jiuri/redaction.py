# -*- coding: utf-8 -*-
"""敏感信息脱敏：**落库之前**统一处理（FIX-08）。

为什么要独立一层：凭据可能出现在任何自由文本里——模型异常、提交异常、工具异常、
上游服务返回体。只在界面上遮挡或导出时替换是不够的，因为原文已经进了数据库和日志。

规矩：
* 结构化允许列表优先：错误码、异常类型、阶段、关联 ID 原样保留，便于定位；
* 自由文本只输出受控摘要（脱敏 + 截断）；
* 已知密钥按**完整值**替换（配置里的 api_key、网关 token），并用通用模式兜底；
* 不在这里写任何密钥日志或缓存：本模块只做替换，不记录入参。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

MASK = "***"

#: 键名命中即整体遮蔽（大小写不敏感、下划线/连字符等价）。
_SECRET_KEY_HINTS = (
    "authorization", "api_key", "apikey", "api-key", "access_key", "accesskey",
    "secret", "token", "password", "passwd", "pwd", "cookie", "credential",
    "private_key", "privatekey", "refresh_token", "session_key", "client_secret",
    "bearer", "set-cookie",
)

#: 出现在文本里的凭据模式。
#: Authorization 头保留**认证方案**（Bearer/Basic…），只遮后面的值：
#: 连方案一起遮掉会看不出这是哪类凭据，反而不利于定位。
_AUTH_SCHEME = r"(Bearer|Basic|Token|Digest|JWT|Bot)"

_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer xxx / 裸 Bearer xxx
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]{6,}"), r"\1 " + MASK),
    # 厂商风格的长密钥
    (re.compile(r"\b(?:sk|pk|rk|ak|ghp|glpat|xoxb)-[A-Za-z0-9_\-]{8,}"), MASK),
    # key=value / "key": "value" / key: value
    (re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?key|client[_-]?secret|secret|token|password|passwd|pwd)"
        r"(\s*[:=]\s*)([\"']?)([^\s\"',;&}\)\]]{3,})"),
     lambda m: m.group(1) + m.group(2) + m.group(3) + MASK),
    # URL 查询参数
    (re.compile(r"(?i)([?&](?:api_key|apikey|key|token|access_token|secret|password|sig|signature)=)"
                r"([^&\s#]+)"), lambda m: m.group(1) + MASK),
    # 头部原样行（保留认证方案）
    (re.compile(r"(?i)\b(authorization\s*:\s*)(" + _AUTH_SCHEME + r"\s+)?([^\r\n]+)"),
     lambda m: m.group(1) + (m.group(2) + " " if m.group(2) else "") + MASK),
)


def _key_is_secret(key: Any) -> bool:
    text = str(key or "").strip().lower().replace("-", "_")
    if not text:
        return False
    for hint in _SECRET_KEY_HINTS:
        if text == hint or text.endswith("_" + hint) or text.startswith(hint + "_"):
            return True
        if "_" not in hint and hint in text:
            return True
    return False


def redact_text(value: str, secrets: Iterable[str] = ()) -> str:
    """把自由文本里的凭据替换掉，保留可定位的上下文。"""
    text = str(value or "")
    if not text:
        return ""
    for secret in secrets:
        token = str(secret or "")
        if len(token) >= 6 and token in text:
            text = text.replace(token, MASK)
    for pattern, repl in _TEXT_PATTERNS:
        try:
            text = pattern.sub(repl, text)
        except re.error:  # 防御：模式坏了也不能让脱敏本身炸掉业务
            continue
    return text


def redact(value: Any, secrets: Iterable[str] = (), depth: int = 0) -> Any:
    """递归脱敏：字典按键名判定，序列逐项处理，字符串走模式替换。"""
    if depth > 12:
        return MASK
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            out[key] = MASK if _key_is_secret(key) else redact(item, secrets, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item, secrets, depth + 1) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value


def error_summary(exc: BaseException, *, code: str = "", stage: str = "",
                  refs: dict | None = None, max_chars: int = 500,
                  secrets: Iterable[str] = ()) -> dict:
    """异常 → 可持久化的受控摘要。

    允许列表：错误码、异常类型、阶段、关联 ID。自由文本（异常原文）只留脱敏片段。
    """
    raw = str(exc or "").strip()
    message = redact_text(raw, secrets)[:max_chars]
    summary: dict[str, Any] = {
        "code": code or "E_INTERNAL",
        "type": type(exc).__name__ if exc is not None else "",
        "stage": stage or "",
        "message": message,
    }
    if refs:
        summary["refs"] = redact(refs, secrets)
    return summary


def collect_known_secrets(*sources: Any) -> list[str]:
    """从配置/网关对象里收集**完整密钥值**，供精确替换。

    只读取，不打印、不落盘。取不到就返回空列表，不影响脱敏主流程。
    """
    found: list[str] = []

    def take(value: Any) -> None:
        text = str(value or "").strip()
        if len(text) >= 6 and text not in found:
            found.append(text)

    for source in sources:
        if source is None:
            continue
        if isinstance(source, str):
            # 直接传进来的密钥值（会话令牌等）
            take(source)
            continue
        data = source
        if hasattr(source, "get") and not isinstance(source, dict):
            try:
                data = source.get("llm") or {}
            except Exception:  # noqa: BLE001 - 配置读取失败不该阻断
                data = {}
        if isinstance(source, dict):
            data = source.get("llm") or source
        if isinstance(data, dict):
            take(data.get("api_key"))
            take(data.get("token"))
        take(getattr(source, "token", ""))
    return found
