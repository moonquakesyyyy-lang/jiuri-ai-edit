# -*- coding: utf-8 -*-
"""WebView2 离线运行时取件门禁的单元测试。

不下载 205 MB、不依赖真实签名：只钉住「怎么调 PowerShell」和「读崩了怎么报」这两件
——这两件正是让构建卡在 `Authenticode status=unknown` 的原因。

真实事故（2026-11-05，2.3.3 重建）：
  文件 sha256 与大小都对（说明包是真的官方包），验签却报 unknown。查下去是两层：
    1. Python 用 `text=True` 不指定编码 → 按 cp936 解码 PowerShell 输出，崩在读取线程，
       stdout 变空串，STATUS 读不到；
    2. 补了编码后露出真因：PS 5.1 在 PSModulePath 混进 PS7 模块目录时加载不了
       Microsoft.PowerShell.Security，Get-AuthenticodeSignature 压根不存在。
  两处都不像「签名无效」，却都以「签名无效」的样子把构建挡死。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_webview2_runtime as F  # noqa: E402


def test_sha256_of_matches_hashlib(tmp_path):
    target = tmp_path / "x.bin"
    target.write_bytes(b"abc")
    assert F.sha256_of(target) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_prefers_pwsh(monkeypatch):
    """有 pwsh 就用 pwsh：5.1 的模块自动加载在混合 PSModulePath 下不可靠。"""
    monkeypatch.setattr(F.shutil, "which",
                        lambda name: r"C:\fake\pwsh.exe" if name == "pwsh" else None)
    command, _env = F._powershell_invocation()
    assert command[0].endswith("pwsh.exe")
    assert "-NoProfile" in command and "-NonInteractive" in command


def test_fallback_to_powershell_strips_pwsh_module_dirs(monkeypatch):
    """回落 5.1 时，PS7/PS6 的模块目录必须从 PSModulePath 剔掉，否则 Security 模块加载失败。"""
    monkeypatch.setattr(F.shutil, "which",
                        lambda name: None if name == "pwsh" else r"C:\fake\powershell.exe")
    monkeypatch.setenv(
        "PSModulePath",
        r"C:\Users\X\Tools\PowerShell\7\Modules;C:\Windows\system32\WindowsPowerShell\v1.0\Modules")
    command, env = F._powershell_invocation()
    assert command[0].endswith("powershell.exe")
    assert "PowerShell\\7" not in env["PSModulePath"]
    assert "WindowsPowerShell\\v1.0\\Modules" in env["PSModulePath"]


def test_decoding_is_pinned_to_utf8(monkeypatch):
    """`text=True` 不指定编码会按 cp936 解，中文/UTF-8 字节直接崩在读取线程。"""
    captured = {}

    class _Done:
        stdout = "STATUS=Valid\nSUBJECT=CN=Microsoft Corporation, O=Microsoft Corporation"
        stderr = ""

    def _fake_run(command, **kwargs):
        captured.update(kwargs)
        return _Done()

    monkeypatch.setattr(F.subprocess, "run", _fake_run)
    ok, detail = F.signature_ok(Path("dummy.exe"))
    assert ok is True
    assert "Microsoft Corporation" in detail
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"


def test_unknown_status_carries_powershell_stderr(monkeypatch):
    """读不到 STATUS 时，必须把 PowerShell 自己的话带进错误信息，别只报 unknown。"""

    class _Done:
        stdout = ""
        stderr = ("Get-AuthenticodeSignature : The command was found in the module "
                  "Microsoft.PowerShell.Security, but the module could not be loaded.")

    monkeypatch.setattr(F.subprocess, "run", lambda *a, **kw: _Done())
    ok, detail = F.signature_ok(Path("dummy.exe"))
    assert ok is False
    assert "status=unknown" in detail
    assert "could not be loaded" in detail


def test_non_microsoft_signer_is_rejected(monkeypatch):
    """签名 Valid 但签名者不是微软 → 仍要拒（包必须来自官方）。"""

    class _Done:
        stdout = "STATUS=Valid\nSUBJECT=CN=Evil Corp, O=Evil Corp"
        stderr = ""

    monkeypatch.setattr(F.subprocess, "run", lambda *a, **kw: _Done())
    ok, detail = F.signature_ok(Path("dummy.exe"))
    assert ok is False
    assert "unexpected signer" in detail
