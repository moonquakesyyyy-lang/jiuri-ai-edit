#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Electron 安装链的干净载荷（R5）。

为什么不能直接把 `win-unpacked` 交给 Inno Setup：

1. 那里混着运行期残留（`data/`、`launch.log`、`启动.bat`），装到用户机上就是脏目录；
2. 旧候选包里的 `build-manifest.json` 与真实文件已经对不上（R0 记录 3/3 不符）；
3. `legacy/` 里有 pnpm 深路径，装到 `C:\\Program Files\\九日AI剪辑` 下可能撞 MAX_PATH，
   必须先量出预算再决定「直接铺文件」还是「payload.bin + 解包器」。

本脚本只做三件事：清理 → 复制 → 量预算并写清单。它不编译安装器。

用法：
    python scripts/build_electron_installer_payload.py --run-id 20261028-173755
    python scripts/build_electron_installer_payload.py --run-id X --portable

退出码：0=成功；1=失败（缺产物/超预算）；2=环境错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))
SCHEMA = "jiuri-electron-payload-manifest/1"
DEFAULT_CANDIDATE = ROOT / "dist" / "electron-candidate"
DEFAULT_OUT_ROOT = ROOT / "dist" / "electron-remediation"

#: 不进安装包的运行期残留（相对 win-unpacked）。
#: 只按**精确前缀**排除，不按「任意层同名目录」排除——否则 legacy 里
#: 某个包自带的 data/ 会被静默丢掉。
EXCLUDE_PREFIXES = (
    ("data",),
    ("logs",),
    (".launcher-build",),
    ("resources", "backend", "legacy", "data"),
    ("resources", "backend", "legacy", "logs"),
    ("resources", "backend", "legacy", ".legacy-verify"),
    ("resources", "backend", "legacy", ".verify-tmp"),
    ("resources", "backend", "docs", "evidence"),
)
EXCLUDE_FILES = {"launch.log", "启动.bat", "portable.flag", "builder-debug.yml"}
#: 非运行期文件：类型声明、源码映射、TypeScript 源。它们既不被 require 加载，
#: 又是 legacy 里最长路径的制造者（chromium-bidi 的 generated/*.d.ts）。
EXCLUDE_SUFFIXES = {".log", ".map", ".ts", ".tsx"}
#: 必须出现在载荷里的产物。
REQUIRED = [
    "九日AI剪辑.exe",
    "jiuri-shell.exe",
    "resources/app.asar",
    "resources/backend/jiuri-backend.exe",
    "resources/backend/legacy/runtime/python/python.exe",
    "resources/backend/legacy/app/src/bch_hypit_replicate.py",
    "resources/backend/legacy/app/src/bch_hypit_context.py",
    "resources/backend/legacy/app/src/bch_hypit_bootstrap.py",
    "resources/backend/legacy/app/src/bch_hypit_native_session.py",
    "resources/backend/legacy/app/src/bch_hypit_local_video.py",
    "resources/backend/legacy/app/src/bch_hypit_draft_service.py",
    "resources/backend/legacy/app/src/bch_hypit_draft_registry.py",
    "resources/backend/legacy/app/src/bch_hypit_preflight.py",
    "resources/backend/legacy/vendor/hypit/packages/cli/src/index.ts",
    "resources/backend/legacy/vendor/hypit/node_modules/@hypit/video/src/index.ts",
    "resources/backend/LICENSES/ELECTRON-SHELL-NOTICES.txt",
]
#: 安装根目录的最坏假设（用户选 Program Files 且带中文名）。
INSTALL_ROOT = r"C:\Program Files\九日AI剪辑"
FILE_PATH_LIMIT = 259
DIR_PATH_LIMIT = 247


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(long_path(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def long_path(path: Path) -> str:
    """加 `\\\\?\\` 前缀：本机 LongPathsEnabled=0，legacy 的 pnpm 深路径必须靠它才能复制。"""
    text = str(Path(path).absolute())
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def should_skip(rel: Path) -> bool:
    parts = rel.parts
    for prefix in EXCLUDE_PREFIXES:
        if parts[:len(prefix)] == prefix:
            return True
    if rel.name in EXCLUDE_FILES:
        return True
    if parts[:5] == ("resources", "backend", "legacy", "app", "src") and "__pycache__" in parts[5:]:
        return True
    # Hypit CLI 通过运行时 TS loader 加载 packages/*/src；它们不是可裁剪的开发源码。
    hypit_root = ("resources", "backend", "legacy", "vendor", "hypit")
    under_hypit = parts[:len(hypit_root)] == hypit_root
    runtime_package = under_hypit and (
        parts[len(hypit_root):len(hypit_root) + 1] == ("packages",)
        or any(parts[i:i + 2] == ("node_modules", "@hypit")
               for i in range(len(hypit_root), len(parts) - 1))
    )
    # electron-builder会把工作区软链接实化到node_modules/@hypit；两个入口都须保留。
    if runtime_package and rel.suffix.lower() in {".ts", ".tsx"}:
        return rel.name.endswith(".d.ts")
    if rel.suffix.lower() in EXCLUDE_SUFFIXES:
        return True
    return False


def copy_payload(source: Path, target: Path) -> dict:
    """按白名单复制，返回统计。"""
    if target.exists():
        shutil.rmtree(long_path(target))
    target.mkdir(parents=True)
    copied = 0
    skipped: list[str] = []
    total = 0
    for relative, full, is_dir, size in walk_entries(source):
        rel = Path(relative)
        if should_skip(rel):
            if not is_dir:
                skipped.append(relative)
            continue
        dest = target / rel
        if is_dir:
            Path(long_path(dest)).mkdir(parents=True, exist_ok=True)
            continue
        Path(long_path(dest.parent)).mkdir(parents=True, exist_ok=True)
        shutil.copy2(full, long_path(dest))
        copied += 1
        total += size
    return {"files": copied, "bytes": total, "skipped": sorted(skipped)}


def refresh_hypit_runtime_sources(source: Path, target: Path) -> int:
    """修补旧裁剪规则丢掉的TS；只走三处明确运行源码根，不扫描整棵vendor。"""
    count = 0
    base = Path('resources/backend/legacy/vendor/hypit')
    for root in (base / 'packages', base / 'node_modules/@hypit',
                 base / 'node_modules/.pnpm/node_modules/@hypit'):
        origin = source / root
        if not origin.is_dir():
            continue
        for path in origin.rglob('*'):
            if path.suffix.lower() not in {'.ts', '.tsx'} or not path.is_file():
                continue
            rel = path.relative_to(source)
            if should_skip(rel):
                continue
            dest = target / rel
            if dest.is_file() and sha256_file(path) == sha256_file(dest):
                continue
            Path(long_path(dest.parent)).mkdir(parents=True, exist_ok=True)
            shutil.copy2(long_path(path), long_path(dest))
            count += 1
    return count


def walk_entries(root: Path):
    """长路径下遍历，产出 (相对 posix 路径, 绝对路径, 是否目录, 字节数)。"""
    base = long_path(root)
    def walk_error(error: OSError) -> None:
        raise error

    for dirpath, dirnames, filenames in os.walk(base, onerror=walk_error):
        for name in dirnames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, base).replace("\\", "/")
            yield rel, full, True, 0
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, base).replace("\\", "/")
            yield rel, full, False, os.stat(full).st_size


