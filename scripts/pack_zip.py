"""Pack a tree into a ZIP that survives extraction with Chinese names.

Windows `tar -a -c -f x.zip` writes Chinese entry names without the ZIP UTF-8
flag (general purpose bit 11), so spec-compliant extractors turn 九日AI剪辑.exe
into mojibake and the delivered package cannot start. Historically the build
machine looked fine because its own extractor guessed the codepage.
This packs with Python's zipfile (which sets the flag) and verifies it.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import zipfile
from pathlib import Path

if __package__:
    from .audit_release_manifest import audit
else:
    from audit_release_manifest import audit

UTF8_FLAG = 0x800


def _long(path: Path) -> str:
    text = str(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _raise_walk_error(error: OSError) -> None:
    raise error


def pack(source: Path, target: Path, compresslevel: int = 1) -> dict:
    source = source.resolve()
    target = target.resolve()
    if target.is_relative_to(source):
        raise ValueError("ZIP 输出必须位于源目录外")
    source = Path(_long(source))
    files = dirs = 0
    total = 0
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        staged = Path(stage) / "portable.zip"
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
            for base, dirnames, filenames in os.walk(source, onerror=_raise_walk_error):
                dirnames.sort()
                base_path = Path(base)
                for name in dirnames:
                    rel = (base_path / name).relative_to(source).as_posix() + "/"
                    zf.writestr(zipfile.ZipInfo(rel), b"")
                    dirs += 1
                for name in sorted(filenames):
                    path = base_path / name
                    rel = path.relative_to(source).as_posix()
                    with path.open("rb") as src, zf.open(rel, "w") as dst:
                        while chunk := src.read(4 * 1024 * 1024):
                            dst.write(chunk)
                            total += len(chunk)
                    files += 1
        os.replace(staged, target)
    return {"zip": str(target), "files": files, "dirs": dirs, "bytes": total,
            "zipBytes": target.stat().st_size}


def verify(target: Path, payload_manifest: Path | None = None) -> dict:
    problems: list[str] = []
    with zipfile.ZipFile(target) as zf:
        infos = zf.infolist()
        bad = [i.filename for i in infos
               if any(ord(ch) > 127 for ch in i.filename) and not i.flag_bits & UTF8_FLAG]
        if bad:
            problems.append("非 ASCII 名缺少 UTF-8 标志：%d 个（例：%r）" % (len(bad), bad[0]))
        names = [i.filename for i in infos]
        if not any(n == "九日AI剪辑.exe" for n in names):
            problems.append("缺少顶部入口 九日AI剪辑.exe")
        if payload_manifest is None:
            broken = zf.testzip()
            if broken:
                problems.append("压缩包内有损坏条目：%s" % broken)
        elif "portable.flag" not in names or not zf.read("portable.flag").strip():
            problems.append("便携标记缺失或为空")
    result = {"entries": len(names), "problems": problems}
    if payload_manifest is not None:
        report = audit(payload_manifest, target, allow_extra=["portable.flag"])
        result["audit"] = report
        if not report["ok"]:
            problems.append("ZIP 与安装载荷清单不一致")
    result["ok"] = not problems
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--compresslevel", type=int, default=1,
                    help="二进制为主的包用 1 即可：体积差别很小，速度快数倍")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--payload-manifest", type=Path, help="比对安装载荷目录、文件、大小及 SHA-256")
    args = ap.parse_args(argv)
    target = Path(args.target)
    if not args.verify_only:
        print(json.dumps(pack(Path(args.source), target, args.compresslevel), ensure_ascii=False))
    result = verify(target, args.payload_manifest)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
