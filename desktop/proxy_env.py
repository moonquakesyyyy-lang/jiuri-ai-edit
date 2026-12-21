# -*- coding: utf-8 -*-
"""归一化代理白名单里的 IPv6 写法，避免 httpx 直接拒建客户端。

背景（2026-11-07 候选包实测）：系统里若有 `NO_PROXY=localhost,...,[::1],::1`，
httpx 0.28 会把 `[::1]` 当成 host:port 解析并抛 `Invalid port: ':1]'`，
于是 openai-agents 在导入阶段就加载失败，桌面端页头只能显示「Agent 异常」。
这里只做无损改写：`[::1]` → `::1`，不改变「哪些地址直连」的语义。
"""
from __future__ import annotations

from typing import MutableMapping

PROXY_BYPASS_KEYS = ("NO_PROXY", "no_proxy")


def sanitize_no_proxy(value: str) -> str:
    """去掉白名单条目外层的方括号；空条目一并丢弃。

    httpx 只认不带方括号的 IPv6（`::1`），带方括号会走域名分支并在建 URL 时崩。
    `[::1]:8080` 这种写法 httpx 本来也不支持端口，这里只保证不再让它崩。
    """
    entries: list[str] = []
    for raw in value.split(","):
        item = raw.strip()
        if not item:
            continue
        if item.startswith("["):
            close = item.find("]")
            if close != -1:
                item = item[1:close] + item[close + 1:]
        entries.append(item)
    return ",".join(entries)


def sanitize_no_proxy_env(env: MutableMapping[str, str]) -> None:
    """就地改写传入的环境字典；没有白名单或本来就没有方括号时不动它。"""
    for key in PROXY_BYPASS_KEYS:
        value = env.get(key)
        if value and "[" in value:
            env[key] = sanitize_no_proxy(value)
