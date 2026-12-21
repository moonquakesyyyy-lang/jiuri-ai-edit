#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""app_version.py —— 版本单源读取：唯一来源 `backend/jiuri/version.py`。

为什么单独一个文件：打包/部署脚本里只要还写着版本字面量，就一定会出现
「源码已 bump、产物文件名还是旧版」这种漂移。所有 Python 侧脚本从这里取版本，
PowerShell 侧用同目录的 `version.ps1`（两边的正则同一套）。

用法（脚本内）：
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from app_version import read_app_version, portable_zip_name
    print(read_app_version())        # → 当前 APP_VERSION
    print(portable_zip_name())       # → 九日AI剪辑_Portable_v<APP_VERSION>_win-x64.zip

命令行（给 ps1 / CI 取值用）：
    python scripts/app_version.py            # 只打印 APP_VERSION
    python scripts/app_version.py --json     # {"version": "...", "build_id": "..."}
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "backend" / "jiuri" / "version.py"

_APP_VERSION = re.compile(r'^APP_VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
_BUILD_ID = re.compile(r'^BUILD_ID\s*=\s*"([^"]+)"', re.MULTILINE)


def _read(name: str, pattern: re.Pattern, root: Path | None = None) -> str:
    path = (Path(root) / "backend" / "jiuri" / "version.py") if root else VERSION_FILE
    if not path.is_file():
        raise RuntimeError("找不到版本文件：%s" % path)
    match = pattern.search(path.read_text(encoding="utf-8"))
    if not match:
        raise RuntimeError("版本文件里没有 %s：%s" % (name, path))
    return match.group(1)


def read_app_version(root: Path | None = None) -> str:
    """`backend/jiuri/version.py` 的 APP_VERSION。"""
    return _read("APP_VERSION", _APP_VERSION, root)


def read_build_id(root: Path | None = None) -> str:
    """BUILD_ID（可选；旧版本没有时返回空串，不抛）。"""
    try:
        return _read("BUILD_ID", _BUILD_ID, root)
    except RuntimeError:
        return ""


def portable_zip_name(version: str | None = None) -> str:
    """绿色包产物名（版本从版本文件取，不在任何脚本里写死）。"""
    return "九日AI剪辑_Portable_v%s_win-x64.zip" % (version or read_app_version())


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    version = read_app_version()
    if "--json" in argv:
        print(json.dumps({"version": version, "build_id": read_build_id()}, ensure_ascii=False))
    else:
        print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
