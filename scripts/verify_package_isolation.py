#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付包的「干净路径 + 外部覆盖隔离」验证（Electron 架构版）。

为什么单独一个脚本：仓库里原有的 verify_package_from_clean_path.py 靠
`九日AI剪辑.exe --smoke` 这个入口做自检，那是**旧的非 Electron 架构**约定。
现在的 九日AI剪辑.exe 是薄壳，会把 --smoke 当 Chromium 开关拒绝（exit=9，bad option），
所以旧脚本对当前交付形态失效。本脚本用同一意图、换成本架构可执行的入口：

  1. cwd 隔离：切到一个与源码树无关的全新目录再探测，证明运行不依赖当前工作目录；
  2. 引擎直连：用**包内** runtime python 起包内 legacy_bootstrap.py（和 supervisor 一样），
     断言 /api/compat/health 正常、/api/modules 需 token（401）、工作台页面真能打开；
  3. 覆盖隔离：把 JIURI_LEGACY_DIR 指向一个「看起来像引擎、跑起来必然自尽」的诱饵，
     再探一次；断言结论与 baseline 完全一致，且诱饵路径没有出现在任何结果字段里。

用法：
  python scripts/verify_package_isolation.py --app-root <后端 onedir（含 legacy/）> \
      --work <包外全新目录> [--timeout 240]

退出码：0 全部通过；1 有检查失败；2 探测无法进行（缺包内解释器等）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_package_from_clean_path as vcp  # noqa: E402  复用探测与诱饵构造

RESULT_NAME = "isolation-result.json"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _engine_identity(probe: dict) -> dict:
    """只取「用了哪个解释器/哪份 src、引擎报了什么」这类身份字段，用于比较两次探测。

    字段名以 probe_engine_sessions 的真实返回为准：/api/compat/health 只回
    status + legacy_health_error，模块数与鉴权标记是探测自己另采的
    session_auth_flag / modules_with_token / modules_via_cookie。
    """
    health = {
        "health_ok": probe.get("health_ok"),
        "session_auth_flag": probe.get("session_auth_flag"),
        "modules_with_token": probe.get("modules_with_token"),
        "modules_via_cookie": probe.get("modules_via_cookie"),
        "unsigned_api": probe.get("unsigned_api"),
        "workbench_status": probe.get("workbench_status"),
        "workbench_is_original_ui": probe.get("workbench_is_original_ui"),
    }
    return {
        "python": probe.get("python"),
        "src": probe.get("src"),
        "health": health,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="交付包干净路径与外部覆盖隔离验证")
    parser.add_argument("--app-root", required=True, help="后端 onedir（其下有 legacy/）")
    parser.add_argument("--work", required=True, help="全新目录，必须在包外")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args(argv)

    app_root = Path(args.app_root).resolve()
    work = Path(args.work).resolve()
    report: dict = {
        "tool": "verify_package_isolation.py",
        "format": "jiuri.package-isolation@1",
        "started_at": _now(),
        "app_root": str(app_root),
        "work": str(work),
        "checks": {},
        "baseline": {},
        "poisoned": {},
        "errors": [],
    }

    legacy = app_root / "legacy"
    python = legacy / "runtime" / "python" / "python.exe"
    bootstrap = legacy / "app" / "src" / "legacy_bootstrap.py"
    if not python.is_file() or not bootstrap.is_file():
        report["errors"].append("包内缺少 runtime python 或 legacy_bootstrap.py: %s" % app_root)
        _write(work, report)
        return 2

    work.mkdir(parents=True, exist_ok=True)

    # 1) cwd 隔离：跑到与源码树无关的目录里做探测
    original_cwd = Path.cwd()
    try:
        os.chdir(work)
        report["cwd_isolated"] = str(Path.cwd())
        decoy = vcp.make_decoy_engine(work)
        report["decoy"] = str(decoy)

        # 2) baseline：不设任何覆盖变量
        os.environ.pop("JIURI_LEGACY_DIR", None)
        baseline = vcp.probe_engine_sessions(app_root, work / "run-baseline", timeout=args.timeout)
        report["baseline"] = _engine_identity(baseline)
        if baseline.get("error"):
            report["errors"].append("baseline 探测失败: %s" % baseline["error"])

        # 3) poisoned：把外部覆盖变量指向诱饵
        os.environ["JIURI_LEGACY_DIR"] = str(decoy)
        poisoned = vcp.probe_engine_sessions(app_root, work / "run-poisoned", timeout=args.timeout)
        report["poisoned"] = _engine_identity(poisoned)
        if poisoned.get("error"):
            report["errors"].append("覆盖场景探测失败: %s" % poisoned["error"])
    finally:
        os.environ.pop("JIURI_LEGACY_DIR", None)
        os.chdir(original_cwd)

    base_health = report["baseline"].get("health") or {}
    pois_health = report["poisoned"].get("health") or {}
    decoy_text = str(report.get("decoy", "")).lower()

    poisoned_blob = json.dumps(report["poisoned"], ensure_ascii=False).lower()
    checks = {
        # 引擎真的起来了，且自报健康
        "engine_health_ok": bool(base_health.get("health_ok")),
        "module_count_21": (base_health.get("modules_with_token") == 21
                            and base_health.get("modules_via_cookie") == 21),
        "session_auth_on": bool(base_health.get("session_auth_flag")),
        # 鉴权真的生效
        "unsigned_api_denied": base_health.get("unsigned_api") == 401,
        # 原工作台页面能打开（不是壳里塞的假页）
        "workbench_served": base_health.get("workbench_status") == 200,
        "workbench_is_original_ui": bool(base_health.get("workbench_is_original_ui")),
        # 用的是包内解释器与包内源码
        "python_in_package": str(report["baseline"].get("python", "")).lower()
        .startswith(str(app_root).lower()),
        "src_in_package": str(report["baseline"].get("src", "")).lower()
        .startswith(str(app_root).lower()),
        # 覆盖隔离：两次结论一致，且诱饵路径没漏进结果
        "override_ignored_identity_match": (
            base_health.get("health_ok") == pois_health.get("health_ok")
            and base_health.get("modules_with_token") == pois_health.get("modules_with_token")
            and base_health.get("workbench_status") == pois_health.get("workbench_status")
            and bool(pois_health.get("health_ok"))
        ),
        "decoy_path_absent": bool(decoy_text) and decoy_text not in poisoned_blob,
        "no_errors": not report["errors"],
    }
    report["checks"] = checks
    report["ok"] = all(checks.values())
    report["finished_at"] = _now()
    _write(work, report)

    for name, ok in checks.items():
        print("%s %s" % ("PASS" if ok else "FAIL", name))
    print(json.dumps({"ok": report["ok"], "report": str(work / RESULT_NAME),
                      "errors": report["errors"]}, ensure_ascii=True))
    return 0 if report["ok"] else 1


def _write(work: Path, report: dict) -> None:
    work.mkdir(parents=True, exist_ok=True)
    (work / RESULT_NAME).write_text(
        json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
