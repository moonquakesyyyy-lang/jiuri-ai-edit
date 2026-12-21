# -*- coding: utf-8 -*-
"""NO_PROXY 里的 `[::1]` 会让 httpx 拒建客户端（Agent SDK 连带加载失败）。

实测路径：候选包里原引擎 `/api/agent/runtime/status` 报
`error=openai-agents SDK 加载失败：Invalid port: ':1]'`。
这里钉住两件事：归一化只改方括号写法；归一化后 httpx 能正常建客户端。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "backend", ROOT / "desktop"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from proxy_env import sanitize_no_proxy, sanitize_no_proxy_env  # noqa: E402


def test_strips_ipv6_brackets_and_blank_entries():
    assert sanitize_no_proxy("localhost, [::1] ,,::1") == "localhost,::1,::1"


def test_strips_brackets_even_with_trailing_port():
    assert sanitize_no_proxy("[::1]:8080,localhost") == "::1:8080,localhost"


def test_leaves_plain_entries_untouched():
    value = "localhost,.localhost,127.0.0.1,127.0.0.0/8,*.internal"
    assert sanitize_no_proxy(value) == value


def test_env_sanitize_only_touches_bypass_keys():
    env = {
        "NO_PROXY": "[::1],localhost",
        "no_proxy": "[::1]",
        "HTTP_PROXY": "http://user:pass@[::1]:7890",
        "PATH": "/usr/bin",
    }
    sanitize_no_proxy_env(env)
    assert env["NO_PROXY"] == "::1,localhost"
    assert env["no_proxy"] == "::1"
    assert env["HTTP_PROXY"] == "http://user:pass@[::1]:7890"
    assert env["PATH"] == "/usr/bin"


def test_env_without_brackets_is_not_rewritten():
    env = {"NO_PROXY": "localhost,127.0.0.1"}
    sanitize_no_proxy_env(env)
    assert env == {"NO_PROXY": "localhost,127.0.0.1"}


def test_httpx_accepts_sanitized_value(monkeypatch):
    httpx = pytest.importorskip("httpx")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,[::1],::1")
    monkeypatch.delenv("ALL_PROXY", raising=False)

    with pytest.raises(Exception) as broken:
        client = httpx.Client()
        client.close()
    assert "Invalid port" in str(broken.value)

    monkeypatch.setenv("NO_PROXY", sanitize_no_proxy(os.environ["NO_PROXY"]))
    client = httpx.Client()
    client.close()


def test_httpx_accepts_ipv6_with_port_after_sanitize(monkeypatch):
    httpx = pytest.importorskip("httpx")
    monkeypatch.setenv("NO_PROXY", "[::1]:8080")
    monkeypatch.delenv("ALL_PROXY", raising=False)

    with pytest.raises(Exception):
        client = httpx.Client()
        client.close()

    monkeypatch.setenv("NO_PROXY", sanitize_no_proxy(os.environ["NO_PROXY"]))
    client = httpx.Client()
    client.close()
