"""Prove the shipped interpreter works after the package is moved.

The previous release shipped a staged runtime that only imported correctly
from the build machine: `pywin32_bootstrap` and even `urllib` failed once the
tree was extracted elsewhere. Version probes from the build directory cannot
catch that, so this gate copies the interpreter to an unrelated short root and
imports the modules the engine actually needs there.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROBE = (
    "import urllib.request, urllib.parse, json, sqlite3, ssl, ctypes, sqlite3.dbapi2\n"
    "import sys\n"
    "print(json.dumps({'executable': sys.executable, 'prefix': sys.prefix, 'ok': True}))\n"
)
OPTIONAL = ("win32api", "win32con", "PIL.Image")
KINO_PROBE = "import json,sys; import kinocut, kinocut_sound; print(json.dumps({'ok': True}))"


def run(python: Path, code: str, cwd: Path) -> tuple[int, str]:
    proc = subprocess.run([str(python), "-c", code], cwd=str(cwd), capture_output=True,
                          timeout=180, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy-root", default=str(Path(__file__).resolve().parents[1] / "legacy"))
    ap.add_argument("--keep", action="store_true", help="保留临时副本用于排查")
    args = ap.parse_args(argv)
    root = Path(args.legacy_root).resolve()
    source = root / "runtime" / "python"
    if not (source / "python.exe").is_file():
        print(json.dumps({"ok": False, "error": "缺少随包解释器 runtime/python/python.exe"},
                         ensure_ascii=False))
        return 2

    reasons: list[str] = []
    payload = relocate(source, "runtime/python", PROBE, OPTIONAL, args.keep, reasons)
    kino = root / "runtime" / "kino"
    if (kino / "python.exe").is_file():
        payload.setdefault("kino", relocate(kino, "runtime/kino", KINO_PROBE, (), args.keep, reasons))
    payload["ok"] = not reasons
    if reasons:
        payload["error"] = "; ".join(reasons)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


def relocate(source: Path, label: str, probe: str, optional: tuple[str, ...],
             keep: bool, reasons: list[str]) -> dict:
    work = Path(tempfile.mkdtemp(prefix="jiuri-relocate-"))
    target = work / "moved" / Path(label)
    report: dict = {"source": str(source), "relocated_to": str(target), "imports": {}}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, symlinks=False)
        code, out = run(target / "python.exe", probe, target.parent)
        report["imports"]["required"] = {"exit": code, "output": out[-800:]}
        if code != 0:
            report["ok"] = False
            reasons.append("%s 搬移后基础导入失败" % label)
            return report
        for name in optional:
            code, out = run(target / "python.exe", f"import {name}; print('ok')", target.parent)
            report["imports"][name] = {"exit": code, "output": out[-300:]}
        failed = [k for k, v in report["imports"].items() if k != "required" and v["exit"] != 0]
        leaked = [k for k, v in report["imports"].items()
                  if str(source) in v["output"] or "\\新\\" in v["output"]]
        report["ok"] = not failed and not leaked
        report["build_machine_paths_in_output"] = leaked
        if failed:
            reasons.append("%s 可选依赖导入失败：%s" % (label, ",".join(failed)))
        if leaked:
            reasons.append("%s 输出暴露构建机路径" % label)
        return report
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