def installed_length(install_root: str, rel: str) -> int:
    """安装后的完整路径长度（UTF-16 单元）：安装根 + 反斜杠 + 相对路径。"""
    return utf16_len(install_root) + 1 + utf16_len(rel.replace("/", "\\"))


def measure_budget(payload: Path, install_root: str = INSTALL_ROOT) -> dict:
    """量出安装后最长路径，判断是否撞 MAX_PATH。"""
    return _path_budget(((rel, is_dir) for rel, _full, is_dir, _size in walk_entries(payload)), install_root)


def _path_budget(entries, install_root: str) -> dict:
    worst_files: list[dict] = []
    worst_dirs: list[dict] = []
    max_file = 0
    max_dir = 0
    for rel, is_dir in entries:
        length = installed_length(install_root, rel)
        if is_dir:
            max_dir = max(max_dir, length)
            worst_dirs.append({"rel": rel, "length": length})
        else:
            max_file = max(max_file, length)
            worst_files.append({"rel": rel, "length": length})
    worst_files.sort(key=lambda item: item["length"], reverse=True)
    worst_dirs.sort(key=lambda item: item["length"], reverse=True)
    return {
        "installRoot": install_root,
        "installRootUtf16": utf16_len(install_root),
        "filePathLimit": FILE_PATH_LIMIT,
        "dirPathLimit": DIR_PATH_LIMIT,
        "maxFilePath": max_file,
        "maxDirPath": max_dir,
        "fileHeadroom": FILE_PATH_LIMIT - max_file,
        "dirHeadroom": DIR_PATH_LIMIT - max_dir,
        "withinBudget": max_file <= FILE_PATH_LIMIT and max_dir <= DIR_PATH_LIMIT,
        "worstFiles": worst_files[:10],
        "worstDirs": worst_dirs[:10],
    }


