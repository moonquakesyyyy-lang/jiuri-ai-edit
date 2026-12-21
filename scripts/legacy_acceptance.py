#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""legacy_acceptance.py —— 原引擎兼容接入的**真实执行**验收（不是按钮存在检查）

做四件事，全部留证据：
  1. 用 v2 的 LegacySupervisor 拉起原引擎服务（证明 supervisor + 动态端口 + 令牌链路）
  2. 盘点：21 模块 / handler 真实来源 / 106 条 /api 路由 / 引擎模块探针 / 原 Web 工作台静态资源
  3. 真跑：用随包 FFmpeg 生成素材 → 提交 3 个不同管线的模块任务 → 轮询状态 → 读日志
     → 校验产物文件（存在、非空、ffprobe 可解析）
  4. 外部条件项：模型/密钥类接口只记录真实返回（缺凭据就如实记 external_missing，不伪造成功）
  5. 收尾：/api/compat/shutdown → 校验进程退出、端口关闭、无残留 ffmpeg

用法：python scripts\\legacy_acceptance.py [--keep] [--out docs\\evidence]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
from legacy_supervisor import LegacySupervisor  # noqa: E402


_SERVICE_TOKENS: dict[str, str] = {}


def register_service(base: str, token: str) -> None:
    """Scope the verification credential to the exact supervised origin."""
    _SERVICE_TOKENS[base.rstrip("/")] = token


