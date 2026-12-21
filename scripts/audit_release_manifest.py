#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读审计 jiuri-payload-v1 交付：清单 / 原始 ZIP / 运行后源树 / payload.bin。

设计约束：
- 只读：不改输入，不解包，不运行任何应用；--output 也不能覆盖输入或落进 --tree。
- 流式：清单登记的每个文件按 1 MiB 分块读；ZIP 用 ZipFile.open(ZipInfo) 逐条读；
  payload 按段 seek 后分块读。任何路径都不把整份大文件读进内存。
- 诚实：输入无效也要写出失败报告；异常绝不吞成 ok:true。
- 隔离：manifest / zip / payload / tree 各自记账，树漂移不影响其它模式的结果。
- 范围：目录存在性属于 ZIP 模式的契约；tree 模式只按文件核对（缺失/多余/内容差异）。

退出码：0=全部指定模式通过；1=有失败（报告仍会写出，除非输出路径本身非法）。

用法：
  python scripts/audit_release_manifest.py \\
      --manifest dist/installer-payload/payload-manifest.json \\
      --zip dist/artifacts/九日AI剪辑_Portable_v<APP_VERSION>_win-x64.zip \\
      --payload dist/installer-payload/payload.bin \\
      --tree "dist/九日AI剪辑" \\
      --allow-extra portable.flag \\
      --output dist/artifacts/release-audit.json

  <APP_VERSION> 取自 backend/jiuri/version.py（`python scripts/app_version.py` 打印），
  产物名由 scripts/app_version.py:portable_zip_name() 统一生成，脚本内不写版本字面量。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

FORMAT = "jiuri-payload-v1"
CHUNK = 1024 * 1024
MAX_SAMPLES = 30
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_DRIVE = re.compile(r"[A-Za-z]:")


class AuditInvalid(Exception):
    """输入不可用；main 仍会写出失败报告（除非输出路径本身非法）。"""


# ---------------------------------------------------------------- 基础工具


def _long(path: str | os.PathLike[str]) -> str:
    """Windows 长路径：绝对路径 + \\\\?\\ 前缀；其它平台原样返回。"""
    text = os.fspath(path)
    if os.name != "nt":
        return text
    text = os.path.abspath(text)
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _abspath(path: str | os.PathLike[str] | None) -> str | None:
    return None if path is None else os.path.abspath(os.fspath(path))


def _is_junction(path: str) -> bool:
    checker = getattr(os.path, "isjunction", None)
    if checker is None:
        return False
    try:
        return bool(checker(path))
    except OSError:
        return False


def _bucket() -> dict:
    return {"count": 0, "samples": []}


def _add(bucket: dict, message: str) -> None:
    bucket["count"] += 1
    if len(bucket["samples"]) < MAX_SAMPLES:
        bucket["samples"].append(message)


def _buckets_ok(mode: dict, keys: tuple[str, ...]) -> bool:
    return all(mode[key]["count"] == 0 for key in keys)


def _clean_rel(raw: object, kind: str) -> tuple[str | None, str | None]:
    """校验并归一化相对路径；kind: file / dir。"""
    if not isinstance(raw, str):
        return None, "路径不是字符串"
    if not raw or not raw.strip():
        return None, "空路径"
    if "\x00" in raw:
        return None, "含 NUL 字符"
    if "\\" in raw:
        return None, "反斜线路径有歧义"
    if raw.startswith("/"):
        return None, "绝对路径"
    if _DRIVE.match(raw):
        return None, "盘符路径"
    if kind == "file" and raw.endswith("/"):
        return None, "文件路径以 / 结尾"
    body = raw[:-1] if raw.endswith("/") else raw
    if not body:
        return None, "空路径"
    for part in body.split("/"):
        if part in ("", ".", ".."):
            return None, f"非法路径段 {part!r}"
    return body, None


