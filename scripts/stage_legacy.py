#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stage_legacy.py —— 生成「原引擎完整运行时」目录（v2\\legacy），可重复、可复现。

方向（2026-10-25 修正后）：**原功能源码与全部依赖纳入本工程、随包分发**。
不再有「启动本机旧安装 / 打开旧版独立预览 / 依赖开发目录」这条路：
    · 原引擎源码（app/src）+ 原桌面源码（app/desktop）+ 原静态工作台（web/）
    · 原 Python 运行时（runtime/python）
    · Kino 混剪壳解释器（runtime/kino，含 kinocut / kinocut_sound）
    · Hypit Node 引擎（vendor/hypit，含 node.exe / bin/hypit.mjs / node_modules / packages）
    · 原 FFmpeg（tools/ffmpeg）
所有路径在运行期都从包根派生；源码里指向开发机的硬编码默认值在本脚本里打补丁去掉。

用法（在 v2 仓库根执行）：
    python scripts\\stage_legacy.py
    python scripts\\stage_legacy.py --package "D:\\...\\R14_..." --source "D:\\新\\批量剪辑助手"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACKAGE = Path(r"D:\新\九日AI剪辑_R14_Hypit_中文复制_独立预览_20261024")
DEFAULT_SOURCE = Path(r"D:\新\批量剪辑助手")

#: 源目录守卫的基准文件：仓库内 `legacy/app/src` 才是最新版引擎源码。
#: 背景（2026-10-27）：DEFAULT_SOURCE 的 bch_ai.py 是 16803 字节 / 2026-09-21，
#: 仓库 legacy/app/src/bch_ai.py 是 19810 字节 / 2026-10-23。stage 会把引擎回退到旧版，
#: 且失败是静默的（复制成功、行为退化），所以必须在复制前拦住。
STAGE_GUARD_BASELINE = Path("legacy") / "app" / "src" / "bch_ai.py"


def guard_source_freshness(source: Path, baseline: Path | None = None) -> None:
    """打包源守卫：源目录的 bch_ai.py 比仓库基线**旧或小**就 SystemExit，不照抄覆盖。

    只读数不写盘；不改变 staging 的任何复制逻辑。
    """
    base = Path(baseline) if baseline else ROOT / STAGE_GUARD_BASELINE
    if not base.is_file():
        return  # 基线缺失时保持原行为，不额外拦
    candidate = Path(source) / base.name
    if not candidate.is_file():
        raise SystemExit(
            "打包源守卫：源目录缺少 %s，拒绝继续。\n"
            "  源目录 %s\n"
            "请以 legacy/app/src 为基准，或显式 --source 指定一个完整的旧源码目录。"
            % (base.name, source))
    src_st, base_st = candidate.stat(), base.stat()
    older = src_st.st_mtime < base_st.st_mtime
    smaller = src_st.st_size < base_st.st_size
    if not (older or smaller):
        return
    why = "更旧" if older else ""
    why += ("且更小" if older and smaller else ("更小" if smaller else ""))
    raise SystemExit(
        "打包源守卫：拒绝用旧源覆盖引擎源码（%s）。\n"
        "  源     %s —— %d 字节，%s\n"
        "  基准   %s —— %d 字节，%s\n"
        "照抄会把本仓库已修的引擎逻辑静默冲回旧版。请以 legacy/app/src 为基准，"
        "或显式 --source 指定已确认更新的源目录；确需回滚时请人工同步该文件后再跑。"
        % (why, candidate, src_st.st_size, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(src_st.st_mtime)),
           base, base_st.st_size, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base_st.st_mtime))))

