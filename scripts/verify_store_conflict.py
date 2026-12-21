# -*- coding: utf-8 -*-
"""真引擎验证：存储乐观并发闭环。

证明适配层不是靠前端兜底，而是真的把原引擎的版本语义还原出来：
    PUT(无 revision) → GET(revision=1) → PUT(expected=999) 冲突 → PUT(expected=1) 成功

用法（仓库根目录）：
    python scripts/verify_store_conflict.py
    python scripts/verify_store_conflict.py --keep

数据目录放 `<repo>/.verify-tmp/`：包内 Python 受宿主写入范围限制，只能写仓库内部。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "desktop"))

STORE = "混剪项目"
ITEM = "__verify_optimistic__"


def call(base: str, token: str, method: str, path: str, body=None, timeout: float = 60.0):
    data = None
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw[:400]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="结束后保留原引擎进程")
    args = parser.parse_args()

    from legacy_supervisor import LegacyStartError, LegacySupervisor
    from jiuri.server import JiuriService

    tmp = ROOT / ".verify-tmp" / f"store-{int(time.time())}"
    tmp.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] 启动原引擎（数据目录 {tmp / 'legacy'}）…", flush=True)
    sup = LegacySupervisor(data_dir=tmp / "legacy", log_dir=tmp / "logs", ready_timeout=180.0)
    try:
        sup.start()
    except LegacyStartError as exc:
        print(f"      原引擎启动失败：{exc}", flush=True)
        log = tmp / "logs" / "legacy-service.log"
        if log.is_file():
            print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]), flush=True)
        return 1

    info = sup.info()
    print(f"      就绪：{info.get('baseUrl')} v{info.get('sourceVersion')} "
          f"modules={info.get('moduleCount')}", flush=True)

    svc = JiuriService(data_dir=str(tmp / "v2"), token="v2-verify-token",
                       allow_no_auth=True, start_worker=False)
    svc.ctx.legacy = sup
    port = svc.start(port=0)
    base = f"http://127.0.0.1:{port}"
    token = "v2-verify-token"
    path = f"/api/v1/stores/{urllib.parse.quote(STORE)}/{urllib.parse.quote(ITEM)}"
    print(f"[2/4] v2 服务已起：{base}", flush=True)

    failures: list[str] = []

    def expect(name: str, cond: bool, detail: str = "") -> None:
        print(f"      [{'OK  ' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}", flush=True)
        if not cond:
            failures.append(name)

    print("[3/4] 乐观并发闭环…", flush=True)

    # 探针：先确认适配层整体是否认为原引擎就绪
    st, probe = call(base, token, "GET", "/api/v1/stores")
    print(f"      probe GET /api/v1/stores -> {st} {json.dumps(probe, ensure_ascii=False)[:300]}", flush=True)
    st, probe2 = call(base, token, "GET", "/api/v1/modules")
    print(f"      probe GET /api/v1/modules -> {st} "
          f"{len(probe2.get('modules') or []) if isinstance(probe2, dict) else '?'} modules", flush=True)

    # 1) 首次写入（不带 expected_revision，旧式盲写）
    st, body = call(base, token, "PUT", path, {"value": {"n": 1}})
    expect("首次写入", st == 200 and body.get("ok") is True, f"status={st} version={body.get('version')}")

    # 2) 读取：revision 必须由历史栈顶还原出来
    st, got = call(base, token, "GET", path)
    rev = got.get("revision")
    expect("读取带 revision", st == 200 and isinstance(rev, int) and rev >= 1,
           f"status={st} revision={rev} versioned={got.get('versioned')}")
    expect("versioned 标记", got.get("versioned") is True, f"versioned={got.get('versioned')}")
    expect("值回读一致", got.get("value") == {"n": 1}, f"value={got.get('value')}")

    # 3) 陈旧版本写入 → 必须拿到结构化冲突（200 + conflict），不是错误文案
    st, conf = call(base, token, "PUT", path, {"value": {"n": 999}, "expected_revision": 999})
    expect("冲突返回 200 结构化", st == 200 and conf.get("conflict") is True,
           f"status={st} conflict={conf.get('conflict')}")
    expect("冲突带 current_revision", isinstance(conf.get("current_revision"), int),
           f"current_revision={conf.get('current_revision')}")
    expect("冲突带 server_value", conf.get("server_value") == {"n": 1},
           f"server_value={conf.get('server_value')}")

    # 4) 冲突未覆盖服务端数据
    st, after = call(base, token, "GET", path)
    expect("冲突未写入", after.get("value") == {"n": 1}, f"value={after.get('value')}")

    # 5) 正确版本写入 → 成功且版本递增
    st, ok = call(base, token, "PUT", path, {"value": {"n": 2}, "expected_revision": rev})
    expect("正确版本写入成功", st == 200 and ok.get("ok") is True and ok.get("conflict") is False,
           f"status={st} version={ok.get('version')}")

    st, final = call(base, token, "GET", path)
    expect("版本递增", isinstance(final.get("revision"), int) and final["revision"] > rev,
           f"revision {rev} -> {final.get('revision')}")
    expect("值已更新", final.get("value") == {"n": 2}, f"value={final.get('value')}")

    print("[4/4] 收尾…", flush=True)
    if not args.keep:
        try:
            svc.stop()
        except Exception:
            pass
        try:
            sup.stop()
        except Exception:
            pass

    total = 10
    print(f"\n结果：{total - len(failures)}/{total} 通过", flush=True)
    if failures:
        print("失败项：" + "、".join(failures), flush=True)
        return 1
    print("存储乐观并发闭环：全部通过", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