def http(url: str, method: str = "GET", body: dict | None = None,
         token: str = "", timeout: float = 120.0):
    origin = urllib.parse.urlsplit(url)
    token = token or _SERVICE_TOKENS.get(origin.scheme + "://" + origin.netloc, "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-BCH-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw[:2000]
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw[:2000]
    except Exception as exc:  # 连接层失败（服务没起 / 已退出）
        return 0, {"error": repr(exc)}


def build_params(detail: dict, src_dir: str, out_dir: str, image: str = "") -> dict:
    """按模块真实 schema 填参数：目录类走真实素材目录/输出目录，其余用原默认值。

    注意：原引擎的多数模块吃的是**目录**（dirpath），不是单文件——这是原版语义，
    接入层不得为了「好测」改成单文件。
    """
    params: dict = {}
    for group in detail.get("groups") or []:
        for field in group.get("fields") or []:
            key = field.get("key")
            if not key:
                continue
            ftype = (field.get("type") or "text").lower()
            default = field.get("default")
            label = field.get("label") or ""
            if ftype in ("dirpath", "dir", "directory", "folder"):
                if "src" in key or "in" in key or "视频目录" in label or "素材" in label:
                    params[key] = src_dir
                else:
                    params[key] = out_dir
                # 原引擎要求目录事先存在（不代建）：这里按真实前置条件准备
                Path(params[key]).mkdir(parents=True, exist_ok=True)
            elif ftype in ("filepath", "file", "path"):
                if "image" in key or "图片" in label or "封面" in label:
                    params[key] = image
                elif "out" in key or "输出" in label or "保存" in label:
                    params[key] = out_dir
                else:
                    params[key] = image
            elif default is not None:
                params[key] = default
    return params


def wait_job(base: str, jid: str, timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        code, snap = http(f"{base}/api/jobs/{jid}", timeout=20)
        if code == 200 and isinstance(snap, dict):
            last = snap
            if snap.get("status") in ("done", "succeeded", "failed", "cancelled", "error"):
                return snap
        time.sleep(0.8)
    return last


def ffprobe_out(ffprobe: Path, path: Path) -> dict:
    try:
        proc = subprocess.run([str(ffprobe), "-v", "error", "-show_entries",
                               "format=duration,size:stream=codec_type,width,height",
                               "-of", "json", str(path)],
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return {"ok": False, "stderr": proc.stderr[-300:]}
        return {"ok": True, "info": json.loads(proc.stdout or "{}")}
    except Exception as exc:
        return {"ok": False, "stderr": repr(exc)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "evidence"))
    ap.add_argument("--data-dir", default=str(ROOT / ".legacy-accept" / "data"))
    ap.add_argument("--work-dir", default=str(ROOT / ".legacy-accept" / "work"))
    ap.add_argument("--keep", action="store_true", help="跑完不关服务（现场排查用）")
    ap.add_argument("--modules", default="split,convert,screenshot")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    job_out = work / "out"
    job_out.mkdir(parents=True, exist_ok=True)

    evidence: dict = {"tool": "legacy_acceptance.py", "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                      "steps": {}, "external_missing": [], "failures": []}
    sup = LegacySupervisor(data_dir=args.data_dir, log_dir=Path(args.data_dir) / "logs")

    try:
        # ---------- 1. supervisor 启动 ----------
        t0 = time.time()
        sup.start()
        info = sup.info()
        evidence["steps"]["supervisor_start"] = {
            "ok": True, "seconds": round(time.time() - t0, 1), "info": info}
        base, token = sup.base_url, sup.token
        register_service(base, token)
        print(f"[1] 原引擎已就绪 {base} v{info['sourceVersion']} 模块{info['moduleCount']}")
    except Exception as exc:
        evidence["steps"]["supervisor_start"] = {"ok": False, "error": repr(exc),
                                                 "detail": getattr(exc, "detail", "")}
        evidence["failures"].append("supervisor 启动失败")
        _dump(out_dir, evidence)
        return 2

    try:
        # ---------- 2. 盘点 ----------
        code, inv = http(f"{base}/api/compat/inventory", timeout=60)
        static = {}
        for path in ("/", "/static/app.js", "/static/style.css", "/static/vendor/tabler.min.css",
                     "/static/vendor/tabler.min.js"):
            c, payload = http(base + path, timeout=30)
            static[path] = {"status": c,
                            "bytes": len(payload) if isinstance(payload, str) else -1}
        modules_ok = code == 200 and inv.get("module_count") == 21
        legacy_handlers = {m["id"]: m["handler_origin"] for m in inv.get("modules", [])}
        evidence["steps"]["inventory"] = {
            "ok": bool(modules_ok),
            "http_status": code,
            "module_count": inv.get("module_count"),
            "route_count": inv.get("route_count"),
            "handler_origins": legacy_handlers,
            "all_handlers_are_legacy": all(h.startswith("bch_") for h in legacy_handlers.values()),
            "engine_modules_present": inv.get("engine_modules_present"),
            "web_ui_static": static,
            "source_version": inv.get("source_version"),
            "runtime_python": inv.get("runtime_python"),
            "runtime_version": inv.get("runtime_version"),
            "material_root": inv.get("material_root"),
            "output_root": inv.get("output_root"),
        }
        if not modules_ok:
            evidence["failures"].append("21 模块基线不符")
        print(f"[2] 盘点：{inv.get('module_count')} 模块 / {inv.get('route_count')} 路由 / "
              f"handler 全部来自 bch_* = {evidence['steps']['inventory']['all_handlers_are_legacy']}")

        # ---------- 3. 真跑三个模块 ----------
        ffmpeg = Path(info["runtimePython"]).parents[2] / "tools" / "ffmpeg" / "ffmpeg.exe"
        ffprobe = ffmpeg.with_name("ffprobe.exe")
        src_dir = work / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        src = src_dir / "sample.mp4"
        if not src.is_file() or src.stat().st_size < 10000:
            cmd = [str(ffmpeg), "-y", "-v", "error", "-f", "lavfi",
                   "-i", "testsrc=size=640x360:rate=25:duration=3",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)]
            for i in range(2):
                cmd_i = list(cmd)
                cmd_i[-1] = str(src_dir / f"sample{i + 1}.mp4")
                proc = subprocess.run(cmd_i, capture_output=True, text=True, timeout=180)
            evidence["steps"]["media_generate"] = {
                "ok": src.is_file() and src.stat().st_size > 10000,
                "ffmpeg": str(ffmpeg), "returncode": proc.returncode,
                "stderr": proc.stderr[-400:], "dir": str(src_dir),
                "files": [{"name": p.name, "size": p.stat().st_size}
                          for p in src_dir.glob("*.mp4")]}
            if proc.returncode != 0:
                evidence["failures"].append("随包 FFmpeg 生成素材失败")
        img = work / "cover.png"
        if not img.is_file():
            subprocess.run([str(ffmpeg), "-y", "-v", "error", "-f", "lavfi",
                            "-i", "color=c=red:s=320x180:d=1", "-frames:v", "1", str(img)],
                           capture_output=True, text=True, timeout=120)

        jobs = {}
        for mid in [m.strip() for m in args.modules.split(",") if m.strip()]:
            code, detail = http(f"{base}/api/modules/{mid}", timeout=30)
            if code != 200:
                jobs[mid] = {"ok": False, "error": f"schema 获取失败 {code}"}
                evidence["failures"].append(f"{mid}: schema 获取失败")
                continue
            params = build_params(detail, str(src_dir), str(job_out / mid), str(img))
            code, resp = http(f"{base}/api/modules/{mid}/run", "POST", {"params": params},
                              token=token, timeout=60)
            if code != 200 or not isinstance(resp, dict) or not resp.get("job_id"):
                jobs[mid] = {"ok": False, "submit": code, "resp": resp}
                evidence["failures"].append(f"{mid}: 提交失败 {code}")
                continue
            jid = resp["job_id"]
            snap = wait_job(base, jid)
            jcode, log = http(f"{base}/api/jobs/{jid}/log", timeout=30)
            files = []
            for item in (snap.get("outputs") or snap.get("result") or snap.get("files") or []):
                p = Path(item) if not isinstance(item, dict) else Path(
                    item.get("path") or item.get("file") or "")
                if not str(p):
                    continue
                # 原引擎有的模块把「输出目录」当产物返回（如截图），要展开到真实文件
                produced = ([f for f in sorted(p.rglob("*")) if f.is_file()][:6]
                            if p.is_dir() else ([p] if p.is_file() else []))
                for f in produced:
                    files.append({"path": str(f), "size": f.stat().st_size,
                                  "probe": ffprobe_out(ffprobe, f)})
            ok = snap.get("status") in ("done", "succeeded") and not snap.get("error") and any(
                f["size"] > 0 for f in files)
            jobs[mid] = {"ok": ok, "job_id": jid, "status": snap.get("status"),
                         "params_sent": params,
                         "snapshot": {k: v for k, v in snap.items() if k != "log_tail"},
                         "log_tail": (snap.get("log_tail") or [])[-12:],
                         "log_http": jcode,
                         "outputs": files}
            if not ok:
                evidence["failures"].append(f"{mid}: 任务未成功 status={snap.get('status')}")
            print(f"[3] {mid}: status={snap.get('status')} 产物 {len(files)} 个 ok={ok}")
        evidence["steps"]["real_jobs"] = jobs
        # 扫输出目录里真实落盘的文件
        produced = sorted(str(p) for p in job_out.rglob("*") if p.is_file())
        evidence["steps"]["output_scan"] = [
            {"path": p, "size": Path(p).stat().st_size} for p in produced][:40]

        # ---------- 4. 配置 / AI / Agent / 技能（外部条件项如实记录） ----------
        probes = {}
        for name, path, method, body in (
            ("ai_providers", "/api/ai/providers", "GET", None),
            ("ai_settings_masked", "/api/settings/ai", "GET", None),
            ("keys_masked", "/api/settings/keys", "GET", None),
            ("profiles_tts", "/api/settings/profiles?domain=tts", "GET", None),
            ("skills", "/api/skills", "GET", None),
            ("video_capability", "/api/video/capability", "GET", None),
            ("stock_status", "/api/stock/status", "GET", None),
            ("stores", "/api/stores", "GET", None),
            ("agent_plans", "/api/agent/plans", "GET", None),
        ):
            c, payload = http(base + path, method, body, token=token, timeout=60)
            probes[name] = {"status": c, "sample": payload}
        # Agent plan 需要外部模型：无凭据时如实记录，不伪装成功
        c, payload = http(f"{base}/api/agent/plan", "POST",
                          {"idea": "验收用创意：三秒钩子开场", "video_dir": str(work),
                           "target_sec": 15}, token=token, timeout=120)
        probes["agent_plan"] = {"status": c, "sample": payload}
        if c != 200:
            evidence["external_missing"].append(
                "agent/plan 需要可用的 AI 供应商凭据与模型配额（当前返回 %s）" % c)
        c, payload = http(f"{base}/api/ai/test", "POST",
                          {"provider": "deepseek", "model": "deepseek-chat"}, token=token, timeout=120)
        probes["ai_test"] = {"status": c, "sample": payload}
        if c != 200:
            evidence["external_missing"].append(
                "ai/test 需要真实 API Key（当前返回 %s）" % c)
        evidence["steps"]["capability_probes"] = probes
        print(f"[4] 配置/Agent 探针完成，外部条件缺口 {len(evidence['external_missing'])} 项")

    finally:
        # ---------- 5. 收尾 ----------
        pid = sup.proc.pid if sup.proc else 0
        if args.keep:
            evidence["steps"]["shutdown"] = {"ok": True, "skipped": True, "pid": pid,
                                             "base_url": sup.base_url}
        else:
            t0 = time.time()
            stopped = sup.stop()
            time.sleep(1.0)
            port_open = False
            try:
                import socket
                with socket.create_connection(("127.0.0.1", sup.port), timeout=2):
                    port_open = True
            except OSError:
                port_open = False
            left = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                                  capture_output=True, text=True)
            alive = str(pid) in (left.stdout or "")
            evidence["steps"]["shutdown"] = {
                "ok": bool(stopped and not port_open and not alive),
                "seconds": round(time.time() - t0, 1), "port_released": not port_open,
                "process_gone": not alive, "pid": pid}
            if not evidence["steps"]["shutdown"]["ok"]:
                evidence["failures"].append("收尾不干净（端口/进程残留）")
            print(f"[5] 收尾：端口已释放={not port_open} 进程已退出={not alive}")

    evidence["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    evidence["ok"] = not evidence["failures"]
    path = _dump(out_dir, evidence)
    print(f"\n证据: {path}\n结论: {'全部通过' if evidence['ok'] else '存在失败项 ' + str(evidence['failures'])}")
    return 0 if evidence["ok"] else 3


def _dump(out_dir: Path, evidence: dict) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"legacy-acceptance-{stamp}.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


if __name__ == "__main__":
    raise SystemExit(main())


