#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""legacy_hunjian_advanced.py —— 原版高级混剪真实执行（字幕 + LUT + 贴纸 + 转场）

任务书 §6.B.1 要求：用真实字幕/LUT/贴纸样例跑一次原混剪，并记录实际参数与原引擎调用路径。
本脚本不新建任何剪辑逻辑，只把参数按**原 schema 字段名**送进原引擎，然后：
  · 轮询任务终态
  · 从任务日志里抓 ffmpeg 命令行，证明 ass/lut/sticker 相关滤镜与文件真的进了命令
  · ffprobe 校验产物可解析
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
from legacy_supervisor import LegacySupervisor  # noqa: E402
from legacy_acceptance import build_params, ffprobe_out, http, register_service, wait_job  # noqa: E402

LUT_CANDIDATES = [
    Path(r"D:\新\LUT库\Cinematic-Teal.cube"),
]
SRT_TEXT = """1
00:00:00,000 --> 00:00:01,400
九日AI剪辑 原引擎验收字幕
2
00:00:01,400 --> 00:00:02,900
字幕 · LUT · 贴纸 · 转场 全链路
"""


def main() -> int:
    work = ROOT / ".legacy-accept" / "work"
    src_dir = work / "src"
    out_dir = work / "out" / "hunjian_adv"
    out_dir.mkdir(parents=True, exist_ok=True)
    srt = work / "sample.srt"
    srt.write_text(SRT_TEXT, encoding="utf-8")
    sticker = work / "sticker.png"
    if not sticker.is_file():
        ff = ROOT / "legacy" / "tools" / "ffmpeg" / "ffmpeg.exe"
        subprocess.run([str(ff), "-y", "-v", "error", "-f", "lavfi",
                        "-i", "color=c=yellow@0.6:s=120x120:d=1", "-frames:v", "1", str(sticker)],
                       capture_output=True, timeout=120)
    lut = next((p for p in LUT_CANDIDATES if p.is_file()), None)

    sup = LegacySupervisor(data_dir=ROOT / ".legacy-accept" / "data-adv",
                           log_dir=ROOT / ".legacy-accept" / "logs")
    evidence: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                      "assets": {"srt": str(srt), "sticker": str(sticker),
                                 "lut": str(lut) if lut else ""},
                      "failures": []}
    try:
        sup.start()
        register_service(sup.base_url, sup.token)
        info = sup.info()
        evidence["engine"] = {k: info[k] for k in
                              ("baseUrl", "sourceVersion", "moduleCount", "runtimeVersion", "sourcePath")}
        code, detail = http(f"{sup.base_url}/api/modules/hunjian", timeout=30)
        params = build_params(detail, str(src_dir), str(out_dir), str(sticker))
        # ---- 高级参数：按原字段名原样送入 ----
        params.update({
            "pick_count": 1,
            "duration_mode": "以设置时长为准",
            "target_dur": 3.0,
            "transition": "随机转场",
            "transition_ms": 400,
            "auto_subtitle": True,
            "subtitle_srt": str(srt),
            "subtitle_font": "Microsoft YaHei",
            "subtitle_size": 56,
            "subtitle_primary": "ffffff",
            "subtitle_outline": "000000",
            "subtitle_outline_w": 3,
            "video_add_sticker": True,
            "sticker_file": str(sticker),
            "sticker_pos": "左上角",
            "sticker_scale": 30,
        })
        if lut is not None:
            params.update({"lut_mode": "指定", "lut_cube": str(lut)})
        evidence["params_sent"] = {k: v for k, v in params.items()
                                   if k in ("transition", "transition_ms", "auto_subtitle",
                                            "subtitle_srt", "subtitle_font", "subtitle_size",
                                            "video_add_sticker", "sticker_file", "sticker_pos",
                                            "sticker_scale", "lut_mode", "lut_cube",
                                            "pick_count", "target_dur", "save_dir", "src_dir")}
        code, resp = http(f"{sup.base_url}/api/modules/hunjian/run", "POST",
                          {"params": params}, token=sup.token, timeout=60)
        evidence["submit"] = {"status": code, "resp": resp}
        if code != 200 or not resp.get("job_id"):
            evidence["failures"].append("提交失败")
            return _dump(evidence, 3)
        jid = resp["job_id"]
        snap = wait_job(sup.base_url, jid, timeout=300)
        code, log = http(f"{sup.base_url}/api/jobs/{jid}/log", timeout=30)
        lines = log.get("lines") if isinstance(log, dict) else None
        text = "\n".join(l if isinstance(l, str) else json.dumps(l, ensure_ascii=False)
                         for l in (lines or []))
        snap_tail = "\n".join(snap.get("log_tail") or [])
        evidence["job"] = {"id": jid, "status": snap.get("status"), "error": snap.get("error"),
                           "elapsed": snap.get("elapsed"),
                           "outputs": snap.get("outputs")}
        evidence["log_markers"] = {
            "ass_subtitle": ("ass=" in text or "ass=" in snap_tail or ".ass" in text + snap_tail),
            "lut_filter": ("lut3d" in text + snap_tail),
            "sticker_overlay": ("overlay" in text + snap_tail),
            "xfade_transition": ("xfade" in text + snap_tail),
            "ffmpeg_commands": (text + snap_tail).count("[命令]"),
        }
        files = []
        for item in snap.get("outputs") or []:
            p = Path(item)
            if p.is_file():
                files.append({"path": str(p), "size": p.stat().st_size,
                              "probe": ffprobe_out(ROOT / "legacy" / "tools" / "ffmpeg" / "ffprobe.exe", p)})
        evidence["outputs"] = files
        ok = (snap.get("status") in ("done", "succeeded") and not snap.get("error")
              and any(f["size"] > 0 for f in files))
        # 字幕/LUT/贴纸路径必须真出现在命令里，否则不算「样例生效」
        missing = [k for k, v in evidence["log_markers"].items()
                   if k in ("ass_subtitle", "lut_filter", "sticker_overlay") and not v]
        if missing and ok:
            evidence["failures"].append("产物成功但命令里未见到: %s" % ",".join(missing))
        if not ok:
            evidence["failures"].append("任务未成功")
        evidence["log_excerpt"] = (text + "\n" + snap_tail).splitlines()[-25:]
        return _dump(evidence, 0 if not evidence["failures"] else 3)
    finally:
        sup.stop()


def _dump(evidence: dict, code: int) -> int:
    evidence["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    out = ROOT / "docs" / "evidence" / ("legacy-hunjian-advanced-%s.json"
                                        % time.strftime("%Y%m%d-%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print("证据:", out)
    print("标记:", evidence.get("log_markers"))
    print("结论:", "通过" if code == 0 else "失败 %s" % evidence.get("failures"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
