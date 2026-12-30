# -*- coding: utf-8 -*-
"""真实 Electron ISS 的微型编译门禁（FIX-02）。

纪律：
* 编译的是**产品源脚本** packaging/installer-electron.iss，不是它的改写副本；
* 宏参数必须传齐（AppVersion / BuildId / PayloadRoot / OutputDir），缺一即编译失败；
* 载荷是惰性字节（node.exe / payload.bin 都不执行），因此这里只证明「语法与引用成立」，
  不能当作产品安装包编译成功，更不能当作安装成功；
* 反向用例：在隔离副本里塞回嵌套花括号注释，门禁必须报错——避免再出现
  「静态字符串检查全绿、真实编译失败」。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ELECTRON_ISS = ROOT / "packaging" / "installer-electron.iss"
PAYLOAD_CJS = ROOT / "packaging" / "extras" / "installer-payload.cjs"

INERT = b"INERT SYNTAX FIXTURE - NOT AN APPLICATION\n"


def _find_iscc() -> Path:
    """显式查找用户级/机器级 Inno Setup 6，不依赖 PATH，也不改全局环境。"""
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base) / "Inno Setup 6" / "ISCC.exe")
    explicit = os.environ.get("JIURI_TEST_ISCC", "")
    if explicit:
        candidates.insert(0, Path(explicit))
    for path in candidates:
        if path.is_file():
            return path
    pytest.skip("本机没有找到 Inno Setup 6 编译器（ISCC.exe）")


def _inert_payload(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in ("payload.bin", "payload-manifest.json", "node.exe"):
        (root / name).write_bytes(INERT)
    return root


def _compile(iss: Path, payload: Path, out: Path, build_id: str) -> subprocess.CompletedProcess:
    args = [
        str(_find_iscc()), str(iss),
        "/DAppVersion=0.0.0",
        "/DBuildId=" + build_id,
        "/DPayloadRoot=" + str(payload),
        "/DOutputDir=" + str(out),
        "/F" + build_id,
    ]
    return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=180)


def test_actual_electron_iss_compiles_with_inert_inputs(tmp_path):
    """产品源脚本 + 齐全宏 + 惰性载荷：必须 exit 0。"""
    assert ELECTRON_ISS.is_file(), ELECTRON_ISS
    assert PAYLOAD_CJS.is_file(), PAYLOAD_CJS     # [Files] 里引用的相对路径
    payload = _inert_payload(tmp_path / "payload")
    out = tmp_path / "out"
    out.mkdir()

    compiled = _compile(ELECTRON_ISS, payload, out, "SYNTAX-FIXTURE-DO-NOT-INSTALL")

    output = compiled.stdout + compiled.stderr
    assert compiled.returncode == 0, output[-4000:]
    produced = list(out.glob("*.exe"))
    assert produced, output[-2000:]
    assert produced[0].stat().st_size > 0


def test_gate_rejects_missing_macros(tmp_path):
    """缺宏必须预处理期失败：门禁不是只看退出码的摆设。

    脚本里 AppVersion / PayloadRoot / OutputDir 是硬性宏（缺一 #error），
    BuildId 有 "unknown" 兜底；这里故意漏掉 PayloadRoot。
    """
    out = tmp_path / "out"
    out.mkdir()
    args = [
        str(_find_iscc()), str(ELECTRON_ISS),
        "/DAppVersion=0.0.0",
        "/DOutputDir=" + str(out),
    ]
    compiled = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=180)
    assert compiled.returncode != 0
    assert "PayloadRoot" in (compiled.stdout + compiled.stderr)


def test_gate_detects_nested_brace_comment(tmp_path):
    """回归 FIX-02：花括号注释里再出现花括号，真实编译必须报错。

    旧的静态字符串检查对这类 Pascal 语法错误完全不敏感；本用例把门禁本身也验一遍。
    """
    work = tmp_path / "copy"
    (work / "packaging" / "extras").mkdir(parents=True)
    shutil.copy2(PAYLOAD_CJS, work / "packaging" / "extras" / "installer-payload.cjs")
    shutil.copy2(ROOT / "packaging" / "ChineseSimplified.isl",
                 work / "packaging" / "ChineseSimplified.isl")
    broken = work / "packaging" / "installer-electron.iss"
    text = ELECTRON_ISS.read_text(encoding="utf-8")
    marker = "  TempRoot: String;"
    assert marker in text, "安装脚本结构变了，重新对齐本用例的注入点"
    # 注入一段带嵌套花括号的注释：内层右花括号会提前结束注释。
    broken.write_text(
        text.replace(
            "begin\n  Result := '';",
            "begin\n  { 注释里出现 {tmp} 会提前结束注释 }\n  Result := '';", 1),
        encoding="utf-8")

    payload = _inert_payload(tmp_path / "payload")
    out = tmp_path / "out"
    out.mkdir()
    compiled = _compile(broken, payload, out, "NESTED-BRACE-MUST-FAIL")

    assert compiled.returncode != 0, "嵌套花括号注释竟然编译通过了，门禁失效"
    assert "Syntax error" in (compiled.stdout + compiled.stderr)
