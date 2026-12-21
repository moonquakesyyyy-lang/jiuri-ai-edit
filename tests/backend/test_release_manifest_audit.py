# -*- coding: utf-8 -*-
"""只读审计器的小型真 ZIP / 真清单夹具测试。

原则：全部数据由 tmp_path 合成，不读真实 3GB 交付物，不联网，不启动应用。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import warnings
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "audit_release_manifest", ROOT / "scripts" / "audit_release_manifest.py"
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

BASE_FILES = {
    "README-首次运行.txt": "中文说明".encode("utf-8"),
    "legacy/config.ini": b"default\n",
    "legacy/runtime/python/python.exe": b"py",
    "zero.bin": b"",
    "九日AI剪辑.exe": b"MZ fake exe",
}
BASE_DIRS = ["legacy", "legacy/runtime", "legacy/runtime/python", "empty-dir"]


# ---------------------------------------------------------------- 夹具


def build(
    tmp_path: Path,
    files: dict[str, bytes],
    dirs: list[str] | None = None,
    extra_files: dict[str, bytes] | None = None,
    zip_overrides: dict[str, bytes] | None = None,
    zip_omit: set[str] | None = None,
    zip_omit_dirs: set[str] | None = None,
    manifest_edit=None,
    payload_edit=None,
    order: list[str] | None = None,
):
    """按 build_installer_payload.py 的真实格式生成 payload.bin + 清单 + ZIP。

    order 用于模拟 os.walk 的遍历顺序（真实清单不是全局按路径排序的）。
    """
    dirs = list(dirs or [])
    order = list(order) if order else sorted(files)
    blob = bytearray()
    entries = []
    for name in order:
        data = files[name]
        entries.append(
            {
                "path": name,
                "offset": len(blob),
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        blob.extend(data)

    payload_path = tmp_path / "payload.bin"
    payload_path.write_bytes(bytes(blob))
    if payload_edit is not None:
        payload_edit(payload_path)

    manifest = {
        "format": "jiuri-payload-v1",
        "standalone": True,
        "files": entries,
        "directories": dirs,
        "fileCount": len(entries),
        "totalBytes": len(blob),
    }
    if manifest_edit is not None:
        manifest_edit(manifest)
    manifest_path = tmp_path / "payload-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    zip_path = tmp_path / "release.zip"
    overrides = zip_overrides or {}
    omit = zip_omit or set()
    omit_dirs = zip_omit_dirs or set()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in dirs:
            if name not in omit_dirs:
                zf.writestr(zipfile.ZipInfo(name + "/"), b"")
        for name in order:
            if name in omit:
                continue
            zf.writestr(name, overrides.get(name, files[name]))
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return manifest_path, zip_path, payload_path


def _zip_raw(path: Path, entries: list[tuple[str, bytes]]) -> None:
    with warnings.catch_warnings():  # 故意写重复条目，屏蔽 zipfile 的 Duplicate name 警告
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries:
                zf.writestr(name, data)


def _make_tree(
    tmp_path: Path,
    files: dict[str, bytes],
    extra: dict[str, bytes] | None = None,
    omit: set[str] | None = None,
    override: dict[str, bytes] | None = None,
    name: str = "tree",
    dirs: list[str] | None = None,
) -> Path:
    root = tmp_path / name
    root.mkdir()
    for rel in dirs or []:
        (root / rel).mkdir(parents=True, exist_ok=True)
    for path, data in files.items():
        if path in (omit or set()):
            continue
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((override or {}).get(path, data))
    for path, data in (extra or {}).items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def _try_link(target: Path, link: Path, directory: bool = True) -> bool:
    """尽量创建链接；Windows 普通账户无 symlink 权限时退化成 junction。"""
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link, target_is_directory=directory)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name != "nt" or not directory or not hasattr(os.path, "isjunction"):
        return False
    # junction 不需要管理员权限，仍能覆盖 _is_junction 拒绝分支。
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return done.returncode == 0 and os.path.isjunction(link)


def invoke(tmp_path: Path, *args: str):
    out = tmp_path / "audit.json"
    code = audit.main([*args, "--output", str(out)])
    report = json.loads(out.read_text(encoding="utf-8"))
    return code, report


# ---------------------------------------------------------------- 正常路径


def test_clean_release_passes(tmp_path):
    manifest, zip_path, payload = build(
        tmp_path, BASE_FILES, BASE_DIRS, extra_files={"portable.flag": b"portable"}
    )
    tree = _make_tree(
        tmp_path, BASE_FILES, extra={"portable.flag": b"portable"}, dirs=BASE_DIRS
    )
    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
        "--tree", str(tree),
        "--allow-extra", "portable.flag",
    )
    assert code == 0, report
    assert report["ok"] is True
    assert set(report["modes"]) == {"manifest", "zip", "payload", "tree"}
    assert report["modes"]["zip"]["file_count"] == len(BASE_FILES) + 1
    assert report["modes"]["zip"]["total_bytes"] == sum(len(v) for v in BASE_FILES.values()) + 8
    assert report["modes"]["zip"]["allowed_extras"] == ["portable.flag"]
    assert report["modes"]["payload"]["files_checked"] == len(BASE_FILES)
    assert report["modes"]["tree"]["allowed_extras"] == ["portable.flag"]
    assert report["inputs"]["manifest"] == os.path.abspath(str(manifest))
    assert report["evidence"]["manifest"]["sha256"] == hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()
    assert report["evidence"]["zip"]["sha256"] == hashlib.sha256(zip_path.read_bytes()).hexdigest()


def test_unexpected_extra_requires_explicit_allow(tmp_path):
    manifest, zip_path, _ = build(
        tmp_path, BASE_FILES, BASE_DIRS, extra_files={"portable.flag": b"portable"}
    )
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["ok"] is False
    assert report["modes"]["zip"]["ok"] is False
    assert report["modes"]["zip"]["unexpected"]["count"] == 1
    assert report["modes"]["zip"]["unexpected"]["samples"] == ["portable.flag"]
    assert report["modes"]["zip"]["allowed_extras"] == []


def test_directory_entry_derivable_from_children(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS, zip_omit_dirs={"legacy"})
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 0, report
    assert report["modes"]["zip"]["missing_directories"]["count"] == 0


def test_missing_empty_directory_is_reported(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS, zip_omit_dirs={"empty-dir"})
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["modes"]["zip"]["missing_directories"]["count"] == 1
    assert report["modes"]["zip"]["missing_directories"]["samples"] == ["empty-dir"]


# ---------------------------------------------------------------- ZIP 内容


def test_zip_missing_and_same_length_mismatch(tmp_path):
    manifest, zip_path, _ = build(
        tmp_path,
        BASE_FILES,
        BASE_DIRS,
        zip_overrides={"legacy/config.ini": b"Default\n"},
        zip_omit={"zero.bin"},
    )
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    zip_mode = report["modes"]["zip"]
    assert zip_mode["ok"] is False
    assert zip_mode["missing"]["count"] == 1
    assert zip_mode["missing"]["samples"] == ["zero.bin"]
    assert zip_mode["mismatch"]["count"] == 1
    assert "legacy/config.ini" in zip_mode["mismatch"]["samples"][0]


def test_zip_duplicate_and_casefold_entries_fail(tmp_path):
    manifest, zip_path, _ = build(tmp_path, {"a.txt": b"a", "b.txt": b"b"})
    _zip_raw(
        zip_path,
        [("a.txt", b"a"), ("a.txt", b"a2"), ("B.txt", b"b"), ("b.txt", b"b")],
    )
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    zip_mode = report["modes"]["zip"]
    assert zip_mode["ok"] is False
    assert zip_mode["duplicate_entries"]["count"] >= 2


def test_zip_illegal_paths_fail(tmp_path):
    manifest, zip_path, _ = build(tmp_path, {"keep.txt": b"k"})
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("keep.txt", b"k")
        zf.writestr("../escape.txt", b"x")
        zf.writestr("/abs.txt", b"x")
        zf.writestr("C:evil.txt", b"x")
        # ZipInfo 构造时会把 os.sep 归一成 '/'，所以这里构造后再写回反斜线名。
        info = zipfile.ZipInfo("dir_sub.txt")
        info.filename = "dir\\sub.txt"
        zf.writestr(info, b"x")
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["modes"]["zip"]["invalid_entries"]["count"] == 4
    assert report["modes"]["zip"]["ok"] is False


def test_zip_symlink_entry_fails(tmp_path):
    manifest, zip_path, _ = build(tmp_path, {"keep.txt": b"k"})
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("keep.txt", b"k")
        info = zipfile.ZipInfo("link-to-passwd")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "target")
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["modes"]["zip"]["linked_entries"]["count"] == 1
    assert report["modes"]["zip"]["ok"] is False


# ---------------------------------------------------------------- 清单结构


def test_manifest_bad_counts_and_offset_gap(tmp_path):
    def edit(manifest):
        manifest["fileCount"] += 1
        manifest["totalBytes"] += 7
        manifest["files"][-1]["offset"] += 5

    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS, manifest_edit=edit)
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    manifest_mode = report["modes"]["manifest"]
    assert manifest_mode["ok"] is False
    assert manifest_mode["offset_errors"]["count"] >= 1
    assert manifest_mode["errors"]["count"] >= 2  # fileCount + totalBytes
    assert report["modes"]["zip"]["ok"] is True  # ZIP 自身仍然一致
    assert report["ok"] is False


def test_manifest_invalid_sha_is_not_green(tmp_path):
    def edit(manifest):
        manifest["files"][0]["sha256"] = "0" * 63
        del manifest["files"][1]["sha256"]

    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS, manifest_edit=edit)
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["modes"]["manifest"]["invalid_sha256"]["count"] == 2
    assert report["modes"]["manifest"]["ok"] is False


def test_manifest_traversal_duplicate_and_casefold(tmp_path):
    def edit(manifest):
        manifest["files"][0]["path"] = "../escape.bin"
        manifest["files"][2]["path"] = "LEGACY/CONFIG.INI"
        manifest["files"].append(dict(manifest["files"][1]))

    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS, manifest_edit=edit)
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    manifest_mode = report["modes"]["manifest"]
    assert manifest_mode["ok"] is False
    assert manifest_mode["invalid_paths"]["count"] == 1
    assert manifest_mode["casefold_conflicts"]["count"] == 1
    assert manifest_mode["duplicate_paths"]["count"] == 1


def test_zero_byte_file_at_cross_directory_seam_is_contiguous(tmp_path):
    """真实清单是 os.walk 顺序：零字节文件与相邻目录首文件共享 offset。

    按路径全局排序会把两者顺序颠倒，早先的实现因此在真实数据上误报 44 条重叠。
    """
    files = {"z/first.bin": b"12", "a/zero.bin": b"", "a/later.bin": b"x"}
    manifest, zip_path, _ = build(
        tmp_path, files, order=["z/first.bin", "a/zero.bin", "a/later.bin"]
    )
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 0, report
    assert report["modes"]["manifest"]["offset_errors"]["count"] == 0
    assert report["modes"]["manifest"]["ok"] is True


def test_invalid_allow_extra_glob_is_rejected(tmp_path):
    manifest, zip_path, _ = build(
        tmp_path, BASE_FILES, BASE_DIRS, extra_files={"portable.flag": b"p"}
    )
    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--allow-extra", "*.flag",
    )
    assert code == 1
    assert report["ok"] is False
    assert report["modes"] == {}
    assert report["errors"]


# ---------------------------------------------------------------- 源树漂移


def test_tree_drift_does_not_hide_zip_or_payload(tmp_path):
    manifest, zip_path, payload = build(
        tmp_path, BASE_FILES, BASE_DIRS, extra_files={"portable.flag": b"p"}
    )
    tree = _make_tree(
        tmp_path,
        BASE_FILES,
        extra={"portable.flag": b"p", "stray.txt": b"new"},
        omit={"zero.bin"},
        override={"legacy/config.ini": b"DEFAULT\n"},
        dirs=BASE_DIRS,
    )
    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
        "--tree", str(tree),
        "--allow-extra", "portable.flag",
    )
    assert code == 1
    assert report["ok"] is False
    assert report["modes"]["zip"]["ok"] is True
    assert report["modes"]["payload"]["ok"] is True
    tree_mode = report["modes"]["tree"]
    assert tree_mode["ok"] is False
    assert tree_mode["missing"]["count"] == 1 and tree_mode["missing"]["samples"] == ["zero.bin"]
    assert tree_mode["mismatch"]["count"] == 1
    assert tree_mode["unexpected"]["count"] == 1
    assert tree_mode["unexpected"]["samples"] == ["stray.txt"]


# ---------------------------------------------------------------- payload


def test_payload_same_length_bitflip_detected(tmp_path):
    def flip(path):
        data = bytearray(path.read_bytes())
        data[0] ^= 0xFF
        path.write_bytes(bytes(data))

    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS, payload_edit=flip)
    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
    )
    assert code == 1
    payload_mode = report["modes"]["payload"]
    assert payload_mode["length_ok"] is True
    assert payload_mode["ok"] is False
    assert payload_mode["segment_sha_mismatch"]["count"] == 1
    assert report["modes"]["zip"]["ok"] is True


def test_payload_truncation_detected(tmp_path):
    def truncate(path):
        data = path.read_bytes()
        path.write_bytes(data[:-1])

    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS, payload_edit=truncate)
    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
    )
    assert code == 1
    payload_mode = report["modes"]["payload"]
    assert payload_mode["length_ok"] is False
    assert payload_mode["ok"] is False
    assert payload_mode["errors"]["count"] >= 1
    assert report["modes"]["zip"]["ok"] is True


def test_long_path_helper_prefixes_windows_paths():
    if os.name != "nt":
        pytest.skip("仅 Windows 需要 \\\\?\\ 前缀")
    assert audit._long("D:\\a\\b") == r"\\?\D:\a\b"
    assert audit._long(r"\\server\share\x") == r"\\?\UNC\server\share\x"
    assert audit._long(r"\\?\D:\a") == r"\\?\D:\a"


# ---------------------------------------------------------------- 坏输入仍出报告


def test_truncated_zip_still_writes_failure_report(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    raw = zip_path.read_bytes()
    zip_path.write_bytes(raw[: len(raw) // 2])
    code, report = invoke(tmp_path, "--manifest", str(manifest), "--zip", str(zip_path))
    assert code == 1
    assert report["ok"] is False
    assert report["modes"]["zip"]["ok"] is False
    assert report["modes"]["zip"]["errors"]["count"] >= 1


def test_output_cannot_overwrite_manifest(tmp_path):
    manifest, zip_path, _ = build(tmp_path, {"a.txt": b"a"})
    before = manifest.read_bytes()
    code = audit.main(
        ["--manifest", str(manifest), "--zip", str(zip_path), "--output", str(manifest)]
    )
    assert code == 1
    assert manifest.read_bytes() == before


def test_missing_manifest_writes_failure_report(tmp_path):
    _, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    code, report = invoke(
        tmp_path,
        "--manifest", str(tmp_path / "does-not-exist.json"),
        "--zip", str(zip_path),
    )
    assert code == 1
    assert report["ok"] is False
    assert report["modes"]["manifest"]["ok"] is False
    assert report["errors"]
    assert report["skipped"]["zip"] == "清单不可用"


# ---------------------------------------------------------------- 树：链接不再被放过


def test_tree_skipped_link_fails_without_reading_outside(tmp_path):
    """skipped_links 必须进入最终判定；外部目录的内容一个字节都不读。"""
    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS)
    tree = _make_tree(tmp_path, BASE_FILES, dirs=BASE_DIRS)
    outside = tmp_path / "outside"
    (outside / "deep").mkdir(parents=True)
    (outside / "secret.txt").write_bytes(b"never-read")
    (outside / "deep" / "more.txt").write_bytes(b"also-never-read")
    if not _try_link(outside, tree / "outside-link"):
        pytest.skip("该平台/账户不允许创建符号链接")

    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
        "--tree", str(tree),
    )
    assert code == 1
    assert report["ok"] is False
    tree_mode = report["modes"]["tree"]
    assert tree_mode["ok"] is False
    assert tree_mode["skipped_links"]["count"] == 1
    assert tree_mode["skipped_links"]["samples"] == ["outside-link"]
    # 外部内容既没被计入，也没被当成 unexpected / missing：根本没走进去。
    assert tree_mode["file_count"] == len(BASE_FILES)
    assert tree_mode["total_bytes"] == sum(len(v) for v in BASE_FILES.values())
    assert tree_mode["unexpected"]["count"] == 0
    assert tree_mode["missing"]["count"] == 0
    assert "secret.txt" not in json.dumps(tree_mode)
    # 只有树这一项被链接拖红，ZIP / payload 仍各自独立通过。
    assert report["modes"]["zip"]["ok"] is True
    assert report["modes"]["payload"]["ok"] is True


def test_tree_root_symlink_fails_and_is_not_traversed(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    real = _make_tree(tmp_path, BASE_FILES, dirs=BASE_DIRS, name="real-tree")
    link_root = tmp_path / "tree-link"
    if not _try_link(real, link_root):
        pytest.skip("该平台/账户不允许创建符号链接")

    code, report = invoke(
        tmp_path, "--manifest", str(manifest), "--zip", str(zip_path), "--tree", str(link_root)
    )
    assert code == 1
    tree_mode = report["modes"]["tree"]
    assert tree_mode["ok"] is False
    assert tree_mode["file_count"] == 0
    assert tree_mode["errors"]["count"] == 1
    assert "符号链接" in tree_mode["errors"]["samples"][0]


# ---------------------------------------------------------------- 树：清单目录也要对账


def test_tree_missing_manifest_directory_breaks_only_tree(tmp_path):
    """空目录只在清单里声明；ZIP / payload 正常，只有树该失败。"""
    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS)
    tree = _make_tree(
        tmp_path, BASE_FILES, dirs=[name for name in BASE_DIRS if name != "empty-dir"]
    )
    assert not (tree / "empty-dir").exists()

    code, report = invoke(
        tmp_path,
        "--manifest", str(manifest),
        "--zip", str(zip_path),
        "--payload", str(payload),
        "--tree", str(tree),
    )
    assert code == 1
    assert report["ok"] is False
    tree_mode = report["modes"]["tree"]
    assert tree_mode["ok"] is False
    assert tree_mode["missing_directories"]["count"] == 1
    assert tree_mode["missing_directories"]["samples"] == ["empty-dir"]
    assert tree_mode["missing"]["count"] == 0
    assert report["modes"]["zip"]["ok"] is True
    assert report["modes"]["payload"]["ok"] is True


def test_tree_directory_turned_into_file_fails(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    tree = _make_tree(tmp_path, BASE_FILES, dirs=BASE_DIRS)
    empty_dir = tree / "empty-dir"
    empty_dir.rmdir()
    empty_dir.write_bytes(b"now a plain file")

    code, report = invoke(
        tmp_path, "--manifest", str(manifest), "--zip", str(zip_path), "--tree", str(tree)
    )
    assert code == 1
    tree_mode = report["modes"]["tree"]
    assert tree_mode["ok"] is False
    assert tree_mode["directory_as_file"]["count"] == 1
    assert tree_mode["directory_as_file"]["samples"] == ["empty-dir"]


# ---------------------------------------------------------------- 只读输出闸门


def test_output_equal_to_each_input_is_rejected_and_inputs_untouched(tmp_path, capsys):
    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS)
    snapshot = {path: path.read_bytes() for path in (manifest, zip_path, payload)}
    for target in (manifest, zip_path, payload):
        code = audit.main(
            [
                "--manifest", str(manifest),
                "--zip", str(zip_path),
                "--payload", str(payload),
                "--output", str(target),
            ]
        )
        assert code != 0
    for path, data in snapshot.items():
        assert path.read_bytes() == data
        assert path.exists()
    captured = capsys.readouterr()
    assert "审计中止" in captured.err
    assert not (tmp_path / "audit.json").exists()


def test_output_tmp_path_colliding_with_input_is_rejected(tmp_path):
    """_write_report 会先写 <output>.tmp；那个位置若是输入，等于先毁输入再搬走。"""
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    out = tmp_path / "report.json"
    decoy = tmp_path / "report.json.tmp"
    decoy.write_bytes(b"payload-placeholder")
    before = decoy.read_bytes()

    code = audit.main(
        [
            "--manifest", str(manifest),
            "--zip", str(zip_path),
            "--payload", str(decoy),
            "--output", str(out),
        ]
    )
    assert code != 0
    assert decoy.read_bytes() == before
    assert not out.exists()


def test_output_hardlink_to_input_is_rejected(tmp_path):
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    alias = tmp_path / "alias-out.json"
    try:
        os.link(manifest, alias)
    except (OSError, NotImplementedError):
        pytest.skip("该文件系统不支持硬链接")
    before = manifest.read_bytes()

    code = audit.main(
        ["--manifest", str(manifest), "--zip", str(zip_path), "--output", str(alias)]
    )
    assert code != 0
    assert manifest.read_bytes() == before
    assert alias.read_bytes() == before


def test_output_case_variant_of_input_is_rejected(tmp_path):
    if os.name != "nt":
        pytest.skip("大小写等价只在 Windows 路径上成立")
    manifest, zip_path, _ = build(tmp_path, BASE_FILES, BASE_DIRS)
    before = manifest.read_bytes()
    code = audit.main(
        ["--manifest", str(manifest), "--zip", str(zip_path), "--output", str(manifest).upper()]
    )
    assert code != 0
    assert manifest.read_bytes() == before


def test_output_inside_tree_is_rejected_and_tree_left_alone(tmp_path):
    manifest, zip_path, payload = build(tmp_path, BASE_FILES, BASE_DIRS)
    tree = _make_tree(tmp_path, BASE_FILES, dirs=BASE_DIRS)
    before = sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*"))
    nested = tree / "reports" / "audit.json"

    code = audit.main(
        [
            "--manifest", str(manifest),
            "--zip", str(zip_path),
            "--payload", str(payload),
            "--tree", str(tree),
            "--output", str(nested),
        ]
    )
    assert code != 0
    assert not nested.exists()
    assert not (tree / "reports").exists()
    assert sorted(path.relative_to(tree).as_posix() for path in tree.rglob("*")) == before
