#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch_legacy_hypit_wiring.py —— 把 Hypit 主力化需要的原引擎侧接线变成可重复执行的补丁。

## 为什么需要这个脚本

`legacy/` 整棵树被 `.gitignore` 忽略（里面是 3.3 GB 随包 payload），但原引擎源码也在里面，
由 `scripts/stage_legacy.py` 生成。于是「新增一个 `bch_hypit_*.py` 模块」这件事可以进库
（纯源码，用 `git add -f`），但「在 `web_server.py` 里注册它」不行——那是 97 KB 的既有文件，
强行入库会和 staging 生成物打架。

结果就是审核时能看到 `bch_hypit_replicate.py`，却看不到谁装配它，看起来像「没有入口的孤儿模块」。

本脚本把这部分接线**提取成幂等补丁**：补丁本身入库、可审、可重放，谁 clone 之后跑一次
就得到和开发机一致的 `web_server.py` / `legacy_bootstrap.py`。

## 幂等性

每个补丁点都是「锚点字符串 → 插入块」。锚点在、插入块也已在 → 记为 `already`，不重复写。
任何一处锚点找不到 → 该处记 `missing-anchor` 并让整体退出码非零，**不静默跳过**。

## 用法

```powershell
python scripts\\patch_legacy_hypit_wiring.py --check    # 只报告，不写盘（给门禁/审核用）
python scripts\\patch_legacy_hypit_wiring.py            # 打补丁（默认 --apply）
```

退出码：0 = 全部就绪（含本次打好）／1 = 有补丁点失败／2 = legacy 源码目录不存在（未 staging）
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SRC = ROOT / "legacy" / "app" / "src"

#: 补丁定义。insert_after 给定后，插入块放在锚点行**之后**；否则放在锚点之前。
#: anchor 必须是文件里唯一的字符串（脚本会断言出现次数）。
PATCHES: tuple[dict, ...] = (
    {
        "file": "web_server.py",
        "name": "注册 Hypit 一键出片编排口",
        "anchor": (
            'except Exception as _e:\n'
            '    _HYPIT_EXECUTION_API = None\n'
            '    print("[Hypit] 本地执行 API 注册失败（其它链路不受影响）:", repr(_e))\n'
        ),
        "insert_after": True,
        "block": (
            "\n"
            "\n"
            "# Hypit 一键出片编排（POST /api/hypit/replicate/run|status|cancel，施工任务书 P3a）：\n"
            "# 这一层只做「顺序编排」——每一步都通过进程内 ASGI 自调用上面刚注册的 draft 校验\n"
            "# 与五步执行门禁，令牌、任务授权、预检、审批、ref 铸造全部仍由那些路由自己判定，\n"
            "# 本模块不生成 ref、不缓存 ref、不跳过任何一步。必须注册在执行 API 之后。\n"
            "# 注册失败不影响只读、写 API 与旧链路。\n"
            "try:\n"
            "    import bch_hypit_replicate as _hypit_replicate\n"
            "    _HYPIT_REPLICATE_API = _hypit_replicate.register_routes(\n"
            "        app, store_provider=_get_orch_store, token=_ACCESS_TOKEN)\n"
            "except Exception as _e:\n"
            "    _HYPIT_REPLICATE_API = None\n"
            '    print("[Hypit] 一键出片编排注册失败（其它链路不受影响）:", repr(_e))\n'
        ),
        "marker": "_HYPIT_REPLICATE_API = _hypit_replicate.register_routes",
    },
    {
        "file": "legacy_bootstrap.py",
        "name": "诊断 probes 记入 hypit_replicate",
        "anchor": '("hypit_api", "bch_hypit_api"), ("hypit_execution", "bch_hypit_execution_api"),\n',
        "insert_after": True,
        "block": '        ("hypit_replicate", "bch_hypit_replicate"),\n',
        "marker": '"bch_hypit_replicate"',
    },
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def apply_one(src_root: Path, patch: dict, check_only: bool) -> tuple[str, str]:
    """返回 (status, detail)。status ∈ ok / patched / already / missing-anchor / missing-file。"""
    path = src_root / patch["file"]
    if not path.is_file():
        return "missing-file", str(path)
    text = _read(path)
    if patch["marker"] in text:
        return "already", "接线已在位"
    anchor = patch["anchor"]
    count = text.count(anchor)
    if count != 1:
        return "missing-anchor", f"锚点出现 {count} 次（要求恰好 1 次）"
    if check_only:
        return "patched", "需要打补丁（--check 模式未写盘）"
    backup = path.with_suffix(path.suffix + ".bak")
    if not backup.exists():
        shutil.copy2(path, backup)
    index = text.index(anchor)
    cut = index + len(anchor) if patch["insert_after"] else index
    updated = text[:cut] + patch["block"] + text[cut:]
    path.write_text(updated, encoding="utf-8", newline="\n")
    return "patched", f"已写入（备份 {backup.name}）"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="幂等修补原引擎侧的 Hypit 接线（web_server / legacy_bootstrap）")
    parser.add_argument("--check", action="store_true", help="只报告，不写盘")
    parser.add_argument("--legacy-src", default=str(LEGACY_SRC),
                        help="原引擎源码目录（默认 <repo>/legacy/app/src；测试可指向临时目录）")
    args = parser.parse_args(argv)
    src_root = Path(args.legacy_src).resolve()

    if not src_root.is_dir():
        print(f"ERROR 原引擎源码目录不存在：{src_root}")
        print("      先跑 python scripts\\stage_legacy.py 生成 legacy/，或从交付包拷入。")
        return 2

    failed = 0
    for patch in PATCHES:
        status, detail = apply_one(src_root, patch, args.check)
        label = {"ok": "OK", "patched": "PATCH", "already": "SKIP",
                 "missing-anchor": "FAIL", "missing-file": "FAIL"}.get(status, "?")
        print(f"{label:5} {patch['file']} / {patch['name']}: {detail}")
        if status in ("missing-anchor", "missing-file"):
            failed += 1

    total = len(PATCHES)
    print(f"SUMMARY {total - failed}/{total} 就绪" +
          ("（--check 模式，未写盘）" if args.check else ""))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