def build_manifest(payload: Path, run_id: str, budget: dict, stats: dict) -> dict:
    files: dict[str, dict] = {}
    for rel, full, is_dir, size in walk_entries(payload):
        if is_dir:
            continue
        files[rel] = {"bytes": size, "sha256": sha256_file(full)}
    return {
        "schema": SCHEMA,
        "runId": run_id,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "payloadRoot": str(payload),
        "fileCount": len(files),
        "totalBytes": sum(item["bytes"] for item in files.values()),
        "copyStats": stats,
        "pathBudget": budget,
        "files": dict(sorted(files.items())),
    }


def prune_excluded(payload: Path) -> list[str]:
    """删掉载荷里已经落地的排除项（配合 --reuse 修正历史残留）。"""
    removed: list[str] = []
    for prefix in EXCLUDE_PREFIXES:
        target = payload.joinpath(*prefix)
        if os.path.isdir(long_path(target)):
            shutil.rmtree(long_path(target), ignore_errors=True)
            removed.append("/".join(prefix) + "/")
    for rel, full, is_dir, _size in list(walk_entries(payload)):
        if is_dir:
            continue
        name = Path(rel).name
        if should_skip(Path(rel)):
            try:
                os.remove(full)
                removed.append(rel)
            except OSError:
                pass
    return removed


def build_bin_payload(payload: Path, out_dir: Path, reuse: bool = False, audit_manifest: dict | None = None) -> dict:
    """把载荷打成 `jiuri-payload-v1` 单文件 + 清单。

    为什么还要 bin：legacy 的 pnpm 深路径在「每用户安装」根目录下必然超 259，
    直接铺文件会撞 MAX_PATH。bin + `installer-payload.cjs` 用 `\\\\?\\` 写入，
    并在 preflight 阶段就把超预算的安装根拒绝掉，而不是装到一半失败。
    """
    entries: list[dict] = []
    directories: list[str] = []
    offset = 0
    seen: set[str] = set()
    bin_path = out_dir / "payload.bin"
    manifest_path = out_dir / "payload-manifest.json"
    if reuse and bin_path.is_file() and manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            current = (audit_manifest or {}).get('files')
            if current is None:
                current = {rel: {'bytes': size, 'sha256': sha256_file(full)}
                           for rel, full, is_dir, size in walk_entries(payload) if not is_dir}
            previous = {e['path']: {'bytes': e['size'], 'sha256': e['sha256']}
                        for e in old.get('files', [])}
            if (old.get("format") == "jiuri-payload-v1"
                    and old.get("totalBytes") == bin_path.stat().st_size
                    and current == previous
                    and old.get('binSha256') == sha256_file(bin_path)):
                return {"bin": str(bin_path), "manifest": str(manifest_path),
                        "fileCount": old.get("fileCount", 0),
                        "totalBytes": old["totalBytes"],
                        "maxRelative": max((utf16_len(e["path"])
                                            for e in old.get("files", [])), default=0),
                        "reused": True}
        except (OSError, ValueError, KeyError):
            pass
    tmp = out_dir / "payload.bin.partial"
    try:
        with open(long_path(tmp), "wb") as dst:
            for rel, full, is_dir, size in walk_entries(payload):
                key = rel.casefold()
                if key in seen:
                    raise ValueError("大小写冲突路径: " + rel)
                seen.add(key)
                if is_dir:
                    directories.append(rel)
                    continue
                digest = hashlib.sha256()
                written = 0
                with open(long_path(full), "rb") as src:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                        digest.update(chunk)
                        written += len(chunk)
                if written != size:
                    raise ValueError(f"读取长度不一致: {rel}")
                entries.append({"path": rel, "offset": offset, "size": written,
                                "sha256": digest.hexdigest()})
                offset += written
        manifest = {
            "format": "jiuri-payload-v1",
            "standalone": True,
            "files": entries,
            "directories": sorted(directories),
            "fileCount": len(entries),
            "totalBytes": offset,
        }
        os.replace(long_path(tmp), long_path(bin_path))
        manifest['binSha256'] = sha256_file(bin_path)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")
    finally:
        if os.path.exists(long_path(tmp)):
            os.remove(long_path(tmp))
    return {"bin": str(bin_path), "manifest": str(manifest_path),
            "fileCount": len(entries), "totalBytes": offset,
            "maxRelative": max((utf16_len(e["path"]) for e in entries), default=0)}