def _evidence(path: str) -> dict:
    """流式计算输入文件身份，作为报告的证据身份。"""
    size = os.path.getsize(_long(path))
    digest = hashlib.sha256()
    with open(_long(path), "rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return {"path": path, "size": size, "sha256": digest.hexdigest()}


def _write_report(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- 输出路径闸门


def _path_identity(path: str | os.PathLike[str]) -> str:
    text = os.path.abspath(os.fspath(path))
    try:
        text = os.path.realpath(text)
    except OSError:
        pass
    return os.path.normcase(text)


def _same_path(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    try:
        if os.path.samefile(_long(left), _long(right)):
            return True
    except OSError:
        pass
    return _path_identity(left) == _path_identity(right)


def _inside(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    child_id = _path_identity(child)
    parent_id = _path_identity(parent).rstrip("\\/")
    if not parent_id:
        return False
    return child_id == parent_id or child_id.startswith(parent_id + os.sep)


def _output_conflicts(
    output: str | os.PathLike[str],
    inputs: dict[str, str | os.PathLike[str] | None],
    tree: str | os.PathLike[str] | None = None,
) -> list[str]:
    """报告（含 .tmp 中转文件）不能撞输入，也不能落进 --tree。"""
    out = Path(os.fspath(output))
    candidates = (("--output", out), ("--output 的 .tmp", out.with_name(out.name + ".tmp")))
    problems: list[str] = []
    for label, candidate in candidates:
        for name, path in inputs.items():
            if path is None:
                continue
            if _same_path(candidate, path):
                problems.append(f"{label} 与输入 {name} 是同一路径：{candidate}")
        if tree is not None and _inside(candidate, tree):
            problems.append(f"{label} 位于 --tree 内，会破坏只读：{candidate}")
    unique: list[str] = []
    for problem in problems:
        if problem not in unique:
            unique.append(problem)
    return unique


# ---------------------------------------------------------------- 清单


def _load_manifest(path: str) -> dict:
    try:
        with open(_long(path), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuditInvalid(f"清单不可读或不是有效 UTF-8 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise AuditInvalid("清单顶层不是 JSON 对象")
    return data


def _valid_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _audit_manifest(data: dict) -> tuple[dict, dict, set[str], int | None, list[dict]]:
    """校验清单；任一硬伤都让 manifest 模式 ok=False，不假绿。"""
    mode = {
        "ok": False,
        "format": None,
        "standalone": None,
        "declared_file_count": None,
        "actual_file_count": 0,
        "declared_total_bytes": None,
        "sum_size_bytes": 0,
        "duplicate_paths": _bucket(),
        "casefold_conflicts": _bucket(),
        "invalid_paths": _bucket(),
        "invalid_sha256": _bucket(),
        "invalid_sizes": _bucket(),
        "offset_errors": _bucket(),
        "directories": {
            "count": 0,
            "invalid_paths": _bucket(),
            "duplicate_paths": _bucket(),
        },
        "errors": _bucket(),
    }
    index: dict[str, dict] = {}
    directories: set[str] = set()
    spans: list[tuple[int, int, str]] = []
    payload_entries: list[dict] = []
    sum_sizes = 0

    fmt = data.get("format")
    mode["format"] = fmt if isinstance(fmt, str) else repr(fmt)
    if fmt != FORMAT:
        _add(mode["errors"], f"format={fmt!r}，期望 {FORMAT!r}")
    mode["standalone"] = data.get("standalone")

    files = data.get("files")
    if not isinstance(files, list):
        _add(mode["errors"], "files 缺失或不是数组")
        files = []

    casefold_seen: dict[str, str] = {}
    for position, entry in enumerate(files):
        if not isinstance(entry, dict):
            _add(mode["invalid_paths"], f"#{position}: 条目不是对象")
            continue
        norm, reason = _clean_rel(entry.get("path"), "file")
        if reason is not None:
            _add(mode["invalid_paths"], f"#{position} {entry.get('path')!r}: {reason}")
            continue
        if norm in index:
            _add(mode["duplicate_paths"], norm)
            continue
        folded = norm.casefold()
        if folded in casefold_seen:
            _add(mode["casefold_conflicts"], f"{casefold_seen[folded]} / {norm}")
        casefold_seen.setdefault(folded, norm)

        size = entry.get("size")
        offset = entry.get("offset")
        sha = entry.get("sha256")
        size_ok = _valid_int(size)
        offset_ok = _valid_int(offset)
        sha_ok = isinstance(sha, str) and _SHA256.fullmatch(sha) is not None
        if not size_ok:
            _add(mode["invalid_sizes"], f"{norm}: size={size!r}")
        else:
            sum_sizes += size
        if not sha_ok:
            _add(mode["invalid_sha256"], norm)
        index[norm] = {
            "size": size if size_ok else None,
            "sha256": sha.casefold() if sha_ok else None,
        }
        if offset_ok and size_ok:
            spans.append((offset, size, norm))
            payload_entries.append(
                {
                    "path": norm,
                    "offset": offset,
                    "size": size,
                    "sha256": sha.casefold() if sha_ok else None,
                }
            )
        elif not offset_ok:
            _add(mode["offset_errors"], f"{norm}: offset={offset!r}")

    mode["actual_file_count"] = len(files)
    mode["sum_size_bytes"] = sum_sizes

    declared_count = data.get("fileCount")
    mode["declared_file_count"] = declared_count
    if not _valid_int(declared_count) or declared_count != len(files):
        _add(mode["errors"], f"fileCount={declared_count!r} 与实际 {len(files)} 不一致")

    declared_total = data.get("totalBytes")
    mode["declared_total_bytes"] = declared_total
    expected_total = declared_total if _valid_int(declared_total) else None
    if expected_total is None:
        _add(mode["errors"], f"totalBytes={declared_total!r} 缺失或非法")
        expected_total = sum_sizes
    elif expected_total != sum_sizes:
        _add(mode["errors"], f"totalBytes={expected_total} 与文件 size 合计 {sum_sizes} 不一致")

    # 区间覆盖：不依赖清单顺序（真实清单是 os.walk 顺序）。零字节条目是点，必须落在接缝上。
    nonzero = sorted((span for span in spans if span[1] > 0), key=lambda item: item[0])
    seams = {0, sum_sizes}
    cursor = 0
    for offset, size, norm in nonzero:
        if offset != cursor:
            kind = "空洞" if offset > cursor else "重叠"
            _add(mode["offset_errors"], f"{norm}: {kind}（期望 {cursor}，实际 {offset}）")
        cursor = max(cursor, offset + size)
        seams.add(offset)
        seams.add(offset + size)
    for offset, size, norm in spans:
        if size == 0 and offset not in seams:
            _add(mode["offset_errors"], f"{norm}: 零字节条目 offset={offset} 不在任何接缝上")
    if spans and cursor != sum_sizes:
        _add(mode["offset_errors"], f"offset 覆盖到 {cursor}，文件 size 合计 {sum_sizes}")

    raw_dirs = data.get("directories")
    if not isinstance(raw_dirs, list):
        _add(mode["directories"]["invalid_paths"], "directories 缺失或不是数组")
        raw_dirs = []
    dir_folded: dict[str, str] = {}
    for position, raw in enumerate(raw_dirs):
        norm, reason = _clean_rel(raw, "dir")
        if reason is not None:
            _add(mode["directories"]["invalid_paths"], f"#{position} {raw!r}: {reason}")
            continue
        if norm in directories or norm.casefold() in dir_folded:
            _add(mode["directories"]["duplicate_paths"], norm)
            continue
        dir_folded[norm.casefold()] = norm
        directories.add(norm)
    mode["directories"]["count"] = len(directories)

    mode["ok"] = (
        fmt == FORMAT
        and _buckets_ok(
            mode,
            (
                "duplicate_paths",
                "casefold_conflicts",
                "invalid_paths",
                "invalid_sha256",
                "invalid_sizes",
                "offset_errors",
                "errors",
            ),
        )
        and mode["directories"]["invalid_paths"]["count"] == 0
        and mode["directories"]["duplicate_paths"]["count"] == 0
    )
    return mode, index, directories, expected_total, payload_entries


# ---------------------------------------------------------------- ZIP


def _audit_zip(
    zip_path: str,
    index: dict[str, dict],
    directories: set[str],
    allow_extra: set[str],
    expected_total: int | None,
) -> dict:
    mode = {
        "ok": False,
        "path": zip_path,
        "bytes": None,
        "file_count": 0,
        "dir_count": 0,
        "total_bytes": 0,
        "expected_bytes": expected_total,
        "missing": _bucket(),
        "unexpected": _bucket(),
        "mismatch": _bucket(),
        "errors": _bucket(),
        "invalid_entries": _bucket(),
        "duplicate_entries": _bucket(),
        "linked_entries": _bucket(),
        "missing_directories": _bucket(),
        "allowed_extras": [],
    }
    try:
        zf = zipfile.ZipFile(_long(zip_path))
    except Exception as exc:  # 截断/非 ZIP/无权限
        _add(mode["errors"], f"ZIP 无法打开：{type(exc).__name__}: {exc}")
        return mode

    seen: dict[str, zipfile.ZipInfo] = {}
    casefold_seen: dict[str, str] = {}
    present_files: set[str] = set()
    present_dirs: set[str] = set()
    read_bytes = 0
    with zf:
        mode["bytes"] = os.path.getsize(_long(zip_path))
        for info in zf.infolist():
            # Windows 上 zipfile 会把 os.sep 归一成 '/'，只有 orig_filename 是条目原名。
            raw = info.orig_filename or info.filename
            as_dir = raw.endswith("/")
            if stat.S_ISLNK(info.external_attr >> 16):
                _add(mode["linked_entries"], raw)
                continue
            norm, reason = _clean_rel(raw, "dir" if as_dir else "file")
            if reason is not None:
                _add(mode["invalid_entries"], f"{raw!r}: {reason}")
                continue
            folded = norm.casefold()
            if norm in seen:
                _add(mode["duplicate_entries"], f"重复条目 {norm}")
                continue
            if folded in casefold_seen:
                _add(mode["duplicate_entries"], f"casefold 冲突 {casefold_seen[folded]} / {norm}")
                continue
            casefold_seen[folded] = norm
            seen[norm] = info
            if as_dir:
                present_dirs.add(norm)
                mode["dir_count"] += 1
                continue
            if info.flag_bits & 0x1:
                _add(mode["errors"], f"{norm}: 加密条目无法只读校验")
                continue
            present_files.add(norm)
            mode["file_count"] += 1
            digest = hashlib.sha256()
            size = 0
            try:
                with zf.open(info) as src:  # 按 ZipInfo 读，重复名不会被字典覆盖
                    while chunk := src.read(CHUNK):
                        digest.update(chunk)
                        size += len(chunk)
            except Exception as exc:
                _add(mode["errors"], f"{norm}: 读取失败 {type(exc).__name__}: {exc}")
                continue
            read_bytes += size
            expected = index.get(norm)
            if expected is None:
                if norm in allow_extra:
                    mode["allowed_extras"].append(norm)
                else:
                    _add(mode["unexpected"], norm)
                continue
            if expected["size"] is not None and expected["size"] != size:
                _add(mode["mismatch"], f"{norm}: 清单 size={expected['size']} 实际={size}")
            if expected["sha256"] is not None and expected["sha256"] != digest.hexdigest():
                _add(mode["mismatch"], f"{norm}: sha256 不一致")

    mode["total_bytes"] = read_bytes
    for norm in index:
        if norm not in present_files:
            _add(mode["missing"], norm)
    derived: set[str] = set()
    for norm in present_files:
        parts = norm.split("/")
        for depth in range(1, len(parts)):
            derived.add("/".join(parts[:depth]))
    for norm in directories:
        if norm not in present_dirs and norm not in derived:
            _add(mode["missing_directories"], norm)

    mode["ok"] = _buckets_ok(
        mode,
        (
            "missing",
            "unexpected",
            "mismatch",
            "errors",
            "invalid_entries",
            "duplicate_entries",
            "linked_entries",
            "missing_directories",
        ),
    )
    return mode


# ---------------------------------------------------------------- payload


def _audit_payload(
    payload_path: str,
    entries: list[dict],
    expected_total: int | None,
    expected_files: int,
) -> dict:
    mode = {
        "ok": False,
        "path": payload_path,
        "expected_files": expected_files,
        "files_checked": 0,
        "expected_bytes": expected_total,
        "actual_bytes": None,
        "length_ok": False,
        "segment_size_mismatch": _bucket(),
        "segment_sha_mismatch": _bucket(),
        "errors": _bucket(),
    }
    try:
        actual = os.path.getsize(_long(payload_path))
    except OSError as exc:
        _add(mode["errors"], f"payload 不可读：{exc}")
        return mode
    mode["actual_bytes"] = actual
    mode["length_ok"] = expected_total is not None and actual == expected_total
    if not mode["length_ok"]:
        _add(mode["errors"], f"长度不匹配：实际 {actual}，清单 totalBytes {expected_total}")
    try:
        fh = open(_long(payload_path), "rb")
    except OSError as exc:
        _add(mode["errors"], f"payload 无法打开：{exc}")
        return mode
    with fh:
        for entry in entries:
            norm, offset, size = entry["path"], entry["offset"], entry["size"]
            if offset + size > actual:
                _add(mode["errors"], f"{norm}: 段越界 {offset}+{size}>{actual}")
                continue
            digest = hashlib.sha256()
            read = 0
            try:
                fh.seek(offset)
                while read < size:
                    chunk = fh.read(min(CHUNK, size - read))
                    if not chunk:
                        break
                    digest.update(chunk)
                    read += len(chunk)
            except OSError as exc:
                _add(mode["errors"], f"{norm}: 读取失败 {exc}")
                continue
            if read != size:
                _add(mode["segment_size_mismatch"], f"{norm}: 期望 {size} 实际 {read}")
            elif entry["sha256"] is None:
                _add(mode["errors"], f"{norm}: 清单 sha256 不可用，该段无法校验")
            elif digest.hexdigest() != entry["sha256"]:
                _add(mode["segment_sha_mismatch"], norm)
            else:
                mode["files_checked"] += 1

    mode["ok"] = (
        mode["length_ok"]
        and mode["files_checked"] == expected_files
        and _buckets_ok(mode, ("segment_size_mismatch", "segment_sha_mismatch", "errors"))
    )
    return mode


# ---------------------------------------------------------------- 源树


def _audit_tree(
    root: str,
    index: dict[str, dict],
    directories: set[str],
    allow_extra: set[str],
) -> dict:
    """只读核对运行后的树；不沿 symlink/junction，长路径用 _long 打开。"""
    mode = {
        "ok": False,
        "root": root,
        "file_count": 0,
        "total_bytes": 0,
        "missing": _bucket(),
        "unexpected": _bucket(),
        "mismatch": _bucket(),
        "errors": _bucket(),
        "skipped_links": _bucket(),
        "missing_directories": _bucket(),
        "directory_as_file": _bucket(),
        "allowed_extras": [],
    }
    # 根路径本身是链接/junction：读到的不是交付物，直接失败且不遍历。
    if os.path.islink(root) or _is_junction(root):
        _add(mode["errors"], f"根路径是符号链接/junction，拒绝遍历：{root}")
        return mode
    if not os.path.isdir(_long(root)):
        _add(mode["errors"], f"树不存在或不是目录：{root}")
        return mode

    found: set[str] = set()
    walked_dirs: set[str] = set()
    stack: list[tuple[str, str]] = [("", _long(root))]
    while stack:
        prefix, directory = stack.pop()
        try:
            with os.scandir(directory) as scan:
                items = list(scan)
        except OSError as exc:
            _add(mode["errors"], f"{prefix or '.'}: 目录不可读 {exc}")
            continue
        for item in items:
            rel = f"{prefix}/{item.name}" if prefix else item.name
            try:
                if item.is_symlink() or _is_junction(item.path):
                    _add(mode["skipped_links"], rel)
                    continue
                if item.is_dir(follow_symlinks=False):
                    walked_dirs.add(rel)
                    stack.append((rel, item.path))
                    continue
                if not item.is_file(follow_symlinks=False):
                    _add(mode["errors"], f"{rel}: 不是普通文件")
                    continue
            except OSError as exc:
                _add(mode["errors"], f"{rel}: 无法判别类型 {exc}")
                continue
            found.add(rel)
            mode["file_count"] += 1
            digest = hashlib.sha256()
            size = 0
            try:
                with open(item.path, "rb") as fh:
                    while chunk := fh.read(CHUNK):
                        digest.update(chunk)
                        size += len(chunk)
            except OSError as exc:
                _add(mode["errors"], f"{rel}: 读取失败 {exc}")
                continue
            mode["total_bytes"] += size
            expected = index.get(rel)
            if expected is None:
                if rel in allow_extra:
                    mode["allowed_extras"].append(rel)
                else:
                    _add(mode["unexpected"], rel)
            elif expected["sha256"] is not None and expected["sha256"] != digest.hexdigest():
                _add(mode["mismatch"], rel)

    for norm in index:
        if norm not in found:
            _add(mode["missing"], norm)
    derived: set[str] = set()
    for norm in found:
        parts = norm.split("/")
        for depth in range(1, len(parts)):
            derived.add("/".join(parts[:depth]))
    for norm in sorted(directories):
        if norm not in walked_dirs and norm not in derived:
            _add(mode["missing_directories"], norm)
    for norm in sorted(found & directories):
        # 清单里的目录在树里成了普通文件：类型被替换，必须失败。
        _add(mode["directory_as_file"], norm)
    mode["ok"] = _buckets_ok(
        mode,
        (
            "missing",
            "unexpected",
            "mismatch",
            "errors",
            "skipped_links",
            "missing_directories",
            "directory_as_file",
        ),
    )
    return mode


# ---------------------------------------------------------------- 编排


def _validate_allow_extra(values: list[str]) -> set[str]:
    allowed: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise AuditInvalid("--allow-extra 不能是空值")
        if any(ch in value for ch in "*?[]"):
            raise AuditInvalid(f"--allow-extra 不支持通配匹配：{value!r}")
        norm, reason = _clean_rel(value, "file")
        if reason is not None:
            raise AuditInvalid(f"--allow-extra 必须是精确相对文件路径：{value!r}（{reason}）")
        if norm != value:
            raise AuditInvalid(f"--allow-extra 必须写精确路径，不能带尾斜线或相对前缀：{value!r}")
        allowed.add(norm)
    return allowed


def _mode_error(exc: BaseException) -> dict:
    return {"ok": False, "errors": {"count": 1, "samples": [f"{type(exc).__name__}: {exc}"]}}


def audit(
    manifest_path: str | os.PathLike[str],
    zip_path: str | os.PathLike[str],
    tree_path: str | os.PathLike[str] | None = None,
    payload_path: str | os.PathLike[str] | None = None,
    allow_extra: list[str] | tuple[str, ...] = (),
) -> dict:
    started = time.monotonic()
    allow = _validate_allow_extra(list(allow_extra))
    report = {
        "ok": False,
        "tool": "audit_release_manifest",
        "format": FORMAT,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {
            "manifest": _abspath(manifest_path),
            "zip": _abspath(zip_path),
            "tree": _abspath(tree_path),
            "payload": _abspath(payload_path),
        },
        "evidence": {},
        "allow_extra": sorted(allow),
        "modes": {},
        "errors": [],
    }
    for name in ("manifest", "zip"):
        try:
            report["evidence"][name] = _evidence(report["inputs"][name])
        except OSError as exc:
            report["errors"].append(f"{name} 不可读：{exc}")

    try:
        data = _load_manifest(report["inputs"]["manifest"])
        manifest_mode, index, directories, expected_total, payload_entries = _audit_manifest(data)
        report["modes"]["manifest"] = manifest_mode
    except AuditInvalid as exc:
        report["errors"].append(str(exc))
        report["modes"]["manifest"] = _mode_error(exc)
        skipped = {"zip": "清单不可用"}
        if payload_path is not None:
            skipped["payload"] = "清单不可用"
        if tree_path is not None:
            skipped["tree"] = "清单不可用"
        report["skipped"] = skipped
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        return report

    try:
        report["modes"]["zip"] = _audit_zip(
            report["inputs"]["zip"], index, directories, allow, expected_total
        )
    except Exception as exc:  # 单个模式崩溃不能掩盖其它模式
        report["modes"]["zip"] = _mode_error(exc)

    if payload_path is not None:
        try:
            report["modes"]["payload"] = _audit_payload(
                report["inputs"]["payload"],
                payload_entries,
                expected_total,
                manifest_mode["actual_file_count"],
            )
        except Exception as exc:
            report["modes"]["payload"] = _mode_error(exc)

    if tree_path is not None:
        try:
            report["modes"]["tree"] = _audit_tree(
                report["inputs"]["tree"], index, directories, allow
            )
        except Exception as exc:
            report["modes"]["tree"] = _mode_error(exc)

    report["ok"] = (
        not report["errors"]
        and bool(report["modes"])
        and all(mode.get("ok") is True for mode in report["modes"].values())
    )
    report["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读审计 jiuri-payload-v1 交付清单")
    parser.add_argument("--manifest", type=Path, required=True, help="payload-manifest.json")
    parser.add_argument("--zip", type=Path, required=True, dest="zip_path", help="交付 ZIP（只读）")
    parser.add_argument("--output", type=Path, required=True, help="审计报告 JSON")
    parser.add_argument("--tree", type=Path, default=None, help="可选：运行后的应用源树（只读）")
    parser.add_argument("--payload", type=Path, default=None, help="可选：payload.bin")
    parser.add_argument(
        "--allow-extra",
        action="append",
        default=[],
        metavar="REL_PATH",
        help="ZIP 允许的精确额外文件（可重复）；不支持通配或目录忽略",
    )
    args = parser.parse_args(argv)

    # 只读约束：报告（含 .tmp）不能覆盖输入，也不能写进被审计的树。
    conflicts = _output_conflicts(
        args.output,
        {"manifest": args.manifest, "zip": args.zip_path, "payload": args.payload},
        tree=args.tree,
    )
    if conflicts:
        for message in conflicts:
            print(f"审计中止：{message}", file=sys.stderr)
        print(
            json.dumps({"ok": False, "rejected": True, "errors": conflicts}, ensure_ascii=False)
        )
        return 1

    report = {
        "ok": False,
        "tool": "audit_release_manifest",
        "format": FORMAT,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {
            "manifest": _abspath(args.manifest),
            "zip": _abspath(args.zip_path),
            "tree": _abspath(args.tree),
            "payload": _abspath(args.payload),
        },
        "allow_extra": list(args.allow_extra),
        "modes": {},
        "errors": [],
    }
    try:
        report = audit(
            args.manifest,
            args.zip_path,
            tree_path=args.tree,
            payload_path=args.payload,
            allow_extra=args.allow_extra,
        )
    except AuditInvalid as exc:
        report["errors"].append(str(exc))
    except Exception as exc:  # 崩溃也写报告，绝不假绿
        report["errors"].append(f"{type(exc).__name__}: {exc}")

    try:
        _write_report(args.output, report)
    except OSError as exc:
        print(json.dumps({"ok": False, "errors": [f"报告写入失败：{exc}"]}, ensure_ascii=False))
        return 1

    summary = {
        "ok": report["ok"],
        "report": str(Path(args.output).resolve()),
        "modes": {name: bool(mode.get("ok")) for name, mode in report.get("modes", {}).items()},
        "errors": len(report.get("errors", [])),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
