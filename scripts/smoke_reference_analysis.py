# -*- coding: utf-8 -*-
"""参考片深度拆解：端到端冒烟（真实视频 → 分析 → 标准结果 → 确认 → 采用计划）。

这不是单测（单测在 tests/backend/test_reference_analysis*.py），而是"这台机器上真能跑通"
的证据脚本：起真实 HTTP 服务、走真实接口、真跑一遍上游分析器。

用法（PowerShell）：
    $env:JIURI_REA_VIDEO_ROOT='D:/新/_repos/rea-video-audit'
    python scripts/smoke_reference_analysis.py "D:/九日AI剪辑输出/xxx.mp4"
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def call(base: str, token: str, method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    request.add_header("Authorization", "Bearer " + token)
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:500]}


def main() -> int:
    video = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        r"D:\九日AI剪辑输出\九日AI剪辑_复刻_20261030_232911_01.mp4")
    if not video.is_file():
        print("视频不存在:", video)
        return 2

    from jiuri.server import JiuriService

    data_dir = tempfile.mkdtemp(prefix="jiuri_ana_smoke_")
    print("数据目录:", data_dir)
    print("分析器根:", os.environ.get("JIURI_REA_VIDEO_ROOT", "(未设置)"))
    svc = JiuriService(data_dir=data_dir)
    port = svc.start()
    base = svc.base_url
    token = svc.token
    print("服务:", base)
    try:
        status, body = call(base, token, "GET", "/api/v1/health")
        cap = (body.get("capabilities") or {}).get("reference_analysis") or {}
        print("[1] health", status, "reference_analysis:", cap.get("available"), cap.get("reason"))

        status, body = call(base, token, "GET", "/api/v1/analyses/capability")
        print("[2] capability", status, json.dumps(body, ensure_ascii=False)[:400])

        status, body = call(base, token, "POST", "/api/v1/assets/import",
                            {"paths": [str(video)]})
        assets = body.get("assets") or []
        if not assets:
            print("导入失败:", json.dumps(body, ensure_ascii=False)[:600])
            return 3
        asset_id = assets[0]["asset_id"]
        print("[3] 导入", status, asset_id, assets[0].get("duration"), "s")

        started = time.time()
        status, body = call(base, token, "POST", "/api/v1/analyses",
                            {"reference_asset_id": asset_id,
                             "mode": {"vlm": False, "ocr": False, "stems": False,
                                      "packaging": True},
                             "client_request_id": "smoke-" + str(int(started))})
        print("[4] 创建分析", status, json.dumps(body, ensure_ascii=False)[:300])
        analysis_id = (body.get("analysis") or {}).get("analysis_id")
        if not analysis_id:
            return 4

        final = None
        deadline = time.time() + 900
        while time.time() < deadline:
            status, body = call(base, token, "GET", "/api/v1/analyses/" + analysis_id)
            item = body.get("analysis") or {}
            state = item.get("state")
            print("     %-10s %5.1f%% %s" % (state, item.get("progress") or 0,
                                             item.get("message") or ""))
            if state in ("succeeded", "partial", "failed", "cancelled"):
                final = item
                break
            time.sleep(2)
        if not final:
            print("分析超时")
            return 5
        print("[5] 终态:", final.get("state"), "耗时 %.1fs" % (time.time() - started),
              "降级:", [d.get("code") for d in (final.get("degradations") or [])])
        if final.get("state") == "failed":
            print("错误:", json.dumps(final.get("error"), ensure_ascii=False))
            return 6

        status, body = call(base, token, "GET",
                            "/api/v1/analyses/%s/result" % analysis_id)
        result = body if body.get("schema") else {}
        shots = result.get("shots") or []
        print("[6] 结果", status, "镜头数", len(shots),
              "state", result.get("state"),
              "待确认", (result.get("confirmation") or {}).get("pending_shots"))
        if shots:
            first = shots[0]
            print("     shot0:", first["shot_id"], first["start"], "→", first["end"],
                  first["production"]["label_zh"], first["production"]["confidence"])
            print("     preview urls:", list((first.get("preview") or {}).get("urls") or {}))
        print("     artifacts:", list((result.get("artifacts") or {}).keys()))

        status, body = call(base, token, "GET", "/api/v1/analyses/%s/digest" % analysis_id)
        print("[7] 摘要", status, "指纹", (body.get("digest") or {}).get("fingerprint"))
        print("     提示词:", (body.get("prompt") or "").replace("\n", " | ")[:300])

        status, body = call(base, token, "GET", "/api/v1/analyses/%s/adopt-plan" % analysis_id)
        plan = body if "ready" in body else {}
        print("[8] 采用计划（未确认时）", status, "ready:", plan.get("ready"),
              "阻塞:", len(plan.get("blocked") or []))

        confirmed = [s["shot_id"] for s in shots]
        status, body = call(base, token, "POST", "/api/v1/analyses/%s/confirm" % analysis_id,
                            {"confirmed_shot_ids": confirmed,
                             "adopted_shots": [{"shot_id": s["shot_id"],
                                                "reference_start_seconds": s["start"],
                                                "reference_end_seconds": s["end"]}
                                               for s in shots]})
        print("[9] 确认", status, "已确认", len((body.get("confirmation") or {}).get("confirmed_shot_ids") or []))

        status, body = call(base, token, "GET", "/api/v1/analyses/%s/adopt-plan" % analysis_id)
        plan = body if "ready" in body else {}
        print("[10] 采用计划（确认后）", status, "ready:", plan.get("ready"),
              "可带出镜数", plan.get("ready_count"),
              "shot_mapping 条数", len(plan.get("shot_mapping") or []))
        if plan.get("shot_mapping"):
            print("     sample:", json.dumps(plan["shot_mapping"][0], ensure_ascii=False))
            assert all(not item["source_asset_id"] for item in plan["shot_mapping"]), \
                "采用计划不得替用户选素材"

        status, body = call(base, token, "GET", "/api/v1/analyses/%s/log" % analysis_id)
        log = body.get("log") or ""
        leaked = [line for line in log.splitlines()
                  if "D:\\" in line or "C:\\Users" in line]
        print("[11] 日志", status, "行数", len(log.splitlines()), "疑似泄漏绝对路径行数", len(leaked))
        if leaked:
            print("     泄漏样例:", leaked[0][:160])

        print("\n=== 冒烟通过 ===")
        return 0
    finally:
        svc.stop(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