def _direct_stat(path) -> os.stat_result:
    result = os.lstat(long_path(path))
    if stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("不支持链接路径: " + str(path))
    return result


def _direct_source_entries(source: Path):
    def walk_error(error):
        raise error

    for dirpath, dirnames, filenames in os.walk(long_path(source), followlinks=False, onerror=walk_error):
        for name in dirnames:
            full = os.path.join(dirpath, name)
            info = _direct_stat(full)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("不是普通目录: " + full)
            yield os.path.relpath(full, long_path(source)).replace("\\", "/"), full, True, info
        for name in filenames:
            full = os.path.join(dirpath, name)
            info = _direct_stat(full)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("不是普通文件: " + full)
            yield os.path.relpath(full, long_path(source)).replace("\\", "/"), full, False, info


def _source_signature(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def build_direct_bin(source: Path, out_dir: Path, run_id: str, install_root: str = INSTALL_ROOT) -> dict:
    """从冻结候选流式生成安装载荷、审计清单及随包解包运行时。"""
    source, out_dir = Path(source).absolute(), Path(out_dir).absolute()
    if out_dir.is_relative_to(source) or source.is_relative_to(out_dir):
        raise ValueError("候选与输出目录必须相互独立")
    for root in (source, out_dir):
        for ancestor in (root, *root.parents):
            if os.path.lexists(long_path(ancestor)):
                _direct_stat(ancestor)
    if not source.is_dir():
        raise ValueError("缺少候选目录: " + str(source))
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise ValueError("直接载荷输出目录必须新建或为空: " + str(out_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    names = ("payload.bin", "node.exe", "payload-audit.json", "payload-manifest.json")
    staged = {name: out_dir / (name + ".partial") for name in names}
    entries, directories, budget_entries, skipped = [], [], [], []
    seen: set[str] = set()
    audit_files = {}
    bin_digest = hashlib.sha256()
    node_relative = "resources/backend/legacy/vendor/hypit/node/node.exe"
    offset = 0
    published = []
    try:
        with open(long_path(staged["payload.bin"]), "xb") as dst:
            for rel, full, is_dir, before in _direct_source_entries(source):
                if should_skip(Path(rel)):
                    if not is_dir:
                        skipped.append(rel)
                    continue
                key = rel.casefold()
                if key in seen:
                    raise ValueError("大小写冲突路径: " + rel)
                seen.add(key)
                budget_entries.append((rel, is_dir))
                if is_dir:
                    directories.append(rel)
                    continue
                digest = hashlib.sha256()
                written = 0
                node_output = open(long_path(staged["node.exe"]), "xb") if rel == node_relative else nullcontext(None)
                with node_output as node_dst, open(long_path(full), "rb") as src:
                    if _source_signature(before) != _source_signature(os.fstat(src.fileno())):
                        raise ValueError("源文件已变化: " + rel)
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                        if node_dst is not None:
                            node_dst.write(chunk)
                        digest.update(chunk)
                        bin_digest.update(chunk)
                        written += len(chunk)
                    after = os.fstat(src.fileno())
                    if (_source_signature(before) != _source_signature(after)
                            or _source_signature(before) != _source_signature(_direct_stat(full))
                            or written != before.st_size):
                        raise ValueError("源文件已变化: " + rel)
                    if node_dst is not None:
                        node_dst.flush()
                        os.fsync(node_dst.fileno())
                file_hash = digest.hexdigest()
                entries.append({"path": rel, "offset": offset, "size": written, "sha256": file_hash})
                audit_files[rel] = {"bytes": written, "sha256": file_hash}
                offset += written
            dst.flush()
            os.fsync(dst.fileno())
        missing = [rel for rel in [*REQUIRED, node_relative] if rel not in audit_files]
        if missing:
            raise ValueError("载荷缺少: " + ", ".join(missing))
        budget = _path_budget(budget_entries, install_root)
        if not budget["withinBudget"]:
            raise ValueError("路径超预算: file=%d/%d dir=%d/%d" % (
                budget["maxFilePath"], FILE_PATH_LIMIT, budget["maxDirPath"], DIR_PATH_LIMIT))
        manifest = {"format": "jiuri-payload-v1", "standalone": True,
                    "files": entries, "directories": sorted(directories),
                    "fileCount": len(entries), "totalBytes": offset,
                    "binSha256": bin_digest.hexdigest()}
        stats = {"files": len(entries), "bytes": offset, "skipped": sorted(skipped), "direct": True}
        audit = {"schema": SCHEMA, "runId": run_id,
                 "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
                 "payloadRoot": None, "sourceRoot": str(source), "buildMode": "direct-bin",
                 "fileCount": len(entries), "totalBytes": offset,
                 "copyStats": stats, "pathBudget": budget, "files": dict(sorted(audit_files.items()))}
        staged["payload-audit.json"].write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        staged["payload-manifest.json"].write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        for name in names:
            os.replace(long_path(staged[name]), long_path(out_dir / name))
            published.append(out_dir / name)
    except BaseException:
        for file in published:
            if os.path.isfile(long_path(file)):
                os.remove(long_path(file))
        raise
    finally:
        for file in staged.values():
            if os.path.isfile(long_path(file)):
                os.remove(long_path(file))
    return {"payload": None, "audit": str(out_dir / "payload-audit.json"),
            "files": len(entries), "bytes": offset, "skipped": len(skipped),
            "maxFilePath": budget["maxFilePath"], "maxDirPath": budget["maxDirPath"],
            "withinBudget": True, "portable": "SKIP", "buildMode": "direct-bin",
            "bin": {"bin": str(out_dir / "payload.bin"), "manifest": str(out_dir / "payload-manifest.json"),
                    "fileCount": len(entries), "totalBytes": offset,
                    "maxRelative": max((utf16_len(entry["path"]) for entry in entries), default=0),
                    "node": str(out_dir / "node.exe")}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 Electron 安装链干净载荷")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--candidate", default=str(DEFAULT_CANDIDATE))
    parser.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    parser.add_argument("--install-root", default=INSTALL_ROOT,
                        help="量预算时假设的安装根目录")
    parser.add_argument("--reuse", action="store_true",
                        help="复用已存在的载荷，只清理排除项并重建清单（不重新复制）")
    parser.add_argument("--format", choices=("dir", "bin", "both"), default="both",
                        help="dir=只留目录载荷；bin=只打 payload.bin；both=两者都出")
    parser.add_argument("--portable", action="store_true",
                        help="额外生成 portable/ 布局（复制一份载荷 + portable.flag）")
    parser.add_argument("--direct-bin", action="store_true",
                        help="直接从候选流式生成 bin，不建立目录载荷；须同时指定 --format bin")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.direct_bin and (args.format != "bin" or args.reuse or args.portable):
        parser.error("--direct-bin 仅支持 --format bin，且不能与 --reuse 或 --portable 同用")

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", args.run_id) or args.run_id in {".", ".."}:
        parser.error("run-id 必须为单个安全目录名")
    candidate = Path(args.candidate).absolute()
    source = candidate / "win-unpacked"
    if not source.is_dir():
        print(f"缺少候选目录: {source}")
        return 2

    output_parent = Path(args.out_root).absolute()
    out_root = output_parent / args.run_id
    controlled_targets = [source, output_parent, out_root, out_root / "payload", out_root / "portable"]
    controlled_targets += [out_root.joinpath("payload", *prefix) for prefix in EXCLUDE_PREFIXES]
    for target in controlled_targets:
        for ancestor in (target, *target.parents):
            if os.path.lexists(long_path(ancestor)):
                _direct_stat(ancestor)
    source, output_parent, out_root = source.resolve(), output_parent.resolve(), out_root.resolve()
    if (not out_root.is_relative_to(output_parent) or out_root == output_parent
            or out_root.is_relative_to(source) or source.is_relative_to(out_root)):
        parser.error("候选与输出目录须独立，输出只能位于指定根的本次 run-id 内")
    if out_root.exists() and any(out_root.iterdir()) and not args.reuse:
        parser.error("输出目录已有内容，请使用新的 run-id")
    if args.direct_bin:
        try:
            summary = build_direct_bin(source, out_root, args.run_id, args.install_root)
        except (OSError, ValueError) as exc:
            print("FAIL " + str(exc))
            return 1
        print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json
              else "\n".join(f"{key}={value}" for key, value in summary.items()))
        return 0
    payload = out_root / "payload"
    out_root.mkdir(parents=True, exist_ok=True)

    if args.reuse and payload.is_dir():
        restored = refresh_hypit_runtime_sources(source, payload)
        print('Hypit运行源码刷新: %d 项' % restored, flush=True)
        pruned = prune_excluded(payload)
        stats = {"files": -1, "bytes": -1, "skipped": [], "reused": True,
                 "pruned": pruned}
    else:
        stats = copy_payload(source, payload)
    missing = [rel for rel in REQUIRED if not os.path.isfile(long_path(payload / rel))]
    if missing:
        print("FAIL 载荷缺少: " + ", ".join(missing))
        return 1

    budget = measure_budget(payload, args.install_root)
    manifest = build_manifest(payload, args.run_id, budget, stats)
    # 审计清单（含路径预算）与安装器清单（jiuri-payload-v1）分开写，避免互相覆盖。
    audit_path = out_root / "payload-audit.json"
    audit_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")

    bin_info = None
    if args.format in ("bin", "both"):
        bin_info = build_bin_payload(payload, out_root, reuse=args.reuse, audit_manifest=manifest)
        # 安装器要用随包 node 跑解包器；从载荷里取，不额外引入依赖。
        node_src = payload / "resources/backend/legacy/vendor/hypit/node/node.exe"
        if os.path.isfile(long_path(node_src)):
            shutil.copy2(long_path(node_src), long_path(out_root / "node.exe"))
            bin_info["node"] = str(out_root / "node.exe")
        else:
            print("FAIL 载荷里没有 legacy/vendor/hypit/node/node.exe，安装器无法解包")
            return 1

    portable_note = "SKIP"
    if args.portable:
        portable = out_root / "portable"
        if portable.exists():
            shutil.rmtree(long_path(portable))
        shutil.copytree(long_path(payload), long_path(portable))
        (portable / "portable.flag").write_text(
            "九日AI剪辑 便携版标记：数据写在程序目录下的 data\\ 里。\n", encoding="utf-8")
        portable_note = str(portable)

    summary = {
        "payload": str(payload),
        "audit": str(audit_path),
        "files": manifest["fileCount"],
        "bytes": manifest["totalBytes"],
        "skipped": len(stats["skipped"]),
        "maxFilePath": budget["maxFilePath"],
        "maxDirPath": budget["maxDirPath"],
        "withinBudget": budget["withinBudget"],
        "portable": portable_note,
        "bin": bin_info,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json
          else "\n".join(f"{k}={v}" for k, v in summary.items()))

    if not budget["withinBudget"]:
        print(f"FAIL 路径超预算：file={budget['maxFilePath']}/{FILE_PATH_LIMIT} "
              f"dir={budget['maxDirPath']}/{DIR_PATH_LIMIT}")
        print("最长的几条：" + json.dumps(budget["worstFiles"][:3], ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
