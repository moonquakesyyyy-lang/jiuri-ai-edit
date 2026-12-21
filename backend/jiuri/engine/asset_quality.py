# -*- coding: utf-8 -*-
"""Read-only, low-cost local quality signals for imported video assets."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from .. import errors
from ..events import now_iso
from .ffmpeg import EngineError, FFmpegRunner

ANALYZER_VERSION = "ffmpeg-quality-v3"
MAX_BATCH = 50
MAX_SECONDS_PER_ASSET = 18.0
SAMPLE_COUNT = 4
_BLUR_RE = re.compile(r"blur mean:\s*([0-9]+(?:\.[0-9]+)?)")
_LUMA_RE = re.compile(r"lavfi\.signalstats\.YAVG=([0-9]+(?:\.[0-9]+)?)")
_BLACK_RE = re.compile(r"pblack:([0-9]+(?:\.[0-9]+)?)")


def _cache_key(asset: dict) -> str:
    stat = Path(asset["path"]).stat()
    raw = "%s|%s|%s|%s" % (
        asset["asset_id"], stat.st_size, stat.st_mtime_ns, ANALYZER_VERSION)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cached_quality(db, asset: dict) -> dict | None:
    cached = db.query_one(
        "SELECT cache_key,payload FROM asset_quality WHERE asset_id=?", (asset["asset_id"],))
    if not cached or cached["cache_key"] != _cache_key(asset):
        return None
    try:
        item = json.loads(cached["payload"])
    except (TypeError, ValueError):
        return None
    if not isinstance(item, dict) or item.get("analyzer_version") != ANALYZER_VERSION:
        return None
    return {**item, "cached": True}


def assess_assets(db, assets, asset_ids: list[str]) -> dict:
    if not asset_ids or len(asset_ids) > MAX_BATCH:
        raise EngineError(errors.E_VALIDATION, "一次需分析 1～%d 个素材" % MAX_BATCH)
    items = []
    runner = FFmpegRunner()
    for asset_id in dict.fromkeys(asset_ids):
        try:
            asset = assets.require(asset_id)
            item = cached_quality(db, asset)
            if item is None:
                item = {**analyze_asset(asset, runner), "cached": False}
                db.execute(
                    "INSERT OR REPLACE INTO asset_quality(asset_id,cache_key,payload,created_at) "
                    "VALUES(?,?,?,?)",
                    (asset_id, item["cache_key"], json.dumps(item, ensure_ascii=False), now_iso()))
            items.append(item)
        except EngineError as exc:
            items.append({"asset_id": asset_id, "error": exc.as_dict()})
        except OSError:
            items.append({"asset_id": asset_id, "error": {
                "code": errors.E_ASSET_UNREADABLE, "message": "无法读取素材文件，请重新导入"}})
    return {"analyzer_version": ANALYZER_VERSION, "items": items}


def analyze_asset(asset: dict, runner: FFmpegRunner | None = None) -> dict:
    runner = runner or FFmpegRunner()
    path = Path(asset["path"])
    if not path.is_file():
        raise EngineError(errors.E_ASSET_MISSING, "素材文件已被移动或删除", str(path))
    duration = float(asset.get("duration") or 0)
    if duration <= 0:
        raise EngineError(errors.E_ASSET_UNREADABLE, "素材时长无效", str(path))

    started = time.monotonic()
    sample_times = sorted({
        round(min(max(0.0, duration * fraction), max(0.0, duration - 0.08)), 3)
        for fraction in (0.12, 0.38, 0.64, 0.88)[:SAMPLE_COUNT]
    })
    sample_times = sample_times[:3]
    blur_values: list[float] = []
    luma_values: list[float] = []
    blur_available = True
    for second in sample_times:
        remaining_budget = MAX_SECONDS_PER_ASSET - (time.monotonic() - started)
        if remaining_budget <= 0:
            blur_available = False
            break
        try:
            text = runner.capture([
                "-ss", str(second), "-i", str(path), "-frames:v", "1",
                "-vf", "scale=320:-2,signalstats,metadata=print:key=lavfi.signalstats.YAVG,"
                "blurdetect=low=0.1:high=0.3", "-f", "null", "-",
            ], timeout=min(5.0, remaining_budget))
        except subprocess.TimeoutExpired:
            blur_available = False
            continue
        except EngineError as exc:
            if exc.code == errors.E_FFMPEG_FAILED:
                blur_available = False
                continue
            raise
        blur_values.extend(float(value) for value in _BLUR_RE.findall(text))
        luma_values.extend(float(value) for value in _LUMA_RE.findall(text))

    black_values: list[float] = []
    black_available = True
    for second in sample_times:
        remaining_budget = MAX_SECONDS_PER_ASSET - (time.monotonic() - started)
        if remaining_budget <= 0:
            black_available = False
            break
        try:
            text = runner.capture([
                "-ss", str(second), "-i", str(path), "-frames:v", "1",
                "-vf", "scale=320:-2,blackframe=amount=95:threshold=32", "-f", "null", "-",
            ], timeout=min(5.0, remaining_budget))
        except subprocess.TimeoutExpired:
            black_available = False
            continue
        except EngineError as exc:
            if exc.code == errors.E_FFMPEG_FAILED:
                black_available = False
                continue
            raise
        black_values.extend(float(value) for value in _BLACK_RE.findall(text))
    black_ratio = (sum(value >= 95 for value in black_values) / len(black_values)
                   if black_values else 0.0)
    black_available = black_available and bool(black_values)
    blur = sum(blur_values) / len(blur_values) if blur_values else None
    brightness = sum(luma_values) / len(luma_values) if luma_values else None
    width, height = int(asset.get("width") or 0), int(asset.get("height") or 0)
    aspect = round(width / height, 4) if width and height else None
    warnings = []
    if black_ratio >= 0.25:
        warnings.append("黑帧占比较高")
    if blur is not None and blur > 8:
        warnings.append("抽样画面可能偏模糊")
    if brightness is not None and brightness < 32:
        warnings.append("抽样画面可能偏暗")
    elif brightness is not None and brightness > 220:
        warnings.append("抽样画面可能过曝")
    if width < 720 or height < 720:
        warnings.append("源分辨率低于 720 像素")
    if not asset.get("has_audio"):
        warnings.append("没有音轨")
    if not blur_available or not black_available or not blur_values or not luma_values:
        warnings.append("部分画质指标未能完成")
    return {
        "asset_id": asset["asset_id"],
        "analyzer_version": ANALYZER_VERSION,
        "cache_key": _cache_key(asset),
        "sample_count": len(sample_times),
        "blur_score": round(blur, 3) if blur is not None else None,
        "brightness_score": round(brightness, 3) if brightness is not None else None,
        "black_frame_ratio": round(black_ratio, 4),
        "blur_analysis_available": blur_available and bool(blur_values),
        "black_analysis_available": black_available,
        "brightness_analysis_available": bool(luma_values),
        "width": width,
        "height": height,
        "aspect_ratio": aspect,
        "fps": float(asset.get("fps") or 0),
        "has_audio": bool(asset.get("has_audio")),
        "warnings": warnings,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
