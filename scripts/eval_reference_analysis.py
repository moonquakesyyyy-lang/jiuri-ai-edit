#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""参考片拆解 P1 对比评测：九日现有拆镜 vs rea-video 拆镜。

它做四件事（可重复运行，幂等）：
1. 准备样本矩阵：真实成品（从 --sample-root 拷进 ASCII 工作区）+ ffmpeg 合成样本（带已知真值切点）；
2. 对每条样本跑两套拆镜：九日 backend/jiuri/engine/shots.py（子进程，PYTHONPATH=backend）
   与 rea-video `python -m rea_video decompose`（子进程，离线模式）；
3. 自己算对比指标（切点 P/R/F1、镜头数偏差、覆盖率、时长分布、耗时倍率 RTF），不引第三方库；
4. 在争议切点前后各抽 3 帧拼对照墙，落到 evidence 目录，供人工判断。

为什么全部走子进程 + ASCII 工作目录
------------------------------------
* 上游 rea-video 用 cv2.imread 读自己写的 jpg，OpenCV 在 Windows 只走 ANSI API，
  输出目录含中文时故事板/画质测量会静默缺失，所以所有中间产物都落在纯 ASCII 目录。
* 两套拆镜各自一个进程，互不污染 sys.path，也便于分别统计耗时与退出码。

典型用法
--------
    python scripts/eval_reference_analysis.py --make-synth --evidence
    python scripts/eval_reference_analysis.py --only s1_replica_ai,s2_mix_a --no-evidence
    python scripts/eval_reference_analysis.py --resume          # 复用已有 rea 产物，只重算指标

产物
----
    <out>/sample.manifest.json          本次样本清单（含来源、是否合成、真值切点）
    <out>/comparison.csv                逐样本指标总表
    <out>/comparison.md                 同上，Markdown 版
    <out>/timings.csv                   逐样本 × 逐模式耗时
    <out>/metrics.json                  全部原始度量（供报告引用）
    <out>/eval-<id>/sample.json         逐样本完整记录（两套切点列表、镜头表、指标、日志摘要）
    <out>/eval-<id>/dispute_*.png       争议切点前后各 3 帧对照墙
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

# --------------------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------------------
FFMPEG_CANDIDATES = ("ffmpeg", "ffmpeg.exe")
FFPROBE_CANDIDATES = ("ffprobe", "ffprobe.exe")
FONT_CANDIDATES = (
    r"C\:/Windows/Fonts/arial.ttf",
    r"C\:/Windows/Fonts/segoeui.ttf",
    r"C\:/Windows/Fonts/msyh.ttc",
)
#: 切点匹配容差（秒）。与 P1 约定一致：差值 ≤ 0.3s 记为同一个切点。
TOL = 0.3
#: 争议切点对照墙：切点前 3 帧、后 3 帧。
WALL_OFFSETS = (-0.40, -0.25, -0.12, 0.05, 0.17, 0.33)
WALL_CELLS = [(o, ("b%d" % (i + 1)) if o < 0 else ("a%d" % (i - 2))) for i, o in enumerate(WALL_OFFSETS)]

REA_FLAGS_BASE = ["--no-vlm", "--no-stems", "--no-ocr"]

#: 九日子进程 runner：只依赖 backend，独立进程跑，输出 JSON。
JIURI_RUNNER_SRC = r'''
import json, sys, time

backend, path, dur = sys.argv[1], sys.argv[2], float(sys.argv[3])
sys.path.insert(0, backend)

out = {"ok": False}
try:
    from jiuri.engine.ffmpeg import FFmpegRunner
    from jiuri.engine import shots as S

    runner = FFmpegRunner()
    t0 = time.perf_counter()
    try:
        raw = S.detect_cut_times(runner, path)
        out["raw_cuts"] = [round(float(t), 3) for t in raw]
    except BaseException as exc:                     # 检测器本身失败，如实记录
        out["raw_cuts"] = []
        out["raw_error"] = type(exc).__name__ + ": " + str(exc)[:400]
    out["raw_elapsed"] = round(time.perf_counter() - t0, 3)

    t1 = time.perf_counter()
    res = S.detect_shots(runner, path, dur)
    out["product_elapsed"] = round(time.perf_counter() - t1, 3)
    for key in ("method", "note", "duration", "cut_count", "shots"):
        out[key] = res.get(key)
    out["ok"] = True
except BaseException as exc:
    out["error"] = type(exc).__name__ + ": " + str(exc)[:800]
finally:
    try:
        runner.kill_all()
    except BaseException:
        pass

print(json.dumps(out, ensure_ascii=False))
'''

# --------------------------------------------------------------------------------------
# 样本矩阵
# --------------------------------------------------------------------------------------
#: 九日成品样本目录（本轮唯一现成的真实素材）
REAL_ROOT = r"D:\九日AI剪辑输出"

SAMPLE_DEFS = [
    {
        "id": "s1_replica_ai",
        "cls": "AI生成(复刻)",
        "source": "九日AI剪辑_复刻_20261030_232911_01.mp4",
        "from_real_root": True,
        "synthetic": False,
        "truth_cuts": None,
        "note": "九日复刻成片，720x1280，7.52s；成片含 AI 生成/图生视频片段（复刻模式产物）",
    },
    {
        "id": "s2_mix_a",
        "cls": "实拍混剪",
        "source": "九日AI剪辑_混剪_20261030_233338_01.mp4",
        "from_real_root": True,
        "synthetic": False,
        "truth_cuts": None,
        "note": "九日混剪成片，1080x1920，29.96s。与 _233346_02 字节级相同（sha256 一致），矩阵里只保留一条，另记一条重复",
    },
    {
        "id": "s3_mix_b",
        "cls": "实拍混剪",
        "source": "九日AI剪辑_混剪_20261031_025054_01.mp4",
        "from_real_root": True,
        "synthetic": False,
        "truth_cuts": None,
        "note": "九日混剪成片，1080x1920，30.04s",
    },
    {
        "id": "s4_mix_c",
        "cls": "实拍混剪",
        "source": "九日AI剪辑_混剪_20261031_025102_02.mp4",
        "from_real_root": True,
        "synthetic": False,
        "truth_cuts": None,
        "note": "九日混剪成片，1080x1920，30.04s",
    },
    {
        "id": "s5_synth_ui_cuts",
        "cls": "UI/代码动效(合成)",
        "synthetic": True,
        "synth_kind": "ui_multi_hi",
        "duration": 24.0,
        "truth_cuts": [3.0, 6.0, 9.0, 12.0, 15.0, 18.0, 21.0],
        "note": "合成：8 段各 3s 界面动效（明暗/色相强对比底色 + 标题 + 段内平移色块），真值切点=段边界，精确可知",
    },
    {
        "id": "s6_synth_ui_onetake",
        "cls": "UI/代码动效(合成)",
        "synthetic": True,
        "synth_kind": "ui_onetake",
        "duration": 12.0,
        "truth_cuts": [],
        "note": "合成：单镜 12s 连续界面动效（元素持续运动 + 数字分 4 段跳变），真值=0 个切点，专门测过切",
    },
    {
        "id": "s7_synth_subs_dense",
        "cls": "字幕/贴纸密集(合成)",
        "synthetic": True,
        "synth_kind": "subs_dense",
        "duration": 12.0,
        "truth_cuts": [],
        "note": "合成：单镜 12s 静态底图 + 20 条字幕每 0.6s 换一次 + 4 个贴纸，真值=0 个切点，专门测字幕/贴纸误切",
    },
    {
        "id": "s8_synth_real_slice_bare",
        "cls": "实拍混剪(切片对照)",
        "synthetic": True,
        "synth_kind": "real_slice_bare",
        "duration": 12.0,
        "truth_cuts": None,
        "slice_from": "s2_mix_a",
        "slice_start": 6.0,
        "note": "派生：s2_mix_a 的 [6s,18s] 切片、原样重编码（无字幕），用作 s9 的对照组",
    },
    {
        "id": "s9_synth_real_slice_subs",
        "cls": "字幕/贴纸密集(合成)",
        "synthetic": True,
        "synth_kind": "real_slice_subs",
        "duration": 12.0,
        "truth_cuts": None,
        "slice_from": "s2_mix_a",
        "slice_start": 6.0,
        "note": "派生：同一段 s2_mix_a [6s,18s] + 烧入 20 条中文字幕 + 3 个贴纸，与 s8 做差分（字幕引入的假切点数）",
    },
    {
        "id": "s10_synth_ui_lowcontrast",
        "cls": "UI/代码动效(合成)",
        "synthetic": True,
        "synth_kind": "ui_multi_lo",
        "duration": 24.0,
        "truth_cuts": [3.0, 6.0, 9.0, 12.0, 15.0, 18.0, 21.0],
        "note": "合成：同结构但底色全部落在暗色调内（亮度/色相差异小），真值为同样的 7 个硬切，"
                "用来量「低对比度硬切」在九日 0.3 阈值下的漏检",
    },
]


