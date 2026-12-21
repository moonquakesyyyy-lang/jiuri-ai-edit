# -*- coding: utf-8 -*-
"""ENV-01：Hypit 本地构建验证脚本的收敛 PATH 必须包含 WindowsPowerShell。

原来的收敛 PATH 只放了 System32 和 Windows 根目录，Hypit CLI 走 PowerShell 取系统
信息时找不到 `powershell.exe`，于是验证失败被误读成产品缺陷。这里锁住修复：
1. 收敛 PATH 里有 `System32\\WindowsPowerShell\\v1.0`；
2. 只放真实存在的目录（不存在的要记录在报告里，不静默带错）；
3. 不继承宿主 PATH；
4. 系统确实没有 PowerShell 目录时，用可读的环境错误停下，而不是给出错误的产品结论。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import verify_hypit_local_build as verify  # noqa: E402


def _bundle(tmp_path: Path) -> dict:
    node = tmp_path / "bundle" / "node" / "node.exe"
    ffmpeg = tmp_path / "bundle" / "ffmpeg" / "ffmpeg.exe"
    node.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    node.write_bytes(b"")
    ffmpeg.write_bytes(b"")
    return {"node": str(node), "ffmpeg": str(ffmpeg)}


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    return work


@pytest.mark.skipif(os.name != "nt", reason="收敛 PATH 的 Windows 目录只在 Windows 上存在")
def test_converged_path_contains_windows_powershell(tmp_path):
    env = verify.build_env(_bundle(tmp_path), _work(tmp_path))
    entries = env["PATH"].split(os.pathsep)
    powershell = str(Path(env["SYSTEMROOT"]) / "System32" / "WindowsPowerShell" / "v1.0")
    assert powershell in entries, entries
    assert (Path(powershell) / "powershell.exe").is_file()
    facts = verify.path_facts(env)
    assert facts["powershell_on_path"] is True
    assert facts["inherited_host_path"] is False
    assert facts["dropped_missing"] == [], facts


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 上验证系统目录语义")
def test_bundle_dirs_come_first_and_host_path_is_not_inherited(tmp_path):
    bundle = _bundle(tmp_path)
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join(["C:\\宿主继承", "D:\\另一个宿主目录"])
    env = verify.build_env(bundle, _work(tmp_path), base=base)
    entries = env["PATH"].split(os.pathsep)
    assert entries[0] == str(Path(bundle["node"]).parent)
    assert entries[1] == str(Path(bundle["ffmpeg"]).parent)
    assert "C:\\宿主继承" not in entries
    assert "D:\\另一个宿主目录" not in entries
    assert env["PATH"] != base["PATH"]


def test_missing_system_dirs_are_dropped_and_reported(tmp_path):
    """假 Windows 根目录：只造出 System32，其它目录应被剔除并出现在报告里。"""
    fake_root = tmp_path / "fake-windows"
    (fake_root / "System32" / "WindowsPowerShell" / "v1.0").mkdir(parents=True)
    bundle = _bundle(tmp_path)
    env = verify.build_env(bundle, _work(tmp_path),
                           base={"SYSTEMROOT": str(fake_root)})
    entries = env["PATH"].split(os.pathsep)
    assert str(fake_root / "System32") in entries
    assert str(fake_root / "System32" / "WindowsPowerShell" / "v1.0") in entries
    facts = verify.path_facts(env)
    assert str(fake_root / "System32" / "Wbem") in facts["dropped_missing"], facts
    assert facts["powershell_on_path"] is False


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 上要求 PowerShell 目录存在")
def test_missing_powershell_dir_fails_with_environment_error(tmp_path):
    fake_root = tmp_path / "no-powershell"
    (fake_root / "System32").mkdir(parents=True)
    with pytest.raises(verify.VerifyError) as exc:
        verify.build_env(_bundle(tmp_path), _work(tmp_path),
                         base={"SYSTEMROOT": str(fake_root)})
    assert "PowerShell" in str(exc.value)
