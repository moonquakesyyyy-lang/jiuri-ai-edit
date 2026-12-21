#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Electron 换壳施工的来源清单（P0 基线 / P5 漂移核对）。

只枚举方案 §4.2 白名单和明确源码目录，绝不递归 legacy/ 运行时、node_modules、
dist 大包或仓库根。输出 JSON：每个文件的相对路径 / SHA256 / 字节数 / mtime。

用法：
    python scripts/electron_source_manifest.py --output docs/evidence/.../source-before.json
    python scripts/electron_source_manifest.py --compare A.json B.json

退出码：0=成功/无漂移；1=有漂移；2=环境或参数错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))
SCHEMA = "jiuri-electron-source-manifest/1"

# 只枚举这些目录/模式。任何一条都不允许把 legacy/ 运行时卷进来。
INCLUDE_RULES: list[tuple[str, str, bool]] = [
    # (分类, 相对 glob, 是否递归)
    ("backend", "backend/jiuri/**/*.py", True),
    ("desktop", "desktop/*.py", False),
    ("desktop", "desktop/electron/*.cjs", False),
    ("desktop", "desktop/electron/*.json", False),
    ("desktop", "desktop/electron/*.yml", False),
    ("desktop", "desktop/electron/tests/*.cjs", False),
    ("desktop", "desktop/fallback/index.html", False),
    ("frontend-src", "frontend/src/**/*.ts", True),
    ("frontend-src", "frontend/src/**/*.vue", True),
    ("frontend-config", "frontend/package.json", False),
    ("frontend-config", "frontend/package-lock.json", False),
    ("frontend-config", "frontend/pnpm-lock.yaml", False),
    ("frontend-config", "frontend/pnpm-workspace.yaml", False),
    ("frontend-config", "frontend/index.html", False),
    ("frontend-config", "frontend/vite.config.ts", False),
    ("frontend-config", "frontend/vitest.config.ts", False),
    ("frontend-config", "frontend/tsconfig.json", False),
    ("frontend-config", "frontend/tsconfig.node.json", False),
    ("frontend-dist", "frontend/dist/**/*", True),
    ("scripts", "scripts/*.py", False),
    ("scripts", "scripts/*.ps1", False),
    ("scripts", "scripts/*.cjs", False),
    ("packaging", "packaging/*.spec", False),
    ("packaging", "packaging/*.iss", False),
    ("packaging", "packaging/*.json", False),
    ("packaging", "packaging/*.cs", False),
    ("packaging", "packaging/LICENSES/**/*.txt", True),
    ("packaging", "packaging/extras/*.cjs", False),
    ("tests", "tests/*.py", False),
    ("tests", "tests/backend/*.py", False),
    ("locks", "packaging/ffmpeg.lock.json", False),
    ("legacy-meta", "legacy/VERSION.json", False),
]

# 明确排除：即使落在上面的目录里也不收。
EXCLUDE_PARTS = {
    "__pycache__", "node_modules", ".git", ".pytest_cache", ".cache",
    "win-unpacked", "electron-candidate",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".map", ".log", ".tmp"}
#: 由 scripts/electron_shell_meta.cjs 从版本单源生成的派生文件，不是源。
EXCLUDE_FILES = {"desktop/electron/build-meta.json"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds")


def _iter_rule(rule: str, recursive: bool):
    # glob 本身不递归；只有模式里带 ** 才会进子目录。recursive 仅用于说明意图。
    del recursive
    yield from ROOT.glob(rule)


def collect() -> dict:
    files: dict[str, dict] = {}
    for category, rule, recursive in INCLUDE_RULES:
        for path in _iter_rule(rule, recursive):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in EXCLUDE_FILES:
                continue
            parts = set(rel.split("/"))
            if parts & EXCLUDE_PARTS:
                continue
            if path.suffix.lower() in EXCLUDE_SUFFIXES:
                continue
            stat = path.stat()
            files[rel] = {
                "category": category,
                "sha256": _sha256(path),
                "bytes": stat.st_size,
                "mtime": _iso(stat.st_mtime),
            }

    categories: dict[str, dict] = {}
    for rel, meta in files.items():
        bucket = categories.setdefault(meta["category"], {"count": 0, "bytes": 0})
        bucket["count"] += 1
        bucket["bytes"] += meta["bytes"]

    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "root": str(ROOT),
        "file_count": len(files),
        "total_bytes": sum(m["bytes"] for m in files.values()),
        "categories": dict(sorted(categories.items())),
        "files": dict(sorted(files.items())),
    }


def _git(args: list[str]) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=60)
        return out.stdout if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def git_snapshot() -> dict:
    """HEAD 与 dirty/untracked 清单：只记状态和路径，不读文件内容。"""
    head = _git(["rev-parse", "HEAD"]).strip()
    porcelain = _git(["status", "--porcelain=v1", "--untracked-files=normal"])
    entries = []
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        status, _, path = line[:2], line[2:3], line[3:]
        entries.append({"status": status, "path": path})
    return {"head": head, "dirty_count": len(entries), "entries": entries}


def compare(a_path: Path, b_path: Path) -> int:
    a = json.loads(a_path.read_text(encoding="utf-8"))
    b = json.loads(b_path.read_text(encoding="utf-8"))
    fa, fb = a.get("files", {}), b.get("files", {})
    added = sorted(set(fb) - set(fa))
    removed = sorted(set(fa) - set(fb))
    changed = sorted(k for k in set(fa) & set(fb) if fa[k]["sha256"] != fb[k]["sha256"])
    report = {
        "a": str(a_path), "b": str(b_path),
        "added": added, "removed": removed, "changed": changed,
        "drift": bool(added or removed or changed),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["drift"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Electron 换壳来源清单")
    parser.add_argument("--output", default="", help="写入 JSON 的路径")
    parser.add_argument("--git", action="store_true", help="附带 git HEAD 与 dirty 清单")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="比较两份清单，有漂移返回 1")
    args = parser.parse_args(argv)

    if args.compare:
        return compare(Path(args.compare[0]), Path(args.compare[1]))

    manifest = collect()
    if args.git:
        manifest["git"] = git_snapshot()
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.output:
        target = Path(args.output)
        if not target.is_absolute():
            target = ROOT / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        print(json.dumps({"output": str(target), "file_count": manifest["file_count"],
                          "total_bytes": manifest["total_bytes"],
                          "categories": manifest["categories"]}, ensure_ascii=False))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
