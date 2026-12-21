# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包配置：九日AI剪辑 Electron 薄壳后端（v2.2.2 / r16）

产物（dist/electron-candidate/backend-stage/jiuri-backend/）：
  jiuri-backend.exe      guardian（父进程看护 + Job + 私有控制协议）
  _internal/...          Python 运行时、jiuri 业务、前端 dist、fallback、ffmpeg
  legacy/                原引擎兼容层（构建脚本在 electron-builder 之后单独铺入）

为什么 console=True：
  guardian/worker 的 stdout 是私有 JSONL 控制协议。windowed 子系统在无控制台时
  可能拿不到可写 stdout；用 console 子系统 + CREATE_NO_WINDOW 启动，既不闪窗，
  又保证管道可用。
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
if (ROOT / "backend" / "plugins").is_dir():
    datas.append((str(ROOT / "backend" / "plugins"), "backend/plugins"))
if (ROOT / "backend" / "jiuri" / "plugin_sandbox_runner.cjs").is_file():
    datas.append((str(ROOT / "backend" / "jiuri" / "plugin_sandbox_runner.cjs"), "jiuri"))
datas.append((str(ROOT / "backend" / "jiuri" / "plugin_runtime_vendor.cjs"), "jiuri"))
if (ROOT / "packaging" / "LICENSES").is_dir():
    datas.append((str(ROOT / "packaging" / "LICENSES"), "LICENSES"))
# 参考片深度拆解的上游分析器随包内置：源码 + 自带解释器（含 numpy/opencv/onnxruntime）。
# 上游没有 LICENSE 文件，随包分发依据是作者授权（见 vendor/rea-video/NOTICE-jiuri.txt）。
if (ROOT / "vendor" / "rea-video").is_dir():
    datas.append((str(ROOT / "vendor" / "rea-video"), "vendor/rea-video"))
if (ROOT / "vendor" / "rea-video-python" / "python.exe").is_file():
    # This embedded runtime ships immutable vendor bytecode caches. Excluding cache
    # directories and pyc files also avoids source-tree cache writes racing PyInstaller's
    # onedir copy pass; Python regenerates caches in its isolated runtime when needed.
    embedded_runtime = Tree(str(ROOT / "vendor" / "rea-video-python"), "vendor/rea-video-python",
        excludes=["__pycache__", "*.pyc"])
    datas += [(source, str(Path(relative).parent))
              for relative, source, _type in embedded_runtime]

hiddenimports = [
    "python_multipart.multipart",
    "srt",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "electron_protocol",
    "backend_runner",
    "legacy_supervisor",
]
hiddenimports += collect_submodules("jiuri")
hiddenimports += collect_submodules("ddgs.engines")
datas += collect_data_files("smolagents")

icon_path = ROOT / "assets" / "app.ico"

a = Analysis(
    [str(ROOT / "desktop" / "electron_guardian.py")],
    pathex=[str(ROOT / "backend"), str(ROOT / "desktop")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "PySide6", "PyQt5", "PyQt6", "matplotlib", "pandas", "numpy",
        "webview", "pythonnet", "clr", "clr_loader",
        "torch", "torchvision", "torchaudio", "triton", "transformers", "scipy",
        "cv2", "av", "llvmlite", "numba", "onnxruntime", "faster_whisper",
        "ctranslate2", "sympy", "sklearn", "timm", "diffusers", "accelerate",
        "safetensors",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="jiuri-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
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
    name="jiuri-backend",
)
