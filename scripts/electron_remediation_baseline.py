#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""整改基线记录（R0）：把"开工前的事实"写成一份可复核的 JSON。

只读：不构建、不改产物、不读用户配置正文。记录内容：
- 版本单源现值（APP_VERSION / BUILD_ID）；
- 工具链身份（Python / Node / npm / git / csc / LongPathsEnabled）；
- 旧候选产物身份（exe / 壳 / asar / 后端 / legacy 运行时）与旧 manifest 的逐项比对；
- 旧安装器身份（文件名 / 字节数 / SHA256 / mtime）；
- 环境模式（是否 packaged、是否存在 portable 标记、数据根候选）。

用法：
    python scripts/electron_remediation_baseline.py --run-id RUN_ID
    python scripts/electron_remediation_baseline.py --run-id RUN_ID --json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))
SCHEMA = "jiuri-remediation-baseline/1"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
CANDIDATE = ROOT / "dist" / "electron-candidate"
UNPACKED = CANDIDATE / "win-unpacked"

# 旧候选里必须能定位到的产物（相对 win-unpacked）
CANDIDATE_FILES = [
    "九日AI剪辑.exe",
    "jiuri-shell.exe",
    "resources/app.asar",
    "resources/backend/jiuri-backend.exe",
    "resources/backend/legacy/runtime/python/python.exe",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).isoformat(timespec="seconds")


def run(argv: list[str], cwd: Path | None = None) -> dict:
    try:
        proc = subprocess.run(argv, cwd=str(cwd or ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        return {"argv": argv, "exitCode": proc.returncode,
                "stdout": proc.stdout.strip()[:4000], "stderr": proc.stderr.strip()[:2000]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"argv": argv, "exitCode": None, "error": repr(exc)}


def version_single_source() -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    from app_version import read_app_version, read_build_id  # noqa: PLC0415

    return {"appVersion": read_app_version(), "buildId": read_build_id(),
            "file": "backend/jiuri/version.py"}


def toolchain() -> dict:
    info = {
        "python": {"executable": sys.executable, "version": platform.python_version()},
        "node": run(["node", "--version"]),
        "npm": run(["npm.cmd", "--version"]),
        "gitHead": run(["git", "rev-parse", "HEAD"]),
        "gitDirtyCount": run(["git", "status", "--porcelain"]),
        "csc": {"path": str(CSC), "exists": CSC.is_file()},
        "os": platform.platform(),
    }
    if CSC.is_file():
        info["csc"]["version"] = run([str(CSC), "/?"]).get("stdout", "").splitlines()[:1]
    # 长路径开关：只读，不修改
    try:
        import winreg  # noqa: PLC0415

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            info["longPathsEnabled"] = int(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except OSError as exc:
        info["longPathsEnabled"] = f"unreadable: {exc}"
    dirty = info.get("gitDirtyCount", {}).get("stdout", "")
    info["gitDirtyCount"] = len([line for line in dirty.splitlines() if line.strip()])
    return info


def candidate_identity() -> dict:
    files: dict[str, dict] = {}
    for rel in CANDIDATE_FILES:
        path = UNPACKED / rel
        if not path.is_file():
            files[rel] = {"present": False}
            continue
        stat = path.stat()
        files[rel] = {"present": True, "bytes": stat.st_size,
                      "sha256": sha256(path), "mtime": iso(stat.st_mtime)}

    manifest_path = CANDIDATE / "build-manifest.json"
    manifest: dict = {"present": manifest_path.is_file()}
    if manifest_path.is_file():
        raw = manifest_path.read_bytes()
        text = raw.decode("utf-8", "replace")
        try:
            data = json.loads(text)
        except ValueError as exc:
            data = {}
            manifest["parseError"] = repr(exc)
        manifest.update({
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "runId": data.get("runId"),
            "appVersion": data.get("appVersion"),
            "buildId": data.get("buildId"),
            "builtAt": data.get("builtAt"),
            "declaredFiles": data.get("files") or {},
        })
        # 逐项比对：manifest 声明 vs 磁盘实际
        comparisons = []
        for declared_rel, declared_hash in (data.get("files") or {}).items():
            normalised = declared_rel.replace("\\", "/")
            actual = files.get(normalised)
            comparisons.append({
                "declared": declared_rel,
                "normalised": normalised,
                "declaredSha256": declared_hash,
                "actualSha256": (actual or {}).get("sha256"),
                "match": bool(actual) and (actual.get("sha256") or "").upper() == str(declared_hash).upper(),
            })
        manifest["comparisons"] = comparisons
        manifest["mismatchCount"] = sum(1 for c in comparisons if not c["match"])

    return {"root": str(CANDIDATE), "files": files, "manifest": manifest}


def installer_identity() -> dict:
    folder = CANDIDATE / "installer"
    if not folder.is_dir():
        return {"present": False}
    items = []
    for path in sorted(folder.glob("*.exe")):
        stat = path.stat()
        items.append({"name": path.name, "bytes": stat.st_size,
                      "sha256": sha256(path), "mtime": iso(stat.st_mtime)})
    return {"present": bool(items), "items": items}


def environment_mode() -> dict:
    return {
        "packagedCandidateExists": UNPACKED.is_dir(),
        "portableMarkerInCandidate": (UNPACKED / "portable.flag").exists(),
        "runtimeDataInCandidate": (UNPACKED / "data").is_dir(),
        "shellProfileInCandidate": (UNPACKED / "data" / "shell-profile").is_dir(),
        "localAppData": os.environ.get("LOCALAPPDATA", ""),
        "jiuriDataDirEnv": os.environ.get("JIURI_DATA_DIR", ""),
        "electronRunAsNode": os.environ.get("ELECTRON_RUN_AS_NODE", ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="整改基线记录（R0）")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--evidence-root", default="docs/evidence/electron-remediation")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    evidence = ROOT / args.evidence_root / args.run_id
    evidence.mkdir(parents=True, exist_ok=True)

    payload = {
        "schema": SCHEMA,
        "runId": args.run_id,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "root": str(ROOT),
        "version": version_single_source(),
        "toolchain": toolchain(),
        "candidate": candidate_identity(),
        "installer": installer_identity(),
        "environment": environment_mode(),
    }
    target = evidence / "baseline.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "output": str(target),
        "appVersion": payload["version"]["appVersion"],
        "buildId": payload["version"]["buildId"],
        "manifestMismatch": payload["candidate"]["manifest"].get("mismatchCount"),
        "installer": [i["name"] for i in payload["installer"].get("items", [])],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json
          else json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