# --------------------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------------------
def die(msg: str) -> "NoReturn":  # noqa: F821
    print("ERROR: " + msg, file=sys.stderr)
    raise SystemExit(2)


def is_ascii(text: str) -> bool:
    try:
        text.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def find_tool(names) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def run(args, cwd=None, env=None, timeout=1800):
    """跑一个子进程，返回 (exit_code, stdout, stderr, elapsed_sec)。不抛异常。"""
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(list(args), cwd=str(cwd) if cwd else None, env=env,
                              capture_output=True, timeout=timeout)
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        rc = -9
        out = exc.stdout or b""
        err = (exc.stderr or b"") + b"\n<timeout>"
    elapsed = time.perf_counter() - t0
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), elapsed


def ffprobe_info(ffprobe: str, path: Path) -> dict:
    rc, out, err, _ = run([ffprobe, "-v", "error", "-print_format", "json",
                           "-show_format", "-show_streams", str(path)], timeout=120)
    if rc != 0:
        die("ffprobe 失败 %s: %s" % (path, err[-500:]))
    data = json.loads(out)
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    num, den = (stream.get("r_frame_rate") or "0/1").split("/")
    fps = (float(num) / float(den)) if float(den) else 0.0
    return {
        "duration": round(float(data.get("format", {}).get("duration", 0.0)), 3),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "fps": round(fps, 3),
        "vcodec": stream.get("codec_name", ""),
        "acodec": (audio or {}).get("codec_name", ""),
        "has_audio": audio is not None,
        "bytes": int(data.get("format", {}).get("size", 0)),
    }


def sha256_head(path: Path, limit: int = 1 << 20) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        h.update(fh.read(limit))
    return h.hexdigest()[:16]


def _prior_timing(out_root: Path, sid: str) -> dict:
    """复用 rea 产物时，从上一轮 sample.json 里取回耗时，避免 --resume 把 RTF 抹掉。"""
    prior = out_root / ("eval-" + sid) / "sample.json"
    if not prior.exists():
        return {}
    try:
        data = json.loads(prior.read_text(encoding="utf-8"))
        return (data.get("metrics") or {}).get("timing") or {}
    except (json.JSONDecodeError, OSError):
        return {}


# --------------------------------------------------------------------------------------
# 合成样本（真值切点精确可知）
# --------------------------------------------------------------------------------------
SAFE_TEXT_POOL = [
    "LIMITED OFFER", "NEW ARRIVAL", "STEP 01", "STEP 02", "STEP 03", "STEP 04",
    "STEP 05", "STEP 06", "STEP 07", "STEP 08", "SOLD 1024", "RESTOCK",
]


def _safe_text(text: str) -> str:
    """drawtext 对 % 和裸冒号敏感（ffmpeg 9 里 '%' 直接让滤镜报 Invalid argument），统一剔除。"""
    for ch in ("%", ":", "\\", "'", '"'):
        text = text.replace(ch, " ")
    return text


def _drawtext(text: str, size: int, x: str, y: str, color: str = "white", enable: str = "") -> str:
    font = FONT_CANDIDATES[0]
    part = ("drawtext=fontfile='%s':text='%s':fontsize=%d:fontcolor=%s:x=%s:y=%s"
            % (font, _safe_text(text), size, color, x, y))
    if enable:
        part += ":enable='%s'" % enable
    return part


def build_synth(work: Path, ffmpeg: str, defs: list[dict], force: bool = False) -> None:
    """生成合成样本。已存在且非空则跳过，保证可重复运行。"""
    outdir = work / "synth"
    outdir.mkdir(parents=True, exist_ok=True)

    for d in defs:
        if not d.get("synthetic"):
            continue
        target = outdir / (d["id"] + ".mp4")
        d["work_path"] = str(target)
        if target.exists() and target.stat().st_size > 10000 and not force:
            continue
        kind = d["synth_kind"]
        if kind.startswith("real_slice"):
            continue  # 依赖真实样本拷贝，另行生成
        if kind.startswith("ui_multi"):
            _build_ui_multi(ffmpeg, target, palette="lo" if kind.endswith("_lo") else "hi")
        elif kind == "ui_onetake":
            _build_ui_onetake(ffmpeg, target)
        elif kind == "subs_dense":
            _build_subs_dense(ffmpeg, target)
        else:
            die("未知合成类型: " + kind)
        if not target.exists() or target.stat().st_size < 10000:
            die("合成失败: " + str(target))


def _enc(img_args):
    return (["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-r", "30", "-g", "30", "-c:a", "aac", "-b:a", "64k", "-ar", "44100", "-shortest"] + img_args)