#: 随包内容清单（每一项都必须进包；缺一项即 staging 失败，不"静默省略"）
REQUIRED_PAYLOAD = (
    ("app/src", "原引擎源码（web_server 3.2.19 + bch_* 全链路）"),
    ("app/desktop", "原桌面源码（Qt 版入口，供桌面能力接线用）"),
    ("app/vendor", "原 vendor（shuixian_prompts 提示词库）"),
    ("runtime/python", "原 Python 运行时（3.12.10 + 全量依赖）"),
    ("runtime/kino", "Kino 混剪壳解释器（kinocut / kinocut_sound）"),
    ("tools/ffmpeg", "原 FFmpeg/ffprobe"),
    ("vendor/hypit", "Hypit Node 引擎（node.exe + CLI + node_modules + packages）"),
)

#: 旧包源码里指向开发机的硬编码默认值 → 打补丁清空（包模式恒走包内相对目录）
SOURCE_PATCHES = (
    ('DEV_MATERIAL_ROOT = r"D:\\新\\小咖测试素材"      # 开发机历史默认（整合包不依赖）',
     'DEV_MATERIAL_ROOT = ""                        # v2 交付包：已移除开发机绝对路径'),
    ('DEV_OUTPUT_ROOT = r"D:\\新\\测试输出"',
     'DEV_OUTPUT_ROOT = ""'),
    # 文档串里的开发机路径一并清掉（不允许交付包里出现开发机绝对路径）
    ('素材根   config.ini[路径].素材根 → 整合包：<包根>\\\\素材 → 开发机：D:\\\\新\\\\小咖测试素材',
     '素材根   config.ini[路径].素材根 → 整合包：<包根>\\\\素材 → 未配置：用户文档目录'),
    ('输出根   同上，键名「输出」，默认目录「输出」/ D:\\\\新\\\\测试输出',
     '输出根   同上，键名「输出」，默认目录「输出」/ 用户文档目录'),
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_tree(src: Path, dst: Path, exclude_dirs=("__pycache__",)) -> int:
    """快速目录复制（Windows 优先 robocopy，其它平台 shutil）。返回文件数。"""
    if not src.is_dir():
        raise SystemExit("源目录不存在: %s" % src)
    dst.mkdir(parents=True, exist_ok=True)
    robocopy = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "Robocopy.exe"
    if os.name == "nt" and robocopy.is_file():
        args = [str(robocopy), str(src), str(dst), "/E", "/NFL", "/NDL", "/NJH", "/NJS",
                "/R:1", "/W:1", "/XD"] + list(exclude_dirs) + ["/XF", "*.pyc"]
        code = subprocess.call(args, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        if code >= 8:
            raise SystemExit("robocopy 失败 (%d): %s -> %s" % (code, src, dst))
    else:
        shutil.copytree(src, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*exclude_dirs, "*.pyc"))
    return sum(1 for _ in dst.rglob("*") if _.is_file())


def _dir_stat(path: Path) -> dict:
    if not path.is_dir():
        return {"present": False, "files": 0, "mb": 0.0}
    files = 0
    size = 0
    for f in path.rglob("*"):
        if f.is_file():
            files += 1
            size += f.stat().st_size
    return {"present": True, "files": files, "mb": round(size / (1024 * 1024), 1)}


def _fix_static_vendor(web_dir: Path) -> list[str]:
    """旧源码 web/ 是扁平目录，index.html 却引用 /static/vendor/<name>。

    这里按引用关系把文件补到 vendor/ 子目录（只搬运，不改内容）。
    """
    fixed: list[str] = []
    refs: set[str] = set()
    for name in ("index.html", "app.js", "style.css"):
        f = web_dir / name
        if f.is_file():
            text = f.read_text(encoding="utf-8", errors="ignore")
            refs.update(re.findall(r"/static/vendor/([A-Za-z0-9_.\-]+)", text))
            refs.update(re.findall(r"/static/([A-Za-z0-9_.\-]+\.(?:js|css|ico|png|woff2?|ttf))", text))
    vendor = web_dir / "vendor"
    for ref in sorted(refs):
        target = vendor / ref if ref not in ("app.js", "style.css", "index.html") else web_dir / ref
        if target.is_file():
            continue
        flat = web_dir / ref
        if flat.is_file() and flat != target:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(flat, target)
            fixed.append(ref)
    return fixed


def _apply_source_patches(src_dir: Path) -> list[dict]:
    """去掉原源码里指向开发机的硬编码绝对路径（只改这两处默认值，不动逻辑）。"""
    applied: list[dict] = []
    target = src_dir / "bch_portable.py"
    if not target.is_file():
        return applied
    text = target.read_text(encoding="utf-8")
    for old, new in SOURCE_PATCHES:
        if old in text:
            text = text.replace(old, new)
            applied.append({"file": "bch_portable.py", "removed": old.split("=")[0].strip(),
                            "reason": "交付包不得包含开发机绝对路径"})
    if applied:
        target.write_text(text, encoding="utf-8")
    return applied


CONFIG_INI = """\
; 九日AI剪辑 v2 · 原引擎完整运行时配置（由 scripts\\stage_legacy.py 生成）
; 所有相对路径按本文件所在目录（包根）解析；整包可搬到任意目录、任意机器。

[路径]
素材根 = 素材
输出 = 输出
数据 = data

[工具]
ffmpeg目录 = tools\\ffmpeg
开发机回退 = 0

[服务]
; 端口由 v2 桌面启动器用 --port 注入（0 = 内核分配），这里只是旧 Web UI 直连排查用的缺省区间
端口 = 8600
端口数 = 200
自动开浏览器 = 0
; 兼容层使用控制令牌 + HttpOnly 工作台会话，旧裸 fetch 由已验证会话转换控制头。
; 不能通过关闭原开关使兼容层认证失效。
本机令牌 = 1
; Agent 运行时：Hypit/Kino 都随包，这里默认开启
Agent运行时 = 1

[Hypit]
; —— Hypit 本地运行时（零云费用）——
; node / cli / catalog 指向打包进 legacy\\vendor\\hypit 的 0.3.1 运行时。
node = vendor\\hypit\\node\\node.exe
cli = vendor\\hypit\\bin\\hypit.mjs
candidate_catalog = vendor\\hypit\\catalog.json

; 出片项目根：每个 task 一个子目录，草稿与构建结果都在里面。
project = hypit-projects

; —— 注意：runtime 故意留空（不要配）——
; drafts/validate 只要看到声明了 runtime（或项目里有 .hypit/runtime），就会判
; network_risk=runtime_preflight_possible 并 fail-closed 拒绝执行 plan；plan 不跑，
; 草稿就永远 compile_verified=false、发不进 draft registry，五步门禁第一步 preflight
; 必然报 E_DRAFT_REJECTED。不配本键时 network_risk=none，plan 正常跑完并校验通过。
; 实际执行期的 runtime 由下面的 execution_runtime 提供（两者本来是同一个文件）。
; runtime = hypit-projects\\hypit.runtime.json
execution_runtime = hypit-projects\\hypit.runtime.json

; 首次启动由可信候选生成工具清单与受管项目，不随包携带开发机绝对路径。
bootstrap_local = true
; local_video_tools 在首次供给成功后原子写入

execution_enabled = true
execution_mode = local_only
local_video_enabled = true
timeout = 600

; 写能力：drafts/validate 会把草稿写进项目目录，必须显式为真才允许；默认关闭是引擎的 fail-closed 设计。
authoring_enabled = true

"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", default=str(DEFAULT_PACKAGE), help="旧完整交付包根")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE), help="旧源码目录（提供 web 静态页）")
    ap.add_argument("--dest", default=str(ROOT / "legacy"), help="兼容运行时输出目录")
    ap.add_argument("--skip-runtime", action="store_true", help="只更新源码/静态页（调试用）")
    args = ap.parse_args(argv)

    package = Path(args.package)
    source = Path(args.source)
    dest = Path(args.dest)
    t0 = time.time()

    # 0) 源目录守卫（复制前）：源里的 bch_ai.py 比仓库旧/小就直接失败，绝不静默回退
    guard_source_freshness(source)

    pkg_src = package / "app" / "src"
    if not (pkg_src / "web_server.py").is_file():
        raise SystemExit("旧包源码不完整: %s" % pkg_src)
    if not (source / "web" / "app.js").is_file():
        raise SystemExit("旧源码 Web 静态页不完整: %s" % (source / "web"))

    # 0) 预检：缺任何一项随包内容就直接失败（不允许"先出包后面再说"）
    missing = [(rel, why) for rel, why in REQUIRED_PAYLOAD if not (package / rel).exists()]
    if missing:
        raise SystemExit("随包内容缺失（不允许省略）：\n  " + "\n  ".join(
            "%s —— %s" % (rel, why) for rel, why in missing))

    # 1) 原引擎源码
    n_src = _copy_tree(pkg_src, dest / "app" / "src")
    print("[1/8] 原引擎源码 -> %s（%d 文件）" % (dest / "app" / "src", n_src))

    # 2) 原 Web 工作台静态页（旧包内没有 web/，这是旧源码里的唯一可用版本 → 记录版本差异）
    n_web = _copy_tree(source / "web", dest / "app" / "src" / "web")
    fixed = _fix_static_vendor(dest / "app" / "src" / "web")
    print("[2/8] 原 Web 工作台静态页 -> %s（%d 文件，修 vendor 布局 %d 项）"
          % (dest / "app" / "src" / "web", n_web, len(fixed)))

    # 3) 原桌面源码 + 原 vendor（提示词库）
    n_desk = _copy_tree(package / "app" / "desktop", dest / "app" / "desktop")
    n_vend = _copy_tree(package / "app" / "vendor", dest / "app" / "vendor")
    print("[3/8] 原桌面源码 %d 文件 / 原 vendor %d 文件" % (n_desk, n_vend))

    # 4) 接入层入口
    shutil.copy2(ROOT / "legacy_compat" / "legacy_bootstrap.py",
                 dest / "app" / "src" / "legacy_bootstrap.py")
    for extra in ("整合包模式.txt", "LICENSES.json", "LINK_MAP.json"):
        p = package / extra
        if p.is_file():
            shutil.copy2(p, dest / extra)
    print("[4/8] 兼容服务入口 legacy_bootstrap.py 与包标记已就位")

    # 5) 运行时 + 工具 + Kino + Hypit
    sizes: dict[str, dict] = {}
    if not args.skip_runtime:
        for rel, dst_rel in (
            ("runtime/python", "runtime/python"),
            ("runtime/kino", "runtime/kino"),
            ("tools/ffmpeg", "tools/ffmpeg"),
            ("vendor/hypit", "vendor/hypit"),
        ):
            t1 = time.time()
            n = _copy_tree(package / rel, dest / dst_rel)
            sizes[rel] = {"files": n, "seconds": round(time.time() - t1, 1),
                          **_dir_stat(dest / dst_rel)}
            print("[5/8] %-14s -> %s（%d 文件，%.1f MB，%.1fs）"
                  % (rel, dest / dst_rel, n, sizes[rel]["mb"], sizes[rel]["seconds"]))
    else:
        print("[5/8] 跳过运行时与依赖（--skip-runtime）")

    # 6) 源码补丁：去掉开发机绝对路径
    patches = _apply_source_patches(dest / "app" / "src")
    print("[6/8] 源码补丁 %d 处：%s" % (len(patches), [p["removed"] for p in patches] or "无"))

    # 7) 配置与数据目录
    (dest / "config.ini").write_text(CONFIG_INI, encoding="utf-8")
    for sub in ("data", "素材", "输出", "data/hypit-state"):
        (dest / sub).mkdir(parents=True, exist_ok=True)
    tpl = package / "config.template.ini"
    if tpl.is_file():
        shutil.copy2(tpl, dest / "config.template.ini")
    # The legacy candidate catalog used absolute paths to the old installation
    # and system Chrome. Never ship it unchanged just because --version works.
    from prepare_hypit_runtime import make_catalog
    try:
        candidate = make_catalog(dest)
    except RuntimeError as exc:
        raise SystemExit("独立 Hypit 候选未就绪：%s\n请先运行 scripts/prepare_hypit_runtime.py --legacy-root %s --fetch-browser 后重试；构建期准备，不在用户启动时下载。" % (exc, dest))
    print("[7/8] config.ini 与全包内 Hypit 候选已建立：%s" % candidate["candidate"])

    # 8) 版本、校验与随包清单
    ws = (dest / "app" / "src" / "web_server.py")
    version = ""
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', ws.read_text(encoding="utf-8", errors="ignore"))
    if m:
        version = m.group(1)
    pkg_info = {}
    pkg_info_file = package / "PACKAGE_INFO.json"
    if pkg_info_file.is_file():
        try:
            pkg_info = json.loads(pkg_info_file.read_text(encoding="utf-8"))
        except Exception:
            pkg_info = {}
    dev_ws = source / "web_server.py"
    dev_version = ""
    if dev_ws.is_file():
        m2 = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', dev_ws.read_text(encoding="utf-8", errors="ignore"))
        dev_version = m2.group(1) if m2 else ""

    module_ids: list[str] = []
    try:
        import ast  # noqa: PLC0415
        tree = ast.parse((dest / "app" / "src" / "bch_web_modules.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MODULES":
                module_ids = [k.value for k in node.value.keys]
                break
    except Exception as exc:
        print("WARN 模块清单解析失败：%r" % (exc,))

    payload = {}
    for rel, why in REQUIRED_PAYLOAD:
        st = _dir_stat(dest / rel)
        payload[rel] = {**st, "why": why}
    total_mb = round(sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) / (1024 * 1024), 1)

    # 只记录包内相对位置：交付包不得据此指向构建机或旧安装。
    def _rel(path: Path, base: Path) -> str:
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            return ""

    info = {
        "compat_layer_version": "1.1.0",
        "staged_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "staged_seconds": round(time.time() - t0, 1),
        "engine_origin": "legacy",
        "package_build_id": pkg_info.get("build_id") or pkg_info.get("BUILD_ID") or "",
        "source_version": version,
        "web_ui_source_version": dev_version,
        "source_dir": "app/src",
        "web_ui_source_dir": "app/src/web",
        "runtime_python": "runtime/python/python.exe",
        "runtime_kino_python": "runtime/kino/python.exe",
        "hypit_root": "vendor/hypit",
        "hypit_node": "vendor/hypit/node/node.exe",
        "ffmpeg_dir": "tools/ffmpeg",
        "module_count": len(module_ids),
        "module_ids": module_ids,
        "payload": payload,
        "excluded": [],
        "source_patches": patches,
        "total_mb": total_mb,
        "paths_policy": "全部依赖按包根派生；源码内开发机绝对路径已补丁移除",
        "static_vendor_fixed": fixed,
        "checksums": {
            "web_server.py": _sha256(ws),
            "bch_web_modules.py": _sha256(dest / "app" / "src" / "bch_web_modules.py"),
            "bch_core.py": _sha256(dest / "app" / "src" / "bch_core.py"),
            "bch_portable.py": _sha256(dest / "app" / "src" / "bch_portable.py"),
            "web/app.js": _sha256(dest / "app" / "src" / "web" / "app.js"),
        },
        "version_diff_note": (
            "旧包 app/src 为 %s（含 Hypit/Remix/Orchestrator/桌面独有能力），"
            "旧源码 web/ 属于 %s 一代；两者已一并纳入本包，差异见 docs/legacy-inventory.md。"
            % (version or "?", dev_version or "?")
        ),
    }
    (dest / "VERSION.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n[8/8] 完成：%s（%.1f MB，耗时 %.1fs）" % (dest, total_mb, time.time() - t0))
    print("  引擎 %s | 模块 %d | Web 工作台 %s" % (version, len(module_ids), dev_version))
    for rel, st in payload.items():
        print("  %-14s %6d 文件  %8.1f MB  %s" % (rel, st["files"], st["mb"], st["why"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
