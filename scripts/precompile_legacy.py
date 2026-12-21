#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""precompile_legacy.py —— 打包时把原引擎随包 Python 预编译成字节码。

为什么（2026-11-06 流畅性排查实测）：
  打包链剔除了全部 *.pyc（stage_legacy 的 robocopy /XF *.pyc），运行期又设了
  PYTHONDONTWRITEBYTECODE=1 不往安装目录落 pyc——于是**每一次启动**都要把
  web_server 依赖的上千个 .py 重新编译一遍：
      无 pyc：import web_server 首次 12.0s，之后 3.0–3.4s
      预编译：import web_server 1.6–1.7s
  这是原引擎冷启动 8–33s 里最大的一块。

做法：
  · 用**包内同一个解释器**编译（字节码与解释器版本严格对应：cpython-312）；
  · `--invalidation-mode unchecked-hash`：不按 mtime 校验。安装器复制文件会改 mtime，
    timestamp 模式下 pyc 全部判过期、等于白编。unchecked-hash 只要源码没被改就一直用；
    包内源码本来就不允许用户改（改了请重新打包）。
  · 只编译运行期真正会 import 的三棵树：runtime/python/Lib、runtime/kino/Lib、app/src。
    vendor/hypit 是 Node，不碰。
  · 编译失败的文件（第三方包里的 py2 残留、测试夹具）不算失败：compileall 本来就会跳过，
    这里只要求核心模块全部有 pyc，缺任何一个直接退出非零。

用法：
    python scripts/precompile_legacy.py <legacy 根>   # 例如 dist/electron-candidate/win-unpacked/resources/backend/legacy
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

#: 编译范围（相对 legacy 根）。
TREES = ("runtime/python/Lib", "runtime/kino/Lib", "app/src")

#: 必须有 pyc 的核心模块（相对 app/src）：缺一个就说明编译没生效。
CORE = ("web_server.py", "bch_core.py", "bch_ai.py", "bch_agent.py", "bch_web_modules.py",
        "legacy_bootstrap.py")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="预编译随包原引擎 Python 字节码")
    ap.add_argument("legacy_root", help="legacy 根目录（含 runtime/python/python.exe）")
    ap.add_argument("--json", default="", help="把统计写到这个文件")
    args = ap.parse_args(argv)

    root = Path(args.legacy_root).resolve()
    python = root / "runtime" / "python" / "python.exe"
    if not python.is_file():
        print("FAIL 找不到包内解释器: %s" % python, file=sys.stderr)
        return 2
    trees = [root / t for t in TREES if (root / t).is_dir()]
    if not trees:
        print("FAIL 没有可编译的目录", file=sys.stderr)
        return 2

    started = time.time()
    cmd = [str(python), "-X", "utf8", "-m", "compileall", "-q", "-j", "0",
           "--invalidation-mode", "unchecked-hash", *map(str, trees)]
    env = {"PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "SystemRoot": __import__("os").environ.get("SystemRoot", "")}
    proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    seconds = round(time.time() - started, 1)
    # compileall 遇到语法不兼容的第三方残留会返回 1；这里不据此判失败，只看核心模块。
    noise = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]

    src = root / "app" / "src"
    # 用包内解释器的 cache tag 判定（构建机 Python 版本可能不同）
    tag = subprocess.run([str(python), "-c", "import sys; print(sys.implementation.cache_tag)"],
                         capture_output=True, text=True).stdout.strip()
    missing = []
    for name in CORE:
        source = src / name
        if not source.is_file():
            continue
        cached = source.parent / "__pycache__" / (source.stem + "." + tag + ".pyc")
        if not cached.is_file():
            missing.append(name)
    count = sum(1 for t in trees for _ in t.rglob("*.pyc"))
    report = {"legacy_root": str(root), "trees": [str(t) for t in trees], "cache_tag": tag,
              "invalidation_mode": "unchecked-hash", "pyc_count": count, "seconds": seconds,
              "compileall_exit": proc.returncode, "compileall_notes": noise[-20:],
              "core_missing": missing}
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("pyc_count", "seconds", "cache_tag", "core_missing")},
                     ensure_ascii=False))
    if missing:
        print("FAIL 核心模块没有生成字节码: %s" % ", ".join(missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