def _build_ui_multi(ffmpeg: str, target: Path, palette: str = "hi") -> None:
    """8 段 × 3s 界面动效：不同底色 + 大标题 + 段内平移的色块。段边界就是真值切点。

    drawbox 的 x/y 在 init 阶段就会被求值（t 尚不可用，直接 -22），所以运动元素一律
    用 overlay 叠（overlay 的 x/y 是真·逐帧表达式）。
    palette=hi：明暗/色相强对比（等同"明显的硬切"）；palette=lo：同一暗色调内的低对比切换。
    """
    if palette == "hi":
        colors = ["0xF2F2F2", "0x0E1621", "0xFFD166", "0x12263A", "0xE4572E", "0x1A1A2A", "0x5BC0EB", "0x101418"]
    else:
        colors = ["0x12263A", "0x2E1F3F", "0x1F3A2E", "0x3A2A1F", "0x1F2F3A", "0x33203A", "0x203A33", "0x3A2030"]
    n = 8
    seg_dir = target.parent / ("_seg_" + target.stem)
    seg_dir.mkdir(parents=True, exist_ok=True)
    segs = []
    for i, c in enumerate(colors):
        seg = seg_dir / ("seg%02d.mp4" % (i + 1))
        title = "STEP %02d" % (i + 1)
        # 亮底配黑字，暗底配白字，保证证据图里读得出来
        lum = int(c[2:4], 16) * 0.299 + int(c[4:6], 16) * 0.587 + int(c[6:8], 16) * 0.114
        tcolor = "black" if lum > 140 else "white"
        subcolor = "0x8B4513" if lum > 140 else "0xFFD166"
        graph = (
            "[0:v]" + _drawtext(title, 150, "(w-tw)/2", "(h-th)/2-120", tcolor)
            + "," + _drawtext("UI MOTION DEMO %02d" % (i + 1), 54, "(w-tw)/2", "(h-th)/2+80", subcolor) + "[bg];"
            "[bg][1:v]overlay=x='mod(t*420,760)':y='300+120*sin(t*2)':shortest=1[o1];"
            "[o1][2:v]overlay=x='90+mod(t*260,700)':y=1500:shortest=1[v]"
        )
        args = [ffmpeg, "-y", "-hide_banner", "-v", "error",
                "-f", "lavfi", "-i", "color=c=%s:s=1080x1920:r=30:d=3" % c,
                "-f", "lavfi", "-i", "color=c=0x5BC0EB@0.85:s=320x320:r=30:d=3",
                "-f", "lavfi", "-i", "color=c=white@0.9:s=320x26:r=30:d=3",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-filter_complex", graph, "-map", "[v]", "-map", "3:a"] + _enc([]) + [str(seg)]
        rc, out, err, _ = run(args, timeout=600)
        if rc != 0 or not seg.exists():
            die("合成 ui_multi 段 %d 失败: %s" % (i + 1, err[-600:]))
        segs.append(seg)
    lst = seg_dir / "list.txt"
    lst.write_text("".join("file '%s'\n" % str(s).replace("\\", "/") for s in segs), encoding="utf-8")
    rc, out, err, _ = run([ffmpeg, "-y", "-hide_banner", "-v", "error", "-f", "concat", "-safe", "0",
                           "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(target)], timeout=600)
    if rc != 0:
        die("合成 ui_multi 拼接失败: " + err[-800:])
    shutil.rmtree(seg_dir, ignore_errors=True)


def _build_ui_onetake(ffmpeg: str, target: Path) -> None:
    """单镜 12s：元素持续运动 + 数字 4 段跳变，没有任何换镜 → 真值 0 切点。"""
    graph = (
        "[0:v]" + _drawtext("DASHBOARD", 120, "(w-tw)/2", "180", "white")
        + "," + _drawtext("T-0001", 64, "120", "360", "0xFFD166", "between(t,0,3)")
        + "," + _drawtext("T-0002", 64, "120", "360", "0xFFD166", "between(t,3,6)")
        + "," + _drawtext("T-0003", 64, "120", "360", "0xFFD166", "between(t,6,9)")
        + "," + _drawtext("T-0004", 64, "120", "360", "0xFFD166", "between(t,9,12)")
        + "[bg];"
        # 慢速横扫亮带 + 环形移动方块 + 进度条：都只是运动，不是切镜
        "[bg][1:v]overlay=x='mod(t*180,1080)':y=0:shortest=1[o1];"
        "[o1][2:v]overlay=x='(W-w)/2+300*sin(t*1.3)':y='(H-h)/2+300*cos(t*0.9)':shortest=1[o2];"
        "[o2][3:v]overlay=x='100+mod(t*90,880)':y=1600:shortest=1[v]"
    )
    args = [ffmpeg, "-y", "-hide_banner", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x0E1621:s=1080x1920:r=30:d=12",
            "-f", "lavfi", "-i", "color=c=0x5BC0EB@0.55:s=140x1920:r=30:d=12",
            "-f", "lavfi", "-i", "color=c=0xE4572E@0.9:s=260x260:r=30:d=12",
            "-f", "lavfi", "-i", "color=c=white@0.9:s=200x20:r=30:d=12",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex", graph, "-map", "[v]", "-map", "4:a"] + _enc([]) + [str(target)]
    rc, out, err, _ = run(args, timeout=600)
    if rc != 0:
        die("合成 ui_onetake 失败: " + err[-800:])


def _sub_cues(duration: float, step: float = 0.6):
    """20 条左右的中英混排字幕，每 step 秒换一次。"""
    words = [
        "限时特惠 今日必抢", "OFFER 50 OFF", "点左下角 小黄车", "ONLY TODAY",
        "到手价 十九块九", "SOLD 1024", "库存告急 只剩 3 件", "RESTOCK NOW",
        "主播同款 现货速发", "FREE SHIPPING", "买一送一 限时 24 小时", "NEW ARRIVAL",
        "七天无理由 退换", "5 STAR REVIEW", "已售 3000 加", "BEST SELLER",
        "关注领券 立减 5 元", "COUPON CODE", "拍下备注 加急", "SHIP TODAY",
    ]
    cues = []
    t = 0.2
    i = 0
    while t < duration - 0.8:
        cues.append((t, min(t + step, duration), words[i % len(words)]))
        t += step
        i += 1
    return cues


def _subs_filter(duration: float, size: int = 46) -> str:
    parts = []
    for idx, (a, b, text) in enumerate(_sub_cues(duration)):
        parts.append(_drawtext(text, size, "(w-tw)/2", "h-th-260", "white",
                               "between(t,%.2f,%.2f)" % (a, b)))
        # 字幕底条，跟着每条字幕出现/消失（drawbox 里取输入尺寸要用 iw/ih，h/w 是盒子自身尺寸）
        parts.append("drawbox=x=60:y=ih-330:w=iw-120:h=110:color=black@0.55:t=fill:enable='between(t,%.2f,%.2f)'" % (a, b))
    # 3 个贴纸：按 0.9s 节奏来回闪，模拟贴纸层
    for k, (x, y) in enumerate([(80, 240), (760, 700), (420, 1250)]):
        parts.append("drawbox=x=%d:y=%d:w=220:h=220:color=0xE4572E@0.8:t=fill:enable='between(t,%.1f,%.1f)'"
                     % (x, y, 1.0 + k * 0.7, 1.9 + k * 0.7))
        parts.append("drawbox=x=%d:y=%d:w=220:h=220:color=0x5BC0EB@0.8:t=fill:enable='between(t,%.1f,%.1f)'"
                     % (x, y, 5.5 + k * 0.6, 6.4 + k * 0.6))
    return ",".join(parts)


def _build_subs_dense(ffmpeg: str, target: Path) -> None:
    """单镜 12s 静态底图 + 密集字幕 + 贴纸 → 真值 0 切点。"""
    vf = build_static_base_filter() + "," + _subs_filter(12.0)
    args = [ffmpeg, "-y", "-hide_banner", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x1A1A22:s=1080x1920:r=30:d=12",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-vf", vf, "-map", "0:v", "-map", "1:a"] + _enc([]) + [str(target)]
    rc, out, err, _ = run(args, timeout=600)
    if rc != 0:
        die("合成 subs_dense 失败: " + err[-800:])


def build_static_base_filter() -> str:
    """一个"不动的主体"：色块 + 固定标题，画面本身没有任何换镜。"""
    return ",".join([
        "drawbox=x=140:y=560:w=800:h=800:color=0x2C3E50@1.0:t=fill",
        _drawtext("PRODUCT", 96, "(w-tw)/2", "880", "white"),
        _drawtext("DEMO CARD", 52, "(w-tw)/2", "1000", "0xFFD166"),
    ])


def build_real_slices(work: Path, ffmpeg: str, defs: list[dict], force: bool = False) -> None:
    """s2 的 [6s,18s] 切片：裸片 + 烧字幕版，用于字幕干扰的差分对照。"""
    by_id = {d["id"]: d for d in defs}
    for d in defs:
        if not d.get("synth_kind", "").startswith("real_slice"):
            continue
        target = work / "synth" / (d["id"] + ".mp4")
        d["work_path"] = str(target)
        if target.exists() and target.stat().st_size > 10000 and not force:
            continue
        src = by_id.get(d["slice_from"])
        if not src or not src.get("work_path"):
            die("切片源缺失: " + d["slice_from"])
        ss = float(d.get("slice_start", 0.0))
        dur = float(d.get("duration", 12.0))
        base = [ffmpeg, "-y", "-hide_banner", "-v", "error",
                "-ss", "%.3f" % ss, "-t", "%.3f" % dur, "-i", src["work_path"]]
        if d["synth_kind"] == "real_slice_bare":
            args = base + ["-vf", "scale=1080:1920:flags=bicubic"] + _enc([]) + [str(target)]
        else:
            args = base + ["-vf", "scale=1080:1920:flags=bicubic," + _subs_filter(dur)] + _enc([]) + [str(target)]
        rc, out, err, _ = run(args, timeout=600)
        if rc != 0:
            die("切片失败 %s: %s" % (d["id"], err[-800:]))


# --------------------------------------------------------------------------------------
# 两套拆镜
# --------------------------------------------------------------------------------------
def scdet_curve(ffmpeg: str, video: Path, duration: float) -> dict:
    """第三方标尺：ffmpeg `scdet` 的逐帧 scene-change 分数。

    它不依赖九日与 rea-video 的阈值。三条实测到的口径必须写清楚，否则数字会被误读：
    1. **分数是片内自适应归一化的，跨片不可比**：合成明暗切变的换镜能到 30~70 分，
       而真实混剪片 s2 全片最高只有 23.96 分、p95 只有 4.4 分。所以不设全局阈值。
    2. **与分辨率几乎无关**（实测同一片 160 宽与原始分辨率分数差 <1%），
       但**与九日 `select` 滤镜里的 `scene` 变量不是同一刻度**（s2 切点 scdet 20~24 分，
       九日 scene 却越过 0.3 阈值命中），两者只是同属 ffmpeg 的 scene detection 家族，
       不能做线性换算，所以本尺对九日只能算"同族弱偏向"，对 rea-video 是独立第三方。
    3. 因此只在**片内**用"P99 + 相对局部中位数"找峰，峰只用来定位强不连续处。
    """
    rc, out, err, elapsed = run([ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(video),
                                 "-an", "-sn", "-vf", "scdet=t=0", "-f", "null", "-"], timeout=900)
    rows = []
    for line in err.splitlines():
        if "lavfi.scd.score" not in line:
            continue
        try:
            score = float(line.split("lavfi.scd.score:")[1].split(",")[0])
            t = float(line.split("lavfi.scd.time:")[1].split()[0])
        except (IndexError, ValueError):
            continue
        rows.append((round(t, 3), round(score, 3)))
    if rc != 0 or not rows:
        return {"ok": False, "elapsed": round(elapsed, 3), "n": 0, "error": err[-300:]}
    scores = sorted(s for _t, s in rows)
    q = lambda p: round(scores[min(len(scores) - 1, int(len(scores) * p))], 3)  # noqa: E731
    p50, p90, p99 = q(0.50), q(0.90), q(0.99)
    # 峰：局部极大 + ≥P99 + 与已选峰间隔 ≥0.35s
    peaks = []
    for i, (t, s) in enumerate(rows):
        if s < p99 or s <= 0.01:
            continue
        prev_s = rows[i - 1][1] if i else 0.0
        next_s = rows[i + 1][1] if i + 1 < len(rows) else 0.0
        if s < prev_s or s < next_s:
            continue
        if peaks and t - peaks[-1][0] < 0.35:
            if s > peaks[-1][1]:
                peaks[-1] = (t, s)
            continue
        peaks.append((t, s))
    top = sorted(rows, key=lambda r: -r[1])[:12]
    return {
        "ok": True, "elapsed": round(elapsed, 3), "n_frames": len(rows),
        "p50": p50, "p90": p90, "p99": p99, "max": round(scores[-1], 3),
        "peaks_p99": [{"t": t, "score": s} for t, s in peaks],
        "n_peaks": len(peaks),
        "top12": [{"t": t, "score": s} for t, s in sorted(top)],
        "curve": rows if len(rows) <= 2000 else [r for r in rows if r[1] >= p90],
    }


def nearest_scdet(curve: list, t: float, window: float = 0.2) -> dict | None:
    """取 t 附近（±window）的最大 scdet 分数，给出"片内分位 + 相对局部中位数倍数"。"""
    if not curve:
        return None
    cand = [(tt, s) for tt, s in curve if abs(tt - t) <= window]
    if not cand:
        cand = [(tt, s) for tt, s in curve if abs(tt - t) <= 0.5]
    if not cand:
        return None
    tt, s = max(cand, key=lambda c: c[1])
    all_scores = sorted(x[1] for x in curve)
    below = sum(1 for x in all_scores if x <= s)
    pct = round(below / len(all_scores), 4)
    local = [x[1] for x in curve if 0.25 < abs(x[0] - t) <= 1.0]
    local_med = round(statistics.median(local), 3) if local else 0.0
    ratio = round(s / local_med, 2) if local_med > 0.01 else None
    return {"t": tt, "score": s, "percentile": pct, "local_median": local_med,
            "ratio_to_local": ratio,
            "verdict_machine": ("scdet 强峰" if pct >= 0.99 and (ratio or 0) >= 3.0
                                else "scdet 弱峰" if pct >= 0.97 else "scdet 无峰")}


def run_jiuri(python: str, backend: Path, video: Path, duration: float, cwd: Path) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    rc, out, err, elapsed = run([python, "-c", JIURI_RUNNER_SRC, str(backend), str(video), "%.3f" % duration],
                                cwd=cwd, env=env, timeout=900)
    rec = {"exit_code": rc, "wall_elapsed": round(elapsed, 3), "stderr_tail": err[-1500:] if err else ""}
    payload = None
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if payload is None:
        rec.update({"ok": False, "error": "九日 runner 未返回 JSON", "stdout_tail": out[-1500:]})
        return rec
    rec.update(payload)
    shots = payload.get("shots") or []
    rec["shot_count"] = len(shots)
    rec["cuts_product"] = [round(float(s["start"]), 3) for s in shots[1:]]
    rec["cuts_raw"] = payload.get("raw_cuts") or []
    return rec


def run_rea(python: str, repo: Path, video: Path, out_dir: Path, flags: list[str], cwd: Path,
            log_dir: Path, tag: str, reuse: bool = True) -> dict:
    breakdown = out_dir / "breakdown.json"
    timing_file = out_dir / "_run_timing.json"
    rec = {"out_dir": str(out_dir), "flags": flags}
    if reuse and breakdown.exists() and breakdown.stat().st_size > 1000:
        rc, elapsed = 0, 0.0
        rec["reused"] = True
        # 复用产物时把上一轮的耗时从 sidecar 读回来，避免"复跑"把 RTF 抹成 0
        if timing_file.exists():
            try:
                side = json.loads(timing_file.read_text(encoding="utf-8"))
                elapsed = float(side.get("elapsed") or 0.0)
                rc = int(side.get("exit_code") or 0)
            except (json.JSONDecodeError, OSError, ValueError):
                pass
    else:
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        args = [python, "-m", "rea_video", "decompose", str(video), "-o", str(out_dir)] + flags
        rc, out, err, elapsed = run(args, cwd=cwd, env=env, timeout=1800)
        rec["reused"] = False
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / ("%s_%s.log" % (tag, "full" if "--no-packaging" not in flags else "nopkg"))).write_text(
            out + "\n=== STDERR ===\n" + err, encoding="utf-8")
        rec["stdout_tail"] = out[-2000:]
        rec["stderr_tail"] = err[-2000:]
        try:
            timing_file.write_text(json.dumps({"elapsed": round(elapsed, 3), "exit_code": rc,
                                               "flags": flags}), encoding="utf-8")
        except OSError:
            pass
    rec["exit_code"] = rc
    rec["elapsed"] = round(elapsed, 3)
    if not breakdown.exists():
        rec["ok"] = False
        rec["error"] = "breakdown.json 未生成"
        return rec
    b = json.loads(breakdown.read_text(encoding="utf-8"))
    shots = b.get("shots") or []
    rec["ok"] = True
    rec["shot_count"] = len(shots)
    rec["shots"] = [{"index": s.get("index"), "start": s.get("start"), "end": s.get("end"),
                     "duration": s.get("duration"), "transition_in": s.get("transition_in"),
                     "boundary_score": s.get("boundary_score")} for s in shots]
    rec["cuts"] = [round(float(s["start"]), 3) for s in shots[1:]]
    rec["cut_kinds"] = [s.get("transition_in") for s in shots[1:]]
    summary = b.get("summary") or {}
    rec["rea_summary"] = {
        "duration": summary.get("duration"),
        "shots": summary.get("shots"),
        "confidence": summary.get("confidence"),
        "production_mix": summary.get("production_mix"),
        "overlay_kinds": summary.get("overlay_kinds"),
        "transitions": summary.get("transitions"),
        "avg_shot_s": summary.get("avg_shot_s"),
    }
    src = b.get("source") or {}
    rec["source"] = {k: src.get(k) for k in ("width", "height", "fps", "duration", "has_audio", "aspect_ratio")}
    # 降级痕迹：哪些产物因路径/依赖问题缺失
    degraded = []
    if not (out_dir / "storyboard.jpg").exists():
        degraded.append("storyboard.jpg 缺失")
    shots_dir = out_dir / "shots"
    if not shots_dir.exists():
        degraded.append("shots/ 目录缺失")
    else:
        missing = [s["index"] for s in rec["shots"]
                   if not (shots_dir / ("shot_%03d.jpg" % int(s["index"] or 0))).exists()]
        if missing:
            degraded.append("镜头故事板缺失: %s" % missing[:10])
    rec["degraded"] = degraded
    return rec


# --------------------------------------------------------------------------------------
# 指标
# --------------------------------------------------------------------------------------
def match_cuts(a: list[float], b: list[float], tol: float = TOL) -> dict:
    """把 a 的每个切点匹配到 b 最近切点，|Δ|≤tol 记为命中。返回精确率/召回率/F1。"""
    a = sorted(float(x) for x in a)
    b = sorted(float(x) for x in b)
    hit_a, hit_b = [], []
    pairs = []
    for t in a:
        if not b:
            break
        j = min(range(len(b)), key=lambda k: abs(b[k] - t))
        if abs(b[j] - t) <= tol:
            hit_a.append(t)
            hit_b.append(b[j])
            pairs.append({"a": round(t, 3), "b": round(b[j], 3), "delta": round(b[j] - t, 3)})
    p = len(hit_a) / len(a) if a else (0.0 if b else 1.0)
    r = len(hit_b) / len(b) if b else (0.0 if a else 1.0)
    f1 = (2 * p * r / (p + r)) if (p + r) else 0.0
    matched_b_set = set(hit_b)
    return {
        "n_a": len(a), "n_b": len(b),
        "matched": len(hit_a),
        "precision": round(p, 4), "recall": round(r, 4), "f1": round(f1, 4),
        "only_a": [round(t, 3) for t in a if t not in set(hit_a)],
        "only_b": [round(t, 3) for t in b if t not in matched_b_set],
        "pairs": pairs,
        "mean_abs_delta": round(statistics.fmean([abs(p_["delta"]) for p_ in pairs]), 3) if pairs else None,
    }


def truth_metrics(cuts: list[float], truth: list[float] | None, tol: float = TOL) -> dict | None:
    """有真值时：以真值为基准算精确率/召回率/F1，并列出误检、漏检。"""
    if truth is None:
        return None
    m = match_cuts(cuts, truth, tol)
    # match_cuts(a=cuts, b=truth): precision = 命中/检出 = 检测到的真切点比例；recall = 命中/真值
    return {
        "n_detected": m["n_a"], "n_truth": m["n_b"],
        "true_positive": m["matched"],
        "precision": m["precision"], "recall": m["recall"], "f1": m["f1"],
        "false_positive": m["only_a"],      # 检测出来但真值里没有 → 过切
        "missed": m["only_b"],              # 真值里有但没检测到 → 漏切
    }


def shot_stats(shots: list[dict]) -> dict:
    durs = [float(s.get("duration") or (float(s.get("end", 0)) - float(s.get("start", 0)))) for s in shots]
    durs = [d for d in durs if d > 0]
    if not durs:
        return {"n": 0, "mean": None, "median": None, "max": None, "min": None}
    return {
        "n": len(durs),
        "mean": round(statistics.fmean(durs), 3),
        "median": round(statistics.median(durs), 3),
        "max": round(max(durs), 3),
        "min": round(min(durs), 3),
        "std": round(statistics.pstdev(durs), 3) if len(durs) > 1 else 0.0,
    }


def coverage(shots: list[dict], duration: float) -> float | None:
    if not duration or duration <= 0 or not shots:
        return None
    covered = 0.0
    for s in shots:
        a = max(0.0, float(s.get("start") or 0.0))
        b = min(duration, float(s.get("end") or 0.0))
        if b > a:
            covered += b - a
    return round(covered / duration, 4)


def detect_overcut_undercut(shots: list[dict], truth: list[float] | None) -> list[str]:
    """把"过切/漏切"翻译成可读的判断（只在有真值时）。"""
    if truth is None:
        return []
    tm = truth_metrics([round(float(s["start"]), 3) for s in shots[1:]], truth)
    notes = []
    if tm["false_positive"]:
        notes.append("过切候选 %d 处: %s" % (len(tm["false_positive"]), tm["false_positive"]))
    if tm["missed"]:
        notes.append("漏切 %d 处: %s" % (len(tm["missed"]), tm["missed"]))
    return notes


def shadowed_shots(shots: list[dict]) -> list[dict]:
    """可疑的"被切开"痕迹：内部边界很贴近但不是切点的场景，这里只上报极短镜以供人工看。"""
    out = []
    for s in shots:
        d = float(s.get("duration") or 0)
        if 0 < d < 0.6:
            out.append({"start": s.get("start"), "end": s.get("end"), "duration": round(d, 3)})
    return out


# --------------------------------------------------------------------------------------
# 证据：争议切点前后各 3 帧对照墙
# --------------------------------------------------------------------------------------
def grab_frame(ffmpeg: str, video: Path, t: float, out_png: Path, width: int = 360, height: int = 640) -> bool:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    args = [ffmpeg, "-y", "-hide_banner", "-v", "error",
            "-ss", "%.3f" % max(0.0, t), "-i", str(video),
            "-frames:v", "1", "-update", "1",
            "-vf", "scale=%d:%d" % (width, height), str(out_png)]
    rc, out, err, _ = run(args, timeout=180)
    return rc == 0 and out_png.exists() and out_png.stat().st_size > 1000


def build_wall(ffmpeg: str, cells: list[Path], labels: list[str], out_png: Path) -> bool:
    """3 列 × 2 行：上排=切点前 3 帧，下排=切点后 3 帧。标签必须 ASCII。"""
    n = len(cells)
    if n != 6:
        return False
    font = FONT_CANDIDATES[0]
    cw, ch = 360, 640
    parts = []
    for i, (cell, label) in enumerate(zip(cells, labels)):
        parts.append("[%d:v]scale=%d:%d,drawtext=fontfile='%s':text='%s':fontcolor=yellow:fontsize=26:"
                     "x=8:y=8,pad=%d:%d:0:28:color=black[t%d];"
                     % (i, cw, ch, font, label, cw, ch + 28, i))
    graph = "".join(parts) + "".join("[t%d]" % i for i in range(n)) + "concat=n=%d:v=1:a=0,tile=3x2[v]" % n
    args = [ffmpeg, "-y", "-hide_banner", "-v", "error"]
    for cell in cells:
        args += ["-i", str(cell)]
    args += ["-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-update", "1", str(out_png)]
    rc, out, err, _ = run(args, timeout=300)
    if rc != 0 or not out_png.exists() or out_png.stat().st_size < 2000:
        if err:
            print("      wall 失败: " + " | ".join(err.strip().splitlines()[-2:]), file=sys.stderr)
        return False
    return True


def pick_disputes(jiu: dict, rea: dict, duration: float, limit: int) -> list[dict]:
    """挑争议切点：优先"只有一边检出"的时刻（匹配意义最模糊），其次时间差异大的配对。"""
    j = jiu.get("cuts_product") or []
    r = rea.get("cuts") or []
    m = match_cuts(j, r)
    cands = []
    for t in m["only_b"]:                    # 只有 rea-video 有 → 可能漏切(九日) 或 过切(rea)
        cands.append({"t": t, "kind": "only_rea", "why": "九日未检出", "side": "rea"})
    for t in m["only_a"]:                    # 只有九日有 → 九日过切？还是 rea 漏检？
        cands.append({"t": t, "kind": "only_jiuri", "why": "rea-video 未检出", "side": "jiuri"})
    for pair in m["pairs"]:
        if abs(pair["delta"]) >= 0.12:       # 两边都检出但时间偏得多的
            cands.append({"t": round(pair["b"], 3), "kind": "offset",
                          "why": "两侧切点相差 %.2fs" % pair["delta"], "side": "both"})
    cands.sort(key=lambda c: (0 if c["kind"] != "offset" else 1, c["t"]))
    picked, seen = [], []
    for c in cands:
        if any(abs(c["t"] - t) < 0.35 for t in seen):
            continue
        if c["t"] < 0.5 or c["t"] > duration - 0.5:
            continue
        picked.append(c)
        seen.append(c["t"])
        if len(picked) >= limit:
            break
    return picked


def _thumb_gray(png: Path, size=(64, 36)):
    """用 PIL 读帧缩略图（PIL 走 unicode 路径，不像 cv2.imread 只认 ANSI）。"""
    from PIL import Image
    import numpy as np

    with Image.open(str(png)) as im:
        return np.asarray(im.convert("L").resize(size), dtype=np.float32)


def frame_diff(png_a: Path, png_b: Path) -> dict:
    """两帧的客观差异：平均绝对差（0-255）与灰度直方图 Bhattacharyya 距离（0-1）。"""
    import numpy as np

    a, b = _thumb_gray(png_a), _thumb_gray(png_b)
    mafd = float(np.abs(a - b).mean())
    ha = np.histogram(a, bins=32, range=(0, 256))[0].astype(np.float32)
    hb = np.histogram(b, bins=32, range=(0, 256))[0].astype(np.float32)
    ha /= max(1.0, ha.sum())
    hb /= max(1.0, hb.sum())
    bc = float(np.sqrt(ha * hb).sum())
    return {"mafd": round(mafd, 3), "hist_bc": round(1.0 - bc, 4)}


def score_wall(cells: list[Path]) -> dict:
    """切点强度：跨切点差异 / 行内相邻差异。真硬切应出现明显尖峰(ratio 远大于 1)。"""
    if len(cells) != 6:
        return {}
    within = [frame_diff(cells[i], cells[i + 1]) for i in (0, 1, 3, 4)]
    cross = frame_diff(cells[2], cells[3])          # b3(t-0.12) → a1(t+0.05)
    w_mafd = statistics.fmean([w["mafd"] for w in within]) if within else 0.0
    ratio = round(cross["mafd"] / w_mafd, 2) if w_mafd > 0.05 else None
    return {
        "cross_mafd": cross["mafd"], "cross_hist_bc": cross["hist_bc"],
        "within_mafd_mean": round(w_mafd, 3),
        "within_mafd_max": round(max((w["mafd"] for w in within), default=0.0), 3),
        "ratio": ratio,
        # 只看数字的判定，供报告引用；阈值经验取自 black→white 硬切(mafd≈235)与同镜内运动(mafd<12)
        "verdict_machine": ("强切点" if (cross["mafd"] >= 25 and (ratio or 0) >= 3.0)
                            else "疑似切点" if cross["mafd"] >= 12
                            else "无明显切点"),
    }


def make_evidence(ffmpeg: str, video: Path, sample_id: str, disputes: list[dict],
                  out_root: Path, duration: float) -> list[dict]:
    sdir = out_root / ("eval-" + sample_id)
    sdir.mkdir(parents=True, exist_ok=True)
    made = []
    for k, d in enumerate(disputes, start=1):
        t = d["t"]
        cells, labels = [], []
        for off, code in WALL_CELLS:
            tt = min(max(0.0, t + off), max(0.0, duration - 0.05))
            png = sdir / ("_frame_%02d_%s.png" % (k, code))
            if not grab_frame(ffmpeg, video, tt, png):
                continue
            cells.append(png)
            labels.append("%s %.2fs" % (code, tt))
        if len(cells) != 6:
            continue
        metrics = score_wall(cells)
        wall = sdir / ("dispute_%02d_t%05.2f_%s.png" % (k, t, d["kind"]))
        ok = build_wall(ffmpeg, cells, labels, wall)
        for c in cells:
            try:
                c.unlink()
            except OSError:
                pass
        if ok:
            made.append({"index": k, "t": round(t, 3), "kind": d["kind"], "why": d["why"],
                         "wall": wall.name, "bytes": wall.stat().st_size,
                         "frame_metrics": metrics})
    return made


# --------------------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="九日拆镜 vs rea-video 拆镜 对比评测")
    ap.add_argument("--work", default=str(Path(os.environ.get("TEMP", ".")) / "rea_p1_eval"),
                    help="ASCII 工作目录（real 样本拷贝、rea 输出、日志）；含非 ASCII 会直接报错")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent
                                         / "docs" / "evidence" / "reference-analysis"))
    ap.add_argument("--rea-repo", default=r"D:\新\_repos\rea-video-audit")
    ap.add_argument("--jiuri-backend", default=str(Path(__file__).resolve().parent.parent / "backend"))
    ap.add_argument("--sample-root", default=REAL_ROOT)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--samples", default="", help="自定义样本清单 JSON（覆盖内置矩阵）")
    ap.add_argument("--only", default="", help="只跑这些 id，逗号分隔")
    ap.add_argument("--make-synth", action="store_true", help="生成合成样本（缺失时）")
    ap.add_argument("--force-synth", action="store_true", help="强制重建合成样本")
    ap.add_argument("--evidence", action="store_true", help="抽争议切点对照墙")
    ap.add_argument("--reuse-evidence", action="store_true",
                    help="复用上一轮已生成的对照墙（只重算指标/表格，不重新抽帧）")
    ap.add_argument("--evidence-per-sample", type=int, default=8)
    ap.add_argument("--resume", action="store_true", help="复用已有 rea 产物，只重算指标")
    ap.add_argument("--skip-rea", action="store_true", help="不跑 rea-video（只跑九日/重算指标）")
    ap.add_argument("--skip-nopkg", action="store_true", help="不跑 --no-packaging 对照")
    ap.add_argument("--tol", type=float, default=TOL)
    args = ap.parse_args(argv)

    work = Path(args.work).resolve()
    out_root = Path(args.out).resolve()
    repo = Path(args.rea_repo).resolve()
    backend = Path(args.jiuri_backend).resolve()

    if not is_ascii(str(work)):
        die("工作目录必须是纯 ASCII 路径（rea-video 用 cv2.imread 读自己写的 jpg，"
            "Windows 下中文路径会静默丢产物）: " + str(work))
    for label, p in (("rea-repo", repo), ("jiuri-backend", backend)):
        if not p.exists():
            die("%s 不存在: %s" % (label, p))

    ffmpeg = find_tool(FFMPEG_CANDIDATES) or die("找不到 ffmpeg")
    ffprobe = find_tool(FFPROBE_CANDIDATES) or die("找不到 ffprobe")

    defs = list(SAMPLE_DEFS)
    if args.samples:
        defs = json.loads(Path(args.samples).read_text(encoding="utf-8"))
    if args.only:
        keep = {x.strip() for x in args.only.split(",") if x.strip()}
        defs = [d for d in defs if d["id"] in keep]
        if not defs:
            die("--only 没匹配到样本")

    work.mkdir(parents=True, exist_ok=True)
    for sub in ("in", "synth", "runs", "log"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)

    print("ffmpeg   : " + ffmpeg)
    print("python   : " + args.python)
    print("work     : " + str(work))
    print("evidence : " + str(out_root))
    print("samples  : %d" % len(defs))

    # ---- 1) 样本准备 ---------------------------------------------------------------
    for d in defs:
        if d.get("synthetic"):
            continue
        src = Path(args.sample_root) / d["source"] if d.get("from_real_root") else Path(d["source"])
        if not src.exists():
            die("源样本不存在: " + str(src))
        dst = work / "in" / (d["id"] + src.suffix.lower())
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        d["work_path"] = str(dst)
        d["origin_path"] = str(src)
        d["src_sha256_head"] = sha256_head(src)

    if args.make_synth or args.force_synth:
        print("[样本] 生成合成样本 ...")
        build_synth(work, ffmpeg, defs, force=args.force_synth)
        build_real_slices(work, ffmpeg, defs, force=args.force_synth)
    else:
        for d in defs:
            if d.get("synthetic"):
                d["work_path"] = str(work / "synth" / (d["id"] + ".mp4"))
                if not Path(d["work_path"]).exists():
                    print("[警告] 合成样本缺失（加 --make-synth 生成）: " + d["id"])

    # ---- 2) 逐样本跑两套 ------------------------------------------------------------
    results = []
    for idx, d in enumerate(defs, start=1):
        sid = d["id"]
        video = Path(d.get("work_path") or "")
        if not video.exists():
            print("[%d/%d] %s 跳过：视频不存在" % (idx, len(defs), sid))
            continue
        print("\n[%d/%d] %s  (%s)" % (idx, len(defs), sid, d.get("cls")))
        info = ffprobe_info(ffprobe, video)
        dur = info["duration"]
        rec = {
            "id": sid, "cls": d.get("cls"), "synthetic": bool(d.get("synthetic")),
            "note": d.get("note", ""), "origin_path": d.get("origin_path"),
            "work_path": str(video), "src_sha256_head": d.get("src_sha256_head"),
            "truth_cuts": d.get("truth_cuts"), "media": info,
        }
        print("      media: %dx%d %.2ffps %.2fs audio=%s" % (info["width"], info["height"],
                                                            info["fps"], dur, info["has_audio"]))

        jiu = run_jiuri(args.python, backend, video, dur, cwd=work)
        rec["jiuri"] = jiu
        print("      九日 : shots=%s cuts_product=%d cuts_raw=%d method=%s 耗时=%.2fs rc=%s"
              % (jiu.get("shot_count"), len(jiu.get("cuts_product") or []),
                 len(jiu.get("cuts_raw") or []), jiu.get("method"), jiu.get("product_elapsed") or -1,
                 jiu.get("exit_code")))

        if args.skip_rea:
            rea_full = {"ok": False, "skipped": True}
            rea_nopkg = {"ok": False, "skipped": True}
        else:
            prior = _prior_timing(out_root, sid)
            print("      rea  : 跑 decompose（离线模式）...")
            rea_full = run_rea(args.python, repo, video, work / "runs" / sid, list(REA_FLAGS_BASE),
                               cwd=work, log_dir=work / "log", tag=sid, reuse=args.resume)
            if rea_full.get("reused") and not rea_full.get("elapsed"):
                rea_full["elapsed"] = prior.get("rea_full_sec") or 0.0
            print("             shots=%s 耗时=%.2fs rc=%s%s"
                  % (rea_full.get("shot_count"), rea_full.get("elapsed") or -1, rea_full.get("exit_code"),
                     "  [reused]" if rea_full.get("reused") else ""))
            if args.skip_nopkg:
                rea_nopkg = {"ok": False, "skipped": True}
            else:
                rea_nopkg = run_rea(args.python, repo, video, work / "runs" / (sid + "_nopkg"),
                                    list(REA_FLAGS_BASE) + ["--no-packaging"],
                                    cwd=work, log_dir=work / "log", tag=sid, reuse=args.resume)
                if rea_nopkg.get("reused") and not rea_nopkg.get("elapsed"):
                    rea_nopkg["elapsed"] = prior.get("rea_nopkg_sec") or 0.0
                print("             --no-packaging: shots=%s 耗时=%.2fs"
                      % (rea_nopkg.get("shot_count"), rea_nopkg.get("elapsed") or -1))
        rec["rea_full"] = rea_full
        rec["rea_nopkg"] = rea_nopkg

        # ---- 3) 指标 ----
        jiu_cuts_p = jiu.get("cuts_product") or []
        jiu_cuts_r = jiu.get("cuts_raw") or []
        rea_cuts = rea_full.get("cuts") or []
        jiu_shots = jiu.get("shots") or []
        rea_shots = rea_full.get("shots") or []

        m_prod = match_cuts(jiu_cuts_p, rea_cuts, args.tol)
        m_raw = match_cuts(jiu_cuts_r, rea_cuts, args.tol)
        jiu_stats = shot_stats(jiu_shots)
        rea_stats = shot_stats(rea_shots)

        # 第三方标尺：ffmpeg scdet 的绝对分数（见 scdet_curve 的偏向说明）
        sc = scdet_curve(ffmpeg, video, dur)
        rec["scdet"] = sc
        sc_peaks = [p["t"] for p in sc.get("peaks_p99", [])] if sc.get("ok") else []
        m_jiu_vs_sc = match_cuts(jiu_cuts_p, sc_peaks, args.tol) if sc_peaks else None
        m_rea_vs_sc = match_cuts(rea_cuts, sc_peaks, args.tol) if sc_peaks else None
        print("      scdet: 片内 P99 峰 %d 个 (P50=%.3f max=%.2f) 耗时=%.2fs" % (len(sc_peaks), sc.get("p50") or 0.0, sc.get("max") or 0.0, sc.get("elapsed") or -1))

        metrics = {
            "tolerance": args.tol,
            "shots": {"jiuri": len(jiu_shots), "rea": len(rea_shots),
                      "rea_over_jiuri": round(len(rea_shots) / len(jiu_shots), 3) if jiu_shots else None,
                      "abs_diff": abs(len(rea_shots) - len(jiu_shots))},
            "cuts": {"jiuri_product": len(jiu_cuts_p), "jiuri_raw": len(jiu_cuts_r), "rea": len(rea_cuts)},
            "match_product_vs_rea": m_prod,
            "match_raw_vs_rea": m_raw,
            "coverage": {"jiuri": coverage(jiu_shots, dur), "rea": coverage(rea_shots, dur)},
            "shot_duration": {"jiuri": jiu_stats, "rea": rea_stats},
            "timing": {
                "jiuri_product_sec": jiu.get("product_elapsed"),
                "jiuri_raw_sec": jiu.get("raw_elapsed"),
                "rea_full_sec": rea_full.get("elapsed"),
                "rea_nopkg_sec": rea_nopkg.get("elapsed"),
                "scdet_sec": sc.get("elapsed"),
                "video_sec": round(dur, 3),
                "rea_rtf": round((rea_full.get("elapsed") or 0) / dur, 3) if dur and rea_full.get("elapsed") else None,
                "rea_nopkg_rtf": round((rea_nopkg.get("elapsed") or 0) / dur, 3) if dur and rea_nopkg.get("elapsed") else None,
                "jiuri_rtf": round((jiu.get("product_elapsed") or 0) / dur, 4) if dur else None,
            },
            "truth_vs_jiuri": truth_metrics(jiu_cuts_p, d.get("truth_cuts"), args.tol),
            "truth_vs_rea": truth_metrics(rea_cuts, d.get("truth_cuts"), args.tol),
            "jiuri_notes": detect_overcut_undercut(jiu_shots, d.get("truth_cuts")),
            "rea_notes": detect_overcut_undercut(rea_shots, d.get("truth_cuts")),
            "suspicious_short_shots": {"jiuri": shadowed_shots(jiu_shots), "rea": shadowed_shots(rea_shots)},
            "scdet": {
                "ok": sc.get("ok"), "n_peaks": len(sc_peaks), "peaks": sc.get("peaks_p99"), "p50": sc.get("p50"), "p90": sc.get("p90"), "p99": sc.get("p99"), "max": sc.get("max"),
                "top12": sc.get("top12"),
                "jiuri_vs_scdet": m_jiu_vs_sc and {k: m_jiu_vs_sc[k] for k in ("matched", "precision", "recall", "f1", "n_a", "n_b")},
                "rea_vs_scdet": m_rea_vs_sc and {k: m_rea_vs_sc[k] for k in ("matched", "precision", "recall", "f1", "n_a", "n_b")},
            },
        }
        rec["metrics"] = metrics

        # ---- 4) 证据墙 ----
        if args.evidence or args.reuse_evidence:
            prior_json = out_root / ("eval-" + sid) / "sample.json"
            if args.reuse_evidence and prior_json.exists():
                try:
                    prior = json.loads(prior_json.read_text(encoding="utf-8"))
                    rec["disputes"] = prior.get("disputes") or []
                    rec["evidence_walls"] = prior.get("evidence_walls") or []
                except (json.JSONDecodeError, OSError):
                    rec["disputes"], rec["evidence_walls"] = [], []
                print("      证据 : 复用上一轮 %d 张对照墙" % len(rec["evidence_walls"]))
            else:
                disputes = pick_disputes(jiu, rea_full, dur, args.evidence_per_sample)
                for dis in disputes:
                    dis["scdet"] = nearest_scdet(sc.get("curve") or [], dis["t"]) if sc.get("ok") else None
                rec["disputes"] = disputes
                made = make_evidence(ffmpeg, video, sid, disputes, out_root, dur)
                for item in made:
                    hit = next((x for x in disputes if abs(x["t"] - item["t"]) < 1e-6), None)
                    if hit:
                        item["scdet"] = hit.get("scdet")
                rec["evidence_walls"] = made
                print("      证据 : %d 张对照墙（争议切点 %d 处）" % (len(made), len(disputes)))

        sdir = out_root / ("eval-" + sid)
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "sample.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(rec)

    if not results:
        die("没有任何样本跑成功")

    # ---- 5) 汇总 ---------------------------------------------------------------------
    write_manifest(out_root, defs, results)
    write_csv(out_root, results)
    write_markdown(out_root, results)
    write_timings(out_root, results)
    (out_root / "metrics.json").write_text(json.dumps(
        {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "tolerance": args.tol,
         "samples": [{"id": r["id"], "cls": r["cls"], "synthetic": r["synthetic"],
                      "media": r["media"], "metrics": r["metrics"],
                      "rea_full_ok": r["rea_full"].get("ok"),
                      "rea_full_degraded": r["rea_full"].get("degraded"),
                      "jiuri_method": r["jiuri"].get("method"),
                      "jiuri_note": r["jiuri"].get("note")} for r in results]},
        ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n完成：%d 条样本" % len(results))
    print("汇总： " + str(out_root / "comparison.csv"))
    print("指标： " + str(out_root / "metrics.json"))
    return 0


def write_manifest(out_root: Path, defs: list[dict], results: list[dict]) -> None:
    rows = []
    by_id = {r["id"]: r for r in results}
    for d in defs:
        r = by_id.get(d["id"], {})
        media = r.get("media") or {}
        rows.append({
            "id": d["id"], "cls": d.get("cls"), "synthetic": bool(d.get("synthetic")),
            "file": Path(d.get("work_path") or "").name,
            "origin": d.get("origin_path") or ("ffmpeg 合成" if d.get("synthetic") else None),
            "duration_sec": media.get("duration"), "width": media.get("width"), "height": media.get("height"),
            "fps": media.get("fps"), "has_audio": media.get("has_audio"),
            "truth_cuts": d.get("truth_cuts"), "note": d.get("note", ""),
            "sha256_head": d.get("src_sha256_head"),
        })
    (out_root / "sample.manifest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")


CSV_FIELDS = [
    "id", "cls", "synthetic", "duration_sec", "resolution",
    "jiuri_shots", "rea_shots", "shot_ratio", "shot_abs_diff",
    "jiuri_cuts", "rea_cuts",
    "p_product", "r_product", "f1_product", "mean_abs_delta",
    "p_raw", "r_raw", "f1_raw",
    "cov_jiuri", "cov_rea",
    "jiuri_mean", "jiuri_median", "jiuri_max", "jiuri_min",
    "rea_mean", "rea_median", "rea_max", "rea_min",
    "jiuri_sec", "rea_sec", "rea_nopkg_sec", "rea_rtf", "jiuri_rtf",
    "truth_p_jiuri", "truth_r_jiuri", "truth_f1_jiuri",
    "truth_p_rea", "truth_r_rea", "truth_f1_rea",
    "scdet_peaks", "jiuri_vs_scdet_f1", "rea_vs_scdet_f1", "scdet_sec",
]


def _row(r: dict) -> dict:
    m = r["metrics"]
    mp, mr = m["match_product_vs_rea"], m["match_raw_vs_rea"]
    t = m["timing"]
    tvj = m["truth_vs_jiuri"] or {}
    tvr = m["truth_vs_rea"] or {}
    media = r["media"]
    return {
        "id": r["id"], "cls": r["cls"], "synthetic": r["synthetic"],
        "duration_sec": media["duration"],
        "resolution": "%dx%d" % (media["width"], media["height"]),
        "jiuri_shots": m["shots"]["jiuri"], "rea_shots": m["shots"]["rea"],
        "shot_ratio": m["shots"]["rea_over_jiuri"], "shot_abs_diff": m["shots"]["abs_diff"],
        "jiuri_cuts": m["cuts"]["jiuri_product"], "rea_cuts": m["cuts"]["rea"],
        "p_product": mp["precision"], "r_product": mp["recall"], "f1_product": mp["f1"],
        "mean_abs_delta": mp["mean_abs_delta"],
        "p_raw": mr["precision"], "r_raw": mr["recall"], "f1_raw": mr["f1"],
        "cov_jiuri": m["coverage"]["jiuri"], "cov_rea": m["coverage"]["rea"],
        "jiuri_mean": m["shot_duration"]["jiuri"]["mean"], "jiuri_median": m["shot_duration"]["jiuri"]["median"],
        "jiuri_max": m["shot_duration"]["jiuri"]["max"], "jiuri_min": m["shot_duration"]["jiuri"]["min"],
        "rea_mean": m["shot_duration"]["rea"]["mean"], "rea_median": m["shot_duration"]["rea"]["median"],
        "rea_max": m["shot_duration"]["rea"]["max"], "rea_min": m["shot_duration"]["rea"]["min"],
        "jiuri_sec": t["jiuri_product_sec"], "rea_sec": t["rea_full_sec"],
        "rea_nopkg_sec": t["rea_nopkg_sec"], "rea_rtf": t["rea_rtf"], "jiuri_rtf": t["jiuri_rtf"],
        "truth_p_jiuri": tvj.get("precision"), "truth_r_jiuri": tvj.get("recall"),
        "truth_f1_jiuri": tvj.get("f1"),
        "truth_p_rea": tvr.get("precision"), "truth_r_rea": tvr.get("recall"),
        "truth_f1_rea": tvr.get("f1"),
        "scdet_peaks": (m.get("scdet") or {}).get("n_peaks"),
        "jiuri_vs_scdet_f1": ((m.get("scdet") or {}).get("jiuri_vs_scdet") or {}).get("f1"),
        "rea_vs_scdet_f1": ((m.get("scdet") or {}).get("rea_vs_scdet") or {}).get("f1"),
        "scdet_sec": t.get("scdet_sec"),
    }


def write_csv(out_root: Path, results: list[dict]) -> None:
    with (out_root / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in results:
            w.writerow(_row(r))


def write_timings(out_root: Path, results: list[dict]) -> None:
    with (out_root / "timings.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "video_sec", "mode", "exit_code", "elapsed_sec", "rtf", "shots", "degraded", "reused"])
        for r in results:
            dur = r["media"]["duration"]
            jiu = r["jiuri"]
            w.writerow([r["id"], dur, "jiuri_shots", jiu.get("exit_code"), jiu.get("product_elapsed"),
                        round((jiu.get("product_elapsed") or 0) / dur, 4) if dur else None,
                        jiu.get("shot_count"), "", ""])
            for mode, key in (("rea_full", "rea_full"), ("rea_nopkg", "rea_nopkg")):
                rr = r[key]
                if rr.get("skipped"):
                    continue
                w.writerow([r["id"], dur, mode, rr.get("exit_code"), rr.get("elapsed"),
                            round((rr.get("elapsed") or 0) / dur, 4) if dur and not rr.get("reused") else None,
                            rr.get("shot_count"), "|".join(rr.get("degraded") or []), rr.get("reused")])


def _fmt(x, digits=2):
    if x is None:
        return "-"
    if isinstance(x, float):
        return ("%%.%df" % digits) % x
    return str(x)


def write_markdown(out_root: Path, results: list[dict]) -> None:
    lines = ["# 参考片拆解 P1：九日拆镜 vs rea-video 拆镜（自动生成）", "",
             "切点匹配容差 ≤ %.2fs。九日口径：`cuts_product`=产出镜头表的切点（含 6s 强制拆分与 1s 最短镜合并），"
             "`cuts_raw`=FFmpeg scene 检测原始切点。" % TOL, ""]
    lines.append("| 样本 | 类别 | 合成 | 时长 | 九日镜数 | rea 镜数 | 比值 | F1(九日产出 vs rea) | F1(九日原始 vs rea) | 覆盖率 九日/rea | 耗时 九日/rea/rea-nopkg (s) | RTF |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        m = r["metrics"]
        t = m["timing"]
        lines.append("| %s | %s | %s | %ss | %s | %s | %s | %s | %s | %s / %s | %s / %s / %s | %s |" % (
            r["id"], r["cls"], "是" if r["synthetic"] else "否", _fmt(r["media"]["duration"]),
            m["shots"]["jiuri"], m["shots"]["rea"], _fmt(m["shots"]["rea_over_jiuri"]),
            _fmt(m["match_product_vs_rea"]["f1"], 3), _fmt(m["match_raw_vs_rea"]["f1"], 3),
            _fmt(m["coverage"]["jiuri"], 3), _fmt(m["coverage"]["rea"], 3),
            _fmt(t["jiuri_product_sec"]), _fmt(t["rea_full_sec"]), _fmt(t["rea_nopkg_sec"]),
            _fmt(t["rea_rtf"])))
    lines += ["", "## 有真值的合成样本（精确率 = 检出的真切点占检出总数的比例）", "",
              "| 样本 | 真值切点数 | 九日 P/R/F1 | 九日 误检/漏检 | rea P/R/F1 | rea 误检/漏检 |",
              "|---|---|---|---|---|---|"]
    for r in results:
        m = r["metrics"]
        tvj, tvr = m["truth_vs_jiuri"], m["truth_vs_rea"]
        if not tvj or not tvr:
            continue
        lines.append("| %s | %d | %s/%s/%s | %d/%d | %s/%s/%s | %d/%d |" % (
            r["id"], tvj["n_truth"],
            _fmt(tvj["precision"], 3), _fmt(tvj["recall"], 3), _fmt(tvj["f1"], 3),
            len(tvj["false_positive"]), len(tvj["missed"]),
            _fmt(tvr["precision"], 3), _fmt(tvr["recall"], 3), _fmt(tvr["f1"], 3),
            len(tvr["false_positive"]), len(tvr["missed"])))

    # 第三方标尺（ffmpeg scdet）：片内分布，用来判断"这片子本身有没有强不连续"
    lines += ["", "## 第三方标尺：ffmpeg scdet 片内分布", "",
              "scdet 分数片内自适应归一化、跨片不可比（合成明暗切变可达 30~70 分，真实混剪 s2 全片最高 23.96 分），"
              "故只看片内分位。九日 `select scene` 与 scdet 同族但不同刻度，不做换算。", "",
              "| 样本 | P50 | P90 | P99 | 全片最高 | 帧数 | 采样耗时(s) |",
              "|---|---|---|---|---|---|---|"]
    for r in results:
        sc = (r["metrics"].get("scdet") or {})
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            r["id"], _fmt(sc.get("p50"), 3), _fmt(sc.get("p90"), 3), _fmt(sc.get("p99"), 3),
            _fmt(sc.get("max"), 2), (r.get("scdet") or {}).get("n_frames", "-"),
            _fmt((r["metrics"].get("timing") or {}).get("scdet_sec"))))

    # 争议切点复核清单（人工/视觉复核的入口）
    lines += ["", "## 争议切点复核清单（每行对应 eval-<id>/dispute_*.png 一张前后 3 帧对照墙）", "",
              "`scdet` = 该时刻 ±0.2s 内最大 scdet 分（附片内分位）；"
              "`跨切点 MAFD` = 切点前 0.12s 帧与切点后 0.05s 帧的平均绝对差（0-255）；"
              "`行内 MAFD` = 同一侧相邻帧的平均绝对差，用作「这一镜本来就在动」的基线。"
              "真硬切应当出现「跨切点 MAFD 远大于行内 MAFD」。", "",
              "| 样本 | 争议时刻 | 类型 | 说明 | scdet 分(分位) | 跨切点 MAFD | 行内 MAFD(均值/最大) | 倍数 | 机器判定 | 对照墙 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        for w in r.get("evidence_walls") or []:
            fm = w.get("frame_metrics") or {}
            sd = w.get("scdet") or {}
            lines.append("| %s | %.2fs | %s | %s | %s(%s) | %s | %s / %s | %s | %s | %s |" % (
                r["id"], w["t"], w["kind"], w["why"],
                _fmt(sd.get("score"), 2), _fmt(sd.get("percentile"), 3),
                _fmt(fm.get("cross_mafd"), 1),
                _fmt(fm.get("within_mafd_mean"), 1), _fmt(fm.get("within_mafd_max"), 1),
                _fmt(fm.get("ratio"), 2), fm.get("verdict_machine", "-"),
                "eval-%s/%s" % (r["id"], w["wall"])))

    # 争议点的裁决汇总（把"漏切/过切"落成计数）
    lines += ["", "## 争议点裁决汇总（按帧差机器判定折算）", "",
              "只有跨切点帧差 ≥25 且 ≥行内均值 3 倍，才记为「确有硬切」。"
              "「确有硬切 + 九日产品表没有」= 九日漏切；「无硬切 + rea 检出」= rea 多检 —— "
              "注意最后一行不代表 rea 错：叠化转场逐帧渐变，帧差本来判不出，需对照 rea 自己标的 dissolve。", "",
              "| 样本 | 复核点数 | 确有硬切 | 九日漏切(有硬切但九日产品表没有) | rea 多检(无硬切但 rea 检出，多为 dissolve) |",
              "|---|---|---|---|---|"]
    for r in results:
        walls = r.get("evidence_walls") or []
        real = sum(1 for w in walls if (w.get("frame_metrics") or {}).get("verdict_machine") == "强切点")
        jiu_missed = sum(1 for w in walls if w["kind"] == "only_rea"
                         and (w.get("frame_metrics") or {}).get("verdict_machine") == "强切点")
        rea_over = sum(1 for w in walls if w["kind"] == "only_rea"
                       and (w.get("frame_metrics") or {}).get("verdict_machine") == "无明显切点")
        lines.append("| %s | %d | %d | %d | %d |" % (r["id"], len(walls), real, jiu_missed, rea_over))
    (out_root / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
