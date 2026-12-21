# -*- coding: utf-8 -*-
"""路径解析：资源目录、用户可写目录、打包后定位。

三条硬规则：
1. 安装目录只读：配置/日志/任务库一律写用户可写目录（或绿色版旁边的 data/）。
2. 打包后（PyInstaller onedir）资源在 exe 同级，源码运行时在仓库根。
3. 找不到就报明确错误，不做「静默回退到系统 ffmpeg」这种埋雷动作。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from .version import APP_ID

PORTABLE_MARKER = "portable.flag"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """程序根目录：frozen = exe 所在目录；源码 = 仓库根（backend 的上一级）。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_root() -> Path:
    """只读资源根。PyInstaller onedir 下与 app_root 相同；onefile 兼容 _MEIPASS。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return app_root()


def resource(*parts: str) -> Path:
    return resource_root().joinpath(*parts)


def frontend_dist() -> Path:
    """正式前端构建产物目录（Gemini 产出）。"""
    return resource("frontend", "dist")


def fallback_page() -> Path:
    """前端构建未合入时的最小验证页（只用于验证桌面启动链路）。"""
    return resource("desktop", "fallback", "index.html")


def ffmpeg_dir_candidates() -> list[Path]:
    cands: list[Path] = []
    env = (os.environ.get("JIURI_FFMPEG_DIR") or "").strip()
    if env:
        cands.append(Path(env))
    cands.append(resource("tools", "ffmpeg"))
    cands.append(app_root() / "tools" / "ffmpeg")
    cands.append(resource("bin"))
    cands.append(app_root() / "bin")
    return cands


def _portable_mode() -> bool:
    for base in (app_root(), resource_root()):
        try:
            if (base / PORTABLE_MARKER).is_file():
                return True
        except OSError:
            continue
    return bool(os.environ.get("JIURI_PORTABLE") == "1")


def user_data_dir() -> Path:
    """用户可写数据根。

    优先级：JIURI_DATA_DIR > 绿色版标记（data/ 在程序旁）> %LOCALAPPDATA%\\JiuriAIEdit
    """
    env = (os.environ.get("JIURI_DATA_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if _portable_mode():
        return (app_root() / "data").resolve()
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_ID


def logs_dir() -> Path:
    return user_data_dir() / "logs"


def work_dir() -> Path:
    return user_data_dir() / "work"


def db_path() -> Path:
    return user_data_dir() / "tasks.db"


def config_path() -> Path:
    return user_data_dir() / "config.json"


def temp_dir() -> Path:
    return user_data_dir() / "tmp"


def ensure_dirs() -> None:
    for d in (user_data_dir(), logs_dir(), work_dir(), temp_dir()):
        d.mkdir(parents=True, exist_ok=True)


def default_output_dir() -> Path:
    """默认输出目录：文档目录下，避开安装目录与只读位置。"""
    home = Path.home()
    for cand in (home / "Videos", home / "Documents"):
        if cand.is_dir():
            return cand / "九日AI剪辑输出"
    return home / "九日AI剪辑输出"


def describe() -> dict:
    """给健康接口/诊断用的路径快照（不含令牌）。"""
    return {
        "app_root": str(app_root()),
        "resource_root": str(resource_root()),
        "user_data_dir": str(user_data_dir()),
        "logs_dir": str(logs_dir()),
        "db_path": str(db_path()),
        "config_path": str(config_path()),
        "frontend_dist": str(frontend_dist()),
        "frontend_built": (frontend_dist() / "index.html").is_file(),
        "portable": _portable_mode(),
        "frozen": is_frozen(),
        "temp": tempfile.gettempdir(),
    }
