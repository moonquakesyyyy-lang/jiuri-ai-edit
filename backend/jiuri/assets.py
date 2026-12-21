# -*- coding: utf-8 -*-
"""素材导入：批量探测、坏文件逐项报错、同文件幂等复用、缩略图尽力而为。

关键约定：一个坏文件不能吞掉整批结果——每项独立成败，前端按 item 展示。
"""
from __future__ import annotations

import os
import stat
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from . import errors, paths
from .config import Settings
from .db import Database
from .engine.ffmpeg import VIDEO_EXTS, EngineError, FFmpegRunner


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class AssetStore:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self._lock = threading.RLock()

    # ---------------- 查询 ----------------
    def get(self, asset_id: str) -> dict | None:
        row = self.db.query_one("SELECT * FROM assets WHERE asset_id = ?", (asset_id,))
        return self._row_to_dict(row) if row else None

    def require(self, asset_id: str) -> dict:
        asset = self.get(asset_id)
        if not asset:
            raise EngineError(errors.E_ASSET_MISSING, f"素材不存在: {asset_id}")
        if not Path(asset["path"]).is_file():
            raise EngineError(errors.E_ASSET_MISSING, f"素材文件已被移动或删除: {asset['name']}",
                              asset["path"])
        return asset

    def _row_to_dict(self, row) -> dict:
        return {
            "asset_id": row["asset_id"],
            "path": row["path"],
            "name": row["name"],
            "duration": round(float(row["duration"] or 0), 3),
            "width": int(row["width"] or 0),
            "height": int(row["height"] or 0),
            "fps": round(float(row["fps"] or 0), 3),
            "has_audio": bool(row["has_audio"]),
            "video_codec": row["video_codec"] or "",
            "size_bytes": int(row["size_bytes"] or 0),
            "thumbnail": row["thumb"] or "",
            "created_at": row["created_at"],
        }

    # ---------------- 导入 ----------------
    def _expand(self, raw: str) -> list[Path]:
        p = Path(raw).expanduser()
        if p.is_dir():
            return sorted([f for f in p.iterdir()
                           if f.is_file() and f.suffix.lower() in VIDEO_EXTS])
        return [p]

    def import_paths(self, raw_paths: Iterable[str]) -> dict:
        items: list[dict] = []
        failures: list[dict] = []
        seen: set[str] = set()
        runner = FFmpegRunner(cancel_event=threading.Event())
        for raw in raw_paths:
            text = str(raw or "").strip()
            if not text:
                failures.append({"path": "", "code": errors.E_VALIDATION, "message": "空路径"})
                continue
            for p in self._expand(text):
                key = str(p).lower()
                if key in seen:
                    continue
                seen.add(key)
                try:
                    items.append(self._import_one(p, runner))
                except EngineError as exc:
                    failures.append({"path": str(p), "code": exc.code,
                                     "message": exc.message, "detail": exc.detail})
                except Exception as exc:  # 单文件异常不炸整批
                    failures.append({"path": str(p), "code": errors.E_ASSET_UNREADABLE,
                                     "message": "素材导入失败", "detail": str(exc)})
        return {"assets": items, "errors": failures}

    # ---------------- 目录扫描（只读 + 有界） ----------------
    #: 扫描时不进入的目录名（大小写无关）：依赖树、版本库、缓存。
    SCAN_SKIP_DIRS = frozenset({
        "node_modules", ".git", ".svn", ".hg", "__pycache__", ".pytest_cache",
        "system volume information", "$recycle.bin", ".venv", "venv",
    })

    def _scan_is_reparse(self, path: Path) -> bool:
        """重解析点/符号链接/挂载点：默认不跟随（防止越界到别的盘或循环）。"""
        try:
            if path.is_symlink():
                return True
            st = os.lstat(path)
        except OSError:
            return True
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return bool(reparse and attrs & reparse)

    def scan_directory(self, root: str, max_depth: int = 2, max_files: int = 200,
                       do_import: bool = True) -> dict:
        """扫描用户选定的素材根目录：只读枚举 + 复用 import 探测元数据。

        边界（全部显式回报，不静默）：只在 `root` 之内；深度/数量有上限；
        默认不跟随重解析点/符号链接；不遍历其它盘；失败逐项保留原因。
        一个坏文件不会让整批失败——可读文件照常导入。
        """
        text = str(root or "").strip().strip('"')
        out: dict = {
            "state": "idle", "root": text, "normalized_root": "",
            "scanned": 0, "valid": 0, "failed": 0, "total_duration": 0.0,
            "files": [], "errors": [], "truncated": False,
            "depth": max_depth, "limit": max_files,
            # 本轮只做元数据探测，不做画面语义分析：分别标记，避免把"读到时长"说成"看懂画面"。
            "analysis": {"metadata_only": True, "visual_semantics": False,
                         "note": "仅读取时长/分辨率/编码等元数据，未做画面内容分析"},
            "code": "", "message": "",
        }
        if not text:
            out.update(state="error", code="E_SCAN_EMPTY", message="请先选择或输入素材目录")
            return out
        base = Path(text).expanduser()
        try:
            base = base.resolve(strict=True)
        except (OSError, ValueError):
            out.update(state="error", code="E_SCAN_NOT_FOUND",
                       message="目录不存在或不可访问")
            return out
        out["normalized_root"] = str(base)
        if not base.is_dir():
            out.update(state="error", code="E_SCAN_NOT_DIR",
                       message="选定路径不是目录（扫描只接受目录）")
            return out

        found: list[Path] = []
        seen: set[str] = set()
        denied: list[dict] = []
        truncated = False

        def walk(directory: Path, depth: int) -> None:
            nonlocal truncated
            if truncated or depth > max_depth:
                return
            try:
                entries = sorted(list(os.scandir(directory)),
                                 key=lambda e: e.name.lower())
            except PermissionError:
                denied.append({"path": str(directory), "code": "E_SCAN_DENIED",
                               "message": "没有读取权限"})
                return
            except OSError as exc:
                denied.append({"path": str(directory), "code": "E_SCAN_UNREADABLE",
                               "message": "目录读取失败: %s" % exc})
                return
            for entry in entries:
                if truncated:
                    return
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir:
                    if entry.name.lower() in self.SCAN_SKIP_DIRS:
                        continue
                    child = Path(entry.path)
                    if self._scan_is_reparse(child):
                        continue          # 不跟随符号链接/重解析点
                    walk(child, depth + 1)
                    continue
                if Path(entry.name).suffix.lower() not in VIDEO_EXTS:
                    continue
                key = os.path.normcase(str(entry.path))
                if key in seen:
                    continue
                seen.add(key)
                found.append(Path(entry.path))
                if len(found) >= max_files:
                    truncated = True
                    return

        walk(base, 0)
        out["scanned"] = len(found)
        out["truncated"] = truncated
        out["errors"].extend(denied)

        if not found:
            out.update(state="empty", code="", message="该目录内没有可识别的视频文件")
            return out

        if not do_import:
            out.update(state="ready", files=[{"path": str(p), "name": p.name} for p in found],
                       valid=len(found))
            return out

        imported = self.import_paths([str(p) for p in found])
        out["files"] = imported["assets"]
        out["errors"].extend(imported["errors"])
        out["valid"] = len(imported["assets"])
        out["failed"] = len(imported["errors"])
        out["total_duration"] = round(
            sum(float(a.get("duration") or 0) for a in imported["assets"]), 3)
        if out["valid"] == 0:
            out.update(state="error", code="E_SCAN_ALL_FAILED",
                       message="扫到的 %d 个文件都无法解析" % len(found))
        elif out["failed"] or truncated:
            out.update(state="partial",
                       message="%d 个可用，%d 个失败%s" % (
                           out["valid"], out["failed"],
                           "；已达数量上限 %d，未列出的未扫描" % max_files if truncated else ""))
        else:
            out.update(state="ready", message="%d 个素材可用" % out["valid"])
        return out

    def _import_one(self, p: Path, runner: FFmpegRunner) -> dict:
        if not p.exists():
            raise EngineError(errors.E_ASSET_MISSING, "文件不存在", str(p))
        if p.suffix.lower() not in VIDEO_EXTS:
            raise EngineError(errors.E_ASSET_UNSUPPORTED, f"不支持的素材格式: {p.suffix}", str(p))
        try:
            stat = p.stat()
        except OSError as exc:
            raise EngineError(errors.E_ASSET_UNREADABLE, "无法读取文件信息", str(exc))
        with self._lock:
            existing = self.db.query_one(
                "SELECT * FROM assets WHERE path = ? AND size_bytes = ? AND ABS(mtime - ?) < 0.001",
                (str(p), stat.st_size, stat.st_mtime))
            if existing:
                return self._row_to_dict(existing)
        info = runner.probe(p)
        if not info.is_video:
            raise EngineError(errors.E_ASSET_NO_VIDEO if info.readable else errors.E_ASSET_UNREADABLE,
                              "素材无法解析为可剪辑视频",
                              info.error or f"duration={info.duration}")
        asset_id = "asset_" + uuid.uuid4().hex[:12]
        thumb = self._make_thumb(asset_id, p, info.duration, runner)
        with self._lock:
            try:
                current = p.stat()
            except FileNotFoundError as exc:
                raise EngineError(errors.E_ASSET_MISSING, "文件已被移动或删除", str(p)) from exc
            except OSError as exc:
                raise EngineError(errors.E_ASSET_UNREADABLE, "无法读取文件信息", str(exc)) from exc
            if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                    stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns):
                raise EngineError(errors.E_ASSET_UNREADABLE, "素材在导入期间已变化，请重新导入", str(p))
            existing = self.db.query_one(
                "SELECT * FROM assets WHERE path = ? AND size_bytes = ? AND ABS(mtime - ?) < 0.001",
                (str(p), current.st_size, current.st_mtime))
            if existing:
                return self._row_to_dict(existing)
            self.db.execute(
                "INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,"
                "video_codec,size_bytes,mtime,thumb,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (asset_id, str(p), p.name, info.duration, info.width, info.height, info.fps,
                 1 if info.has_audio else 0, info.video_codec, info.size_bytes, stat.st_mtime,
                 thumb, now_iso()))
        return {
            "asset_id": asset_id, "path": str(p), "name": p.name,
            "duration": round(info.duration, 3), "width": info.width, "height": info.height,
            "fps": round(info.fps, 3), "has_audio": info.has_audio,
            "video_codec": info.video_codec, "size_bytes": info.size_bytes,
            "thumbnail": thumb, "created_at": now_iso(),
        }

    def _make_thumb(self, asset_id: str, src: Path, duration: float, runner: FFmpegRunner) -> str:
        """缩略图是增强项：失败不影响导入（不把可选能力做成硬依赖）。"""
        try:
            out_dir = paths.work_dir() / "thumbs"
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / f"{asset_id}.jpg"
            ss = max(0.0, min(1.0, duration * 0.2))
            runner.run(["-ss", f"{ss:.3f}", "-i", str(src), "-frames:v", "1",
                        "-vf", "scale=320:-2", "-q:v", "4", str(out)], timeout=60)
            return str(out) if out.is_file() else ""
        except Exception:
            return ""
