# -*- coding: utf-8 -*-
"""端到端验证：真实原引擎 + 真实 LegacySupervisor + v2 适配层。

不复刻 supervisor 的握手逻辑，直接用它本身，保证验证的是**生产路径**：
    LegacySupervisor.start()  →  ctx.legacy  →  LegacyGateway  →  v2 路由

用法（在仓库根目录）：
    python scripts/verify_legacy_migration.py
    python scripts/verify_legacy_migration.py --keep   # 保留引擎进程便于排查

注意：包内 Python 位于仓库目录下，受宿主写入范围限制，只能写仓库内部；
因此验证数据目录放在 `<repo>/.verify-tmp/`，不要放 %TEMP%。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "desktop"))


def http_json(url: str, token: str, timeout: float = 60.0):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:400]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="结束后保留原引擎进程")
    args = parser.parse_args()

    from legacy_supervisor import LegacyStartError, LegacySupervisor
    from jiuri.server import JiuriService

    tmp = ROOT / ".verify-tmp" / f"run-{int(time.time())}"
    tmp.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] 启动原引擎（数据目录 {tmp / 'legacy'}）…", flush=True)
    sup = LegacySupervisor(data_dir=tmp / "legacy", log_dir=tmp / "logs", ready_timeout=180.0)
    try:
        sup.start()
    except LegacyStartError as exc:
        print(f"      原引擎启动失败：{exc}", flush=True)
        log = tmp / "logs" / "legacy-service.log"
        if log.is_file():
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            print("--- 引擎日志尾部 ---", flush=True)
            print("\n".join(tail), flush=True)
        return 1

    info = sup.info()
    print(f"      就绪：baseUrl={info.get('baseUrl')} "
          f"version={info.get('sourceVersion')} modules={info.get('moduleCount')}", flush=True)

    svc = JiuriService(data_dir=str(tmp / "v2"), token="v2-verify-token",
                       allow_no_auth=True, start_worker=False)
    svc.ctx.legacy = sup
    port = svc.start(port=0)
    base = f"http://127.0.0.1:{port}"
    print(f"[2/4] v2 服务已起：{base}", flush=True)

    checks: list[tuple[str, str, int, bool]] = []

    def check(name: str, path: str, predicate) -> None:
        status, body = http_json(base + path, "v2-verify-token")
        ok = status == 200 and predicate(body)
        checks.append((name, path, status, ok))
        detail = ""
        if isinstance(body, dict):
            if isinstance(body.get("modules"), list):
                detail = f" modules={len(body['modules'])}"
            elif "total" in body:
                detail = f" total={body['total']}"
            elif isinstance(body.get("stores"), dict):
                detail = f" stores={len(body['stores'])}"
            elif isinstance(body.get("profiles"), list):
                detail = f" profiles={len(body['profiles'])}"
        print(f"      [{'OK  ' if ok else 'FAIL'}] {name:16s} {path}{detail}", flush=True)

    print("[3/4] 逐项验证适配层接口…", flush=True)
    check("模块清单", "/api/v1/modules",
          lambda b: isinstance(b, dict) and len(b.get("modules") or []) >= 20)
    check("模块详情", "/api/v1/modules/split",
          lambda b: isinstance(b, dict) and bool(b.get("groups")))
    check("任务列表", "/api/v1/legacy/jobs",
          lambda b: isinstance(b, dict) and "jobs" in b)
    check("存储索引", "/api/v1/stores",
          lambda b: isinstance(b, dict) and isinstance(b.get("stores"), dict))
    check("AI 设置", "/api/v1/settings/ai",
          lambda b: isinstance(b, dict) and "profiles" in b)
    check("AI 供应商", "/api/v1/ai/providers",
          lambda b: isinstance(b, dict) and bool(b))
    check("Agent 规划", "/api/v1/agent/plans",
          lambda b: isinstance(b, dict) and "plans" in b)
    check("Agent 运行时", "/api/v1/agent/runtime/status", lambda b: isinstance(b, dict))
    check("技能列表", "/api/v1/skills",
          lambda b: isinstance(b, dict) and "skills" in b)
    check("素材库状态", "/api/v1/stock/status", lambda b: isinstance(b, dict))
    check("视频能力", "/api/v1/video/capability?kind=t2v", lambda b: isinstance(b, dict))
    check("文件系统默认值", "/api/v1/fs/defaults", lambda b: isinstance(b, dict))
    check("Hypit 状态", "/api/v1/hypit/status", lambda b: isinstance(b, dict))
    check("Hypit 执行状态", "/api/v1/hypit/execution/status", lambda b: isinstance(b, dict))
    check("编排工具", "/api/v1/orchestrator/tools", lambda b: isinstance(b, dict))
    check("许可状态", "/api/v1/license/status", lambda b: isinstance(b, dict))
    check("健康检查", "/api/v1/health", lambda b: isinstance(b, dict))

    failed = [c for c in checks if not c[3]]
    print(f"[4/4] 结果：{len(checks) - len(failed)}/{len(checks)} 通过", flush=True)
    for name, path, status, _ok in failed:
        print(f"      失败：{name} {path} -> HTTP {status}", flush=True)

    svc.stop()
    if args.keep:
        print(f"      原引擎仍在运行：{info.get('baseUrl')}", flush=True)
    else:
        sup.stop()
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
