# -*- coding: utf-8 -*-
"""R5 载荷清理与路径预算的纯函数测试（不碰 3.4 GB 真实载荷）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_electron_installer_payload as payload  # noqa: E402


def test_should_skip_only_exact_prefixes():
    # 顶层运行期残留：排除
    assert payload.should_skip(Path("data/a.json"))
    assert payload.should_skip(Path("logs/shell.log"))
    assert payload.should_skip(Path("launch.log"))
    assert payload.should_skip(Path("启动.bat"))
    assert payload.should_skip(Path("portable.flag"))
    # legacy 自己的运行期目录：排除
    assert payload.should_skip(Path("resources/backend/legacy/data/x.db"))
    assert payload.should_skip(Path("resources/backend/legacy/logs/a.log"))
    assert payload.should_skip(Path("resources/backend/legacy/.legacy-verify/data/x"))
    # 包内同名目录：必须保留（按任意层同名排除会静默丢文件）
    assert not payload.should_skip(Path("resources/backend/legacy/vendor/pkg/data/model.bin"))
    assert not payload.should_skip(Path("resources/backend/legacy/vendor/pkg/logs/readme.txt"))
    # 正常产物：保留
    assert not payload.should_skip(Path("九日AI剪辑.exe"))
    assert not payload.should_skip(Path("resources/app.asar"))
    assert not payload.should_skip(Path("resources/backend/legacy/runtime/python/python.exe"))


def test_should_skip_non_runtime_sources():
    # 类型声明 / 源码映射 / TS 源：不被 require 加载，且是 legacy 最长路径的制造者
    assert payload.should_skip(Path("a/b/generated/webdriver-bidi.d.ts"))
    assert payload.should_skip(Path("a/b/generated/webdriver-bidi.js.map"))
    assert payload.should_skip(Path("a/b/src/index.ts"))
    # 运行期 JS 必须保留
    assert not payload.should_skip(Path("a/b/generated/webdriver-bidi.js"))
    assert not payload.should_skip(Path("a/b/index.mjs"))
    assert not payload.should_skip(Path("a/b/index.cjs"))


def test_hypit_runtime_typescript_survives_copy_and_reuse_prune(tmp_path):
    relative = Path("resources/backend/legacy/vendor/hypit/packages/cli/src/index.ts")
    assert not payload.should_skip(relative)
    assert payload.should_skip(relative.with_name("index.d.ts"))
    file = tmp_path / relative
    file.parent.mkdir(parents=True)
    file.write_text("export const runtime = true", encoding="utf-8")
    declaration = file.with_name("index.d.ts")
    declaration.write_text("declare const runtime: boolean", encoding="utf-8")
    payload.prune_excluded(tmp_path)
    assert file.is_file()
    assert not declaration.exists()


@pytest.mark.parametrize('relative', [
    'resources/backend/legacy/vendor/hypit/node_modules/@hypit/video/src/index.ts',
    'resources/backend/legacy/vendor/hypit/node_modules/.pnpm/node_modules/@hypit/media/src/index.ts',
])
def test_materialized_hypit_workspace_typescript_survives_prune(tmp_path, relative):
    rel = Path(relative)
    assert not payload.should_skip(rel)
    file = tmp_path / rel
    file.parent.mkdir(parents=True)
    file.write_text('export const runtime = true', encoding='utf-8')
    declaration = file.with_name('index.d.ts')
    declaration.write_text('declare const runtime: boolean', encoding='utf-8')
    payload.prune_excluded(tmp_path)
    assert file.is_file() and not declaration.exists()
    assert payload.should_skip(Path('other/node_modules/@hypit/video/src/index.ts'))


def test_utf16_len_counts_chinese_as_one_unit():
    assert payload.utf16_len("abc") == 3
    assert payload.utf16_len("九日AI剪辑") == 6
    # 非 BMP 字符在 UTF-16 里占 2 个单元
    assert payload.utf16_len("😀") == 2


def test_long_path_prefixes_absolute_windows_path(tmp_path):
    text = payload.long_path(tmp_path / "a.txt")
    assert text.startswith("\\\\?\\")
    assert "\\a.txt" in text


def test_installed_length_uses_utf16_units():
    root = r"C:\Program Files\九日AI剪辑"
    # 安装根 26 单元 + 反斜杠 + 相对路径
    assert payload.installed_length(root, "a.txt") == payload.utf16_len(root) + 1 + 5
    assert payload.installed_length(root, "a/b.txt") == payload.utf16_len(root) + 1 + 7


def test_installed_length_flags_overlong_relative_path():
    root = r"C:\Program Files\九日AI剪辑"
    deep = "/".join(["d" * 60] * 4) + "/leaf.txt"
    length = payload.installed_length(root, deep)
    assert length > payload.FILE_PATH_LIMIT
    assert length - payload.FILE_PATH_LIMIT == payload.installed_length(root, deep) - 259


def test_measure_budget_reports_worst_entries(tmp_path):
    root = tmp_path / "payload"
    (root / "resources").mkdir(parents=True)
    (root / "resources" / "app.asar").write_text("x", encoding="utf-8")
    (root / "resources" / "backend").mkdir()
    (root / "resources" / "backend" / "jiuri-backend.exe").write_text("x", encoding="utf-8")

    budget = payload.measure_budget(root, install_root=r"C:\Program Files\九日AI剪辑")
    assert budget["withinBudget"] is True
    assert budget["worstFiles"][0]["rel"] == "resources/backend/jiuri-backend.exe"
    assert budget["fileHeadroom"] == payload.FILE_PATH_LIMIT - budget["maxFilePath"]


def test_build_manifest_hashes_every_file(tmp_path):
    root = tmp_path / "payload"
    (root / "sub").mkdir(parents=True)
    (root / "a.bin").write_bytes(b"abc")
    (root / "sub" / "b.bin").write_bytes(b"de")
    budget = payload.measure_budget(root, install_root=r"C:\x")
    manifest = payload.build_manifest(root, "run-1", budget, {"files": 2})
    assert manifest["schema"] == payload.SCHEMA
    assert manifest["fileCount"] == 2
    assert manifest["totalBytes"] == 5
    assert set(manifest["files"]) == {"a.bin", "sub/b.bin"}
    assert manifest["files"]["a.bin"]["sha256"] == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


def test_bin_reuse_requires_source_hashes_and_actual_bin_bytes(tmp_path):
    root=tmp_path/'payload';root.mkdir()
    source=root/'a';source.write_bytes(b'old')
    first=payload.build_bin_payload(root,tmp_path)
    assert payload.build_bin_payload(root,tmp_path,reuse=True).get('reused') is True
    # 同长度原位改写源文件，旧bin不能被伪称新包。
    source.write_bytes(b'new')
    assert payload.build_bin_payload(root,tmp_path,reuse=True).get('reused') is not True
    assert (tmp_path/'payload.bin').read_bytes()==b'new'
    # 源文件没变但bin损坏，仍必须重建。
    (tmp_path/'payload.bin').write_bytes(b'bad')
    assert payload.build_bin_payload(root,tmp_path,reuse=True).get('reused') is not True
    assert (tmp_path/'payload.bin').read_bytes()==b'new'


@pytest.mark.parametrize("rel", ["data", "logs", ".launcher-build"])
def test_top_level_runtime_dirs_are_skipped(rel):
    assert payload.should_skip(Path(rel) / "x")
