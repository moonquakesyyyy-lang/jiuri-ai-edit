# -*- coding: utf-8 -*-
"""生成自建 HTTPS 更新源（如 https://updates.example.com）所需的发布产物。

功能：
  1. 将打包出的离线安装器复制为纯 ASCII 文件名 `jiuri-ai-setup-<version>.exe`
     （客户端 updater.cjs 强校验 `^[A-Za-z0-9._-]+\\.exe$`，避免中文路径安装器退出 1）；
  2. 流式计算文件字节大小与 64 位小写 SHA-256，并对副本做二次一致性核对；
  3. 生成严格符合 `jiuri-update/1` 协议的 `latest.json`。

用法示例：
  python scripts/prepare_server_release.py ^
    --installer dist/electron-remediation/p9-r59-20261124/install/九日AI剪辑_Setup_2.5.4_electron.exe ^
    --out-dir dist/electron-remediation/p9-r59-20261124/release-upload ^
    --notes "界面重塑、毛玻璃下拉面板、晨曦日冕新图标与自建更新源断流续传"
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "backend" / "jiuri" / "version.py"
MANIFEST_SCHEMA = "jiuri-update/1"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
ASSET_RE = re.compile(r"^[A-Za-z0-9._-]+\.exe$")
MIN_SIZE = 1024 * 1024
MAX_SIZE = 4 * 1024 ** 3


def read_version_source() -> tuple[str, str, str]:
    raw = VERSION_FILE.read_text(encoding="utf-8")
    ver = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', raw, re.M)
    bid = re.search(r'^BUILD_ID\s*=\s*"([^"]+)"', raw, re.M)
    base = re.search(r'^UPDATE_BASE_URL\s*=\s*"([^"]*)"', raw, re.M)
    if not ver or not bid:
        raise RuntimeError(f"无法从 {VERSION_FILE} 读取 APP_VERSION / BUILD_ID")
    return ver.group(1), bid.group(1), (base.group(1) if base else "")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str]) -> int:
    default_version, default_build_id, default_base_url = read_version_source()

    parser = argparse.ArgumentParser(description="准备自建 HTTPS 更新源的发版产物（纯 ASCII 安装包 + latest.json）")
    parser.add_argument("--installer", required=True, help="源离线安装包路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（将写入 jiuri-ai-setup-<version>.exe 与 latest.json）")
    parser.add_argument("--version", default=default_version, help="发布版本号（默认读取 version.py）")
    parser.add_argument("--build-id", default=default_build_id, help="构建标识（默认读取 version.py）")
    parser.add_argument("--notes", default="修复与体验优化", help="更新说明文案")
    args = parser.parse_args(argv)

    version = args.version.strip()
    build_id = args.build_id.strip()
    if not VERSION_RE.match(version):
        raise SystemExit(f"版本号不合法：{version}")

    src = Path(args.installer).resolve()
    if not src.is_file():
        raise SystemExit(f"找不到源安装包：{src}")

    size = src.stat().st_size
    if size < MIN_SIZE or size > MAX_SIZE:
        raise SystemExit(f"安装包大小超出协议范围：{size} 字节")

    asset_name = f"jiuri-ai-setup-{version}.exe"
    if not ASSET_RE.match(asset_name):
        raise SystemExit(f"资产文件名不合法：{asset_name}")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    dst_exe = out_dir / asset_name

    src_sha = sha256_file(src)
    if src != dst_exe:
        shutil.copy2(src, dst_exe)
        dst_sha = sha256_file(dst_exe)
        if dst_sha != src_sha or dst_exe.stat().st_size != size:
            raise SystemExit("复制后的安装包哈希或大小校验不一致")

    published_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "version": version,
        "buildId": build_id,
        "asset": asset_name,
        "size": size,
        "sha256": src_sha,
        "notes": args.notes.strip()[:4000],
        "publishedAt": published_at,
    }
    manifest_path = out_dir / "latest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "ok": True,
        "baseUrl": default_base_url,
        "installer": str(dst_exe),
        "manifest": str(manifest_path),
        "asset": asset_name,
        "size": size,
        "sha256": src_sha,
        "version": version,
        "buildId": build_id,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
