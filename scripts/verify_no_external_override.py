r"""证明交付产物在冻结模式下不理会包外引擎覆盖（JIURI_LEGACY_DIR）。

用途：把「随包独立」从读代码变成可重复的运行时证据。
做法：造一个看起来像引擎、跑起来必然失败的诱饵目录，把 JIURI_LEGACY_DIR 指向它，
再用产物自带的 --smoke 跑一遍。期望：
  * legacy.ready = true（说明用的是随包引擎，不是诱饵）
  * runtime_python 落在包内
  * 输出里不出现诱饵路径

用法：
    python scripts/verify_no_external_override.py --app-root dist\九日AI剪辑
    python scripts/verify_no_external_override.py --zip dist\artifacts\...zip   # 先解包再验
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import zipfile


def extract_zip(zip_path: pathlib.Path, work: pathlib.Path) -> pathlib.Path:
    target = work / "pkg"
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            name = info.filename
            if not name.strip("/"):
                continue
            # zipfile 已按 UTF-8 标志解码；这里只保证长路径可写
            destination = pathlib.PurePosixPath(name)
            parts = [p for p in destination.parts if p not in ("", ".", "/")]
            out = target.joinpath(*parts)
            if name.endswith("/"):
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prove the packaged app ignores JIURI_LEGACY_DIR")
    parser.add_argument("--app-root", default="")
    parser.add_argument("--zip", default="")
    parser.add_argument("--work", default=".override-check")
    args = parser.parse_args(argv)

    work = pathlib.Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.zip:
        app = extract_zip(pathlib.Path(args.zip).resolve(), work)
    elif args.app_root:
        app = pathlib.Path(args.app_root).resolve()
    else:
        print("FAIL: --app-root or --zip required", file=sys.stderr)
        return 2

    exe = app / "九日AI剪辑.exe"
    if not exe.is_file():
        print(f"FAIL: missing {exe}", file=sys.stderr)
        return 2

    decoy = work / "旧安装" / "legacy"
    (decoy / "app" / "src").mkdir(parents=True, exist_ok=True)
    (decoy / "app" / "src" / "legacy_bootstrap.py").write_text(
        "raise SystemExit('decoy engine must never run')\n", encoding="utf-8")
    (decoy / "runtime" / "python").mkdir(parents=True, exist_ok=True)
    (decoy / "runtime" / "python" / "python.exe").write_text("not a real interpreter", encoding="utf-8")

    smoke = work / "smoke.json"
    smoke.unlink(missing_ok=True)
    env = dict(os.environ)
    env["JIURI_LEGACY_DIR"] = str(decoy)
    env["TEMP"] = str(work)
    env["TMP"] = str(work)
    proc = subprocess.run([str(exe), "--smoke", "--smoke-out", str(smoke),
                           "--data-dir", str(work / "data")],
                          env=env, capture_output=True, text=True, timeout=1200)
    if not smoke.is_file():
        print(f"FAIL: smoke produced no result (rc={proc.returncode})", file=sys.stderr)
        return 1
    data = json.loads(smoke.read_text(encoding="utf-8"))
    legacy = data.get("legacy") or {}
    runtime_python = str(legacy.get("runtime_python") or "")
    checks = {
        "smoke_ok": bool(data.get("ok")),
        "legacy_ready": bool(legacy.get("ready")),
        "module_count_21": legacy.get("module_count") == 21,
        "session_auth": bool(legacy.get("session_auth")),
        "runtime_python_inside_package": bool(runtime_python)
        and pathlib.Path(runtime_python).resolve().is_relative_to(app),
        "decoy_not_used": str(decoy).lower() not in json.dumps(data, ensure_ascii=False).lower(),
    }
    report = {"app_root": str(app), "decoy": str(decoy), "checks": checks,
              "ok": all(checks.values()), "runtime_python": runtime_python}
    (work / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": report["ok"],
                      "failed": [k for k, v in checks.items() if not v],
                      "result": str(work / "result.json")}, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
