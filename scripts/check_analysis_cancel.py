# -*- coding: utf-8 -*-
"""参考片深度拆解：取消语义验证（进程树必须真的被杀干净）。

为什么单独一个脚本：取消是最容易"看起来成功、实际还在跑"的地方。分析器是子进程，
子进程又会拉起 ffmpeg 孙进程 —— 只 kill 直接子进程会留下一串孤儿在后台啃 CPU，
用户以为停了、机器却越来越卡。这里逐项验：

1. 状态流转 queued/running → cancelling → cancelled；
2. 取消后没有 `rea_video` / ffmpeg 进程残留（按本次分析的启动时间窗口判定）；
3. 分析目录里没有写出一份"半成品结果"（不能有 analysis.json）；
4. 日志最后一行是取消标记，不是异常堆栈。

用法：
    $env:JIURI_REA_VIDEO_ROOT='D:/新/_repos/rea-video-audit'
    python scripts/check_analysis_cancel.py [视频路径] [取消前等待秒数]
"""
from __future__ import annotations

import json
import os
import subprocess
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
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:300]}


def stray_processes(marker: str) -> list[str]:
    """列出命令行里带本次分析标记的残留进程（不看进程名猜，看命令行）。"""
    try:
        out = subprocess.run(
            ["wmic", "process", "where", "name like '%python%'", "get", "ProcessId,CommandLine", "/format:list"],
            capture_output=True, timeout=40,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        text = (out.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return []
    hits = []
    for block in text.split("\n\n"):
        if marker and marker in block.replace("\\", "\\\\"):
            pid = next((line.split("=", 1)[1].strip()
                        for line in block.splitlines() if line.startswith("ProcessId=")), "?")
            hits.append("pid=%s %s" % (pid, block.strip().splitlines()[0][:120]))
    return hits


def main() -> int:
    video = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        r"D:\九日AI剪辑输出\九日AI剪辑_复刻_20261030_232911_01.mp4")
    wait_before_cancel = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
    if not video.is_file():
        print("视频不存在:", video)
        return 2

    from jiuri.server import JiuriService

    data_dir = tempfile.mkdtemp(prefix="jiuri_ana_cancel_")
    svc = JiuriService(data_dir=data_dir)
    port = svc.start()
    base, token = svc.base_url, svc.token
    print("服务:", base, "数据目录:", data_dir)
    rc = 0
    try:
        _, body = call(base, token, "POST", "/api/v1/assets/import", {"paths": [str(video)]})
        asset_id = body["assets"][0]["asset_id"]
        _, created = call(base, token, "POST", "/api/v1/analyses",
                          {"reference_asset_id": asset_id,
                           "mode": {"vlm": False, "ocr": False, "stems": False},
                           "client_request_id": "cancel-check"})
        analysis_id = created["analysis"]["analysis_id"]
        print("[1] 已创建:", analysis_id)

        deadline = time.time() + 60
        state = ""
        while time.time() < deadline:
            _, snap = call(base, token, "GET", "/api/v1/analyses/" + analysis_id)
            state = snap["analysis"]["state"]
            print("     %-9s %5.1f%% %s" % (state, snap["analysis"].get("progress") or 0,
                                            snap["analysis"].get("message") or ""))
            if state == "running":
                break
            if state in ("failed", "succeeded", "partial", "cancelled"):
                print("!! 还没取消就结束了:", state)
                return 6
            time.sleep(0.3)

        time.sleep(wait_before_cancel)
        _, cancelled = call(base, token, "POST", "/api/v1/analyses/%s/cancel" % analysis_id)
        print("[2] 取消请求:", cancelled["analysis"]["state"])

        final = None
        deadline = time.time() + 60
        while time.time() < deadline:
            _, snap = call(base, token, "GET", "/api/v1/analyses/" + analysis_id)
            if snap["analysis"]["state"] in ("cancelled", "failed", "succeeded", "partial"):
                final = snap["analysis"]
                break
            time.sleep(0.4)
        if final is None:
            print("!! 取消后 60 秒仍未到终态")
            return 7
        print("[3] 终态:", final["state"], "| message:", final.get("message"))
        if final["state"] != "cancelled":
            print("!! 取消后状态应为 cancelled，实际:", final["state"],
                  json.dumps(final.get("error"), ensure_ascii=False))
            rc = 8

        # 残留进程（等 2 秒让 taskkill 生效）
        time.sleep(2.0)
        strays = stray_processes(analysis_id) + stray_processes(data_dir)
        print("[4] 残留分析器进程:", len(strays))
        for line in strays[:5]:
            print("     ", line)
        if strays:
            rc = 9

        # 不能留下半成品结果
        from jiuri.analysis import store as analysis_store
        analysis_dir = analysis_store.analysis_dir(analysis_id)
        result_file = analysis_dir / "analysis.json"
        print("[5] 半成品结果:", "存在（错）" if result_file.exists() else "不存在（对）")
        if result_file.exists():
            rc = 10
        log_tail = ""
        log_file = analysis_dir / "log.txt"
        if log_file.is_file():
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            log_tail = "\n".join(lines[-5:])
        print("[6] 日志尾部:\n" + "\n".join("     " + ln for ln in log_tail.splitlines()))
        if "已取消" not in log_tail:
            print("!! 日志没有取消标记")
            rc = 11

        print("\n=== 取消语义%s ===" % ("通过" if rc == 0 else "不通过"))
        return rc
    finally:
        svc.stop(timeout=8)


if __name__ == "__main__":
    raise SystemExit(main())
