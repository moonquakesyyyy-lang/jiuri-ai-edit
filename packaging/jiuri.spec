# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包配置：九日AI剪辑 v2.0.0

产物结构（dist/九日AI剪辑/）：
  九日AI剪辑.exe            桌面启动器（内置后端与 HTTP 服务）
  _internal/...             Python 运行时与依赖
  frontend/dist/            正式前端构建产物（存在才打；否则用 desktop/fallback 验证页）
  tools/ffmpeg/             ffmpeg.exe / ffprobe.exe（固定版本、构建时校验 SHA256）
  assets/                   图标等资源（存在才打）
  LICENSES/                 第三方许可说明
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent  # noqa: F821 - SPECPATH 由 PyInstaller 注入

datas = []
if (ROOT / "frontend" / "dist" / "index.html").is_file():
    datas.append((str(ROOT / "frontend" / "dist"), "frontend/dist"))
datas.append((str(ROOT / "desktop" / "fallback"), "desktop/fallback"))
if (ROOT / "tools" / "ffmpeg").is_dir():
    datas.append((str(ROOT / "tools" / "ffmpeg"), "tools/ffmpeg"))
if (ROOT / "assets").is_dir():
    datas.append((str(ROOT / "assets"), "assets"))
if (ROOT / "packaging" / "LICENSES").is_dir():
    datas.append((str(ROOT / "packaging" / "LICENSES"), "LICENSES"))
datas += collect_data_files("webview")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr_loader",
    "pythonnet",
    "clr",
]
hiddenimports += collect_submodules("jiuri")
hiddenimports += collect_submodules("ddgs.engines")
datas += collect_data_files("smolagents")

icon_path = ROOT / "assets" / "app.ico"

a = Analysis(
    [str(ROOT / "desktop" / "main.py")],
    pathex=[str(ROOT / "backend"), str(ROOT / "desktop")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "PySide6", "PyQt5", "PyQt6", "matplotlib", "pandas", "numpy"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="九日AI剪辑",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon_path) if icon_path.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="九日AI剪辑",
)
