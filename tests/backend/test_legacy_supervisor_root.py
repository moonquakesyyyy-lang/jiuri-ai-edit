# -*- coding: utf-8 -*-
"""随包独立性：冻结产物不得被 JIURI_LEGACY_DIR 指到包外的旧安装。

背景：desktop/legacy_supervisor.resolve_root 里保留了一个开发期逃生口
（JIURI_LEGACY_DIR），只应在未冻结时生效。这条用例把它钉死：
  * frozen：只认 exe 目录 / _MEIPASS 下随包的 legacy，环境变量无效、包外路径被白名单挡掉；
  * 未冻结：环境变量仍生效（本地开发用），但也要能回落到仓库里的 legacy。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "backend", ROOT / "desktop"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from legacy_supervisor import LegacySupervisor  # noqa: E402


def _make_engine(root: Path) -> Path:
    """造一个只有 resolve_root 会检查的最小引擎树。"""
    (root / "app" / "src").mkdir(parents=True)
    (root / "app" / "src" / "legacy_bootstrap.py").write_text("# stub\n", encoding="utf-8")
    return root


@pytest.fixture
def frozen_layout(tmp_path, monkeypatch):
    exe_dir = tmp_path / "包 目录"
    packaged = _make_engine(exe_dir / "legacy")
    outside = _make_engine(tmp_path / "旧安装" / "legacy")
    exe = exe_dir / "九日AI剪辑.exe"
    exe_dir.mkdir(parents=True, exist_ok=True)
    exe.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe), raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    return packaged, outside, exe_dir


def test_frozen_ignores_external_override(frozen_layout, monkeypatch):
    packaged, outside, _ = frozen_layout
    monkeypatch.setenv("JIURI_LEGACY_DIR", str(outside))
    assert LegacySupervisor.resolve_root() == packaged.resolve()
    assert outside.resolve() != packaged.resolve()


def test_frozen_never_returns_a_root_outside_the_package(frozen_layout, monkeypatch):
    _packaged, outside, exe_dir = frozen_layout
    monkeypatch.setenv("JIURI_LEGACY_DIR", str(outside))
    root = LegacySupervisor.resolve_root()
    assert root is not None
    assert root.is_relative_to(exe_dir.resolve()), "冻结模式只允许包内 root"


def test_frozen_reports_missing_engine_instead_of_borrowing_one(tmp_path, monkeypatch):
    """包里没有 legacy 时，必须返回 None（上层据此报错），不能退回环境变量指向的旧安装。"""
    outside = _make_engine(tmp_path / "旧安装" / "legacy")
    exe_dir = tmp_path / "空包"
    exe_dir.mkdir()
    exe = exe_dir / "九日AI剪辑.exe"
    exe.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe), raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setenv("JIURI_LEGACY_DIR", str(outside))
    assert LegacySupervisor.resolve_root() is None


def test_meipass_candidate_is_accepted_when_it_is_inside_the_bundle(tmp_path, monkeypatch):
    meipass = tmp_path / "临时解包"
    packaged = _make_engine(meipass / "legacy")
    exe_dir = tmp_path / "包"
    exe_dir.mkdir()
    exe = exe_dir / "九日AI剪辑.exe"
    exe.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe), raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    assert LegacySupervisor.resolve_root() == packaged.resolve()


def test_unfrozen_still_honours_the_dev_override(tmp_path, monkeypatch):
    """未冻结时环境变量是本地开发用的逃生口，必须继续可用。"""
    override = _make_engine(tmp_path / "开发引擎" / "legacy")
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("JIURI_LEGACY_DIR", str(override))
    assert LegacySupervisor.resolve_root() == override.resolve()
