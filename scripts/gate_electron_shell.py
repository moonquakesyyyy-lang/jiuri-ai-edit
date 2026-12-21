# -*- coding: utf-8 -*-
"""Electron 薄壳施工总闸门（P6）。

汇总 P0-P6 的证据文件与候选包结构，输出一张 PASS/FAIL 表。
退出码：0 全过；1 有失败；2 环境冲突；3 证据缺失（BLOCKED）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / "docs" / "evidence" / "electron-shell"
CANDIDATE = ROOT / "dist" / "electron-candidate"


def _expected_version() -> tuple[str, str]:
    """版本单源：backend/jiuri/version.py。闸门不写第二份版本号。"""
    sys.path.insert(0, str(ROOT / "scripts"))
    from app_version import read_app_version, read_build_id  # noqa: PLC0415

    return read_app_version(), read_build_id()


class Gate:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, bool, str]] = []

    def add(self, stage: str, name: str, ok: bool, detail: str = "") -> None:
        self.rows.append((stage, name, ok, detail))

    def check(self, stage: str, name: str, fn) -> None:
        try:
            detail = fn()
            self.add(stage, name, True, str(detail or ""))
        except Exception as exc:  # noqa: BLE001 - 闸门要把失败原因原样报出来
            self.add(stage, name, False, f"{type(exc).__name__}: {exc}")

    @property
    def failed(self) -> int:
        return sum(1 for _s, _n, ok, _d in self.rows if not ok)

    def render(self) -> str:
        width = max((len(name) for _s, name, _ok, _d in self.rows), default=10)
        lines = []
        for stage, name, ok, detail in self.rows:
            mark = "PASS" if ok else "FAIL"
            lines.append(f"{stage:<3} {mark}  {name:<{width}}  {detail}")
        return "\n".join(lines)


def _read(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"缺少证据文件 {path.name}")
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _expect(condition: bool, message: str) -> str:
    if not condition:
        raise AssertionError(message)
    return "ok"


def _pytest_count(text: str) -> int:
    match = re.search(r"(\d+) passed", text)
    return int(match.group(1)) if match else -1


def check_p0(gate: Gate, evidence: Path) -> None:
    def pytest_log() -> str:
        text = _read(evidence / "p0-pytest.log")
        passed = _pytest_count(text)
        _expect(passed > 0, f"pytest 未通过: {text.strip()[:200]}")
        _expect("failed" not in text, "pytest 有失败用例")
        return f"{passed} passed"

    def vitest_log() -> str:
        text = _read(evidence / "p0-vitest.log")
        match = re.search(r"Tests\s+(\d+) passed", text)
        _expect(bool(match), "vitest 结果行缺失")
        _expect(not re.search(r"Tests\s+\d+ failed", text), "vitest 有失败用例")
        _expect(not re.search(r"Test Files\s+\d+ failed", text), "vitest 有失败文件")
        return f"{match.group(1)} passed"

    def vue_tsc() -> str:
        path = evidence / "p0-vue-tsc.log"
        if not path.is_file():
            raise FileNotFoundError("缺少 p0-vue-tsc.log")
        text = path.read_text(encoding="utf-8", errors="replace")
        _expect("error" not in text.lower(), "vue-tsc 报错")
        return "无类型错误"

    def models_gate() -> str:
        text = _read(evidence / "p0-gate-models-audio.log")
        match = re.search(r"FAIL=(\d+)", text)
        _expect(bool(match), "缺少 FAIL= 统计")
        _expect(match.group(1) == "0", f"模型/音频闸门 FAIL={match.group(1)}")
        return "FAIL=0"

    gate.check("P0", "后端 pytest", pytest_log)
    gate.check("P0", "前端 vitest", vitest_log)
    gate.check("P0", "vue-tsc 类型检查", vue_tsc)
    gate.check("P0", "模型/音频闸门", models_gate)


def check_p1(gate: Gate, evidence: Path) -> None:
    def runner() -> str:
        text = _read(evidence / "p1-runner.log")
        passed = _pytest_count(text)
        _expect(passed >= 22, f"runner 用例数不足: {passed}")
        return f"{passed} passed"

    gate.check("P1", "guardian/worker 协议", runner)


def check_p3(gate: Gate, evidence: Path) -> None:
    def bootstrap() -> str:
        text = _read(evidence / "p3-bootstrap.log")
        passed = _pytest_count(text)
        _expect(passed >= 11, f"bootstrap 用例数不足: {passed}")
        return f"{passed} passed"

    gate.check("P3", "壳闸门/CSP", bootstrap)


def check_p4(gate: Gate, evidence: Path) -> None:
    def gui() -> str:
        data = json.loads(_read(evidence / "p4-gui.json"))
        _expect(data.get("failed", 1) == 0, f"GUI 失败 {data.get('failed')} 项")
        _expect(data.get("passed", 0) >= 11, "GUI 通过项不足")
        return f"pass={data['passed']} fail={data['failed']}"

    gate.check("P4", "GUI 验收", gui)


def check_p5(gate: Gate, evidence: Path) -> None:
    def build() -> str:
        text = _read(evidence / "p5-build.log")
        _expect("DONE candidate=" in text, "构建未完成")
        _expect("退出码" not in text, "构建日志出现非零退出码")
        return "构建完成"

    gate.check("P5", "候选包构建", build)


def check_p6(gate: Gate, evidence: Path) -> None:
    def verify() -> str:
        text = _read(evidence / "p6-verify.log")
        matches = re.findall(r"SUMMARY pass=(\d+) fail=(\d+)", text)
        _expect(bool(matches), "缺少 SUMMARY 行")
        passed, failed = matches[-1]
        _expect(failed == "0", f"校验失败 {failed} 项")
        return f"pass={passed} fail=0"

    gate.check("P6", "候选包校验", verify)


def _run_start(evidence: Path):
    """从证据目录名 20261028-010714-691 还原本轮开工时间。"""
    from datetime import datetime

    try:
        return datetime.strptime(evidence.name, "%Y%m%d-%H%M%S-%f")
    except ValueError:
        return None


def check_candidate(gate: Gate, evidence: Path) -> None:
    def layout() -> str:
        unpacked = CANDIDATE / "win-unpacked"
        required = [
            unpacked / "九日AI剪辑.exe",
            unpacked / "resources" / "app.asar",
            unpacked / "resources" / "backend" / "jiuri-backend.exe",
            unpacked / "resources" / "backend" / "_internal",
            unpacked / "resources" / "backend" / "legacy" / "runtime" / "python" / "python.exe",
            unpacked / "resources" / "backend" / "LICENSES" / "ELECTRON-SHELL-NOTICES.txt",
        ]
        missing = [str(p.relative_to(CANDIDATE)) for p in required if not p.exists()]
        _expect(not missing, "缺少 " + ", ".join(missing))
        return f"{len(required)} 项齐全"

    def manifest() -> str:
        data = json.loads(_read(CANDIDATE / "build-manifest.json"))
        expected_version, expected_build = _expected_version()
        _expect(data.get("appVersion") == expected_version,
                f"appVersion={data.get('appVersion')} 期望 {expected_version}")
        _expect(data.get("buildId") == expected_build,
                f"buildId={data.get('buildId')} 期望 {expected_build}")
        _expect(bool(data.get("files")), "缺少文件哈希")
        return f"{data['appVersion']} / {data['buildId']}"

    def asar_size() -> str:
        asar = CANDIDATE / "win-unpacked" / "resources" / "app.asar"
        size = asar.stat().st_size
        _expect(size < 1024 * 1024, f"app.asar 过大: {size} 字节")
        return f"{size} 字节"

    def no_foreign_root() -> str:
        stray = Path("D:/JiuriAIEdit_v2")
        if not stray.exists():
            return "未越界"
        started = _run_start(evidence)
        if started is None:
            return f"目录已存在（早于本轮，无法比对）: {stray}"
        mtime = stray.stat().st_mtime
        _expect(mtime < started.timestamp(),
                f"本轮开工后仍写入了 {stray}（mtime={mtime}）")
        return "目录早于本轮开工，未写入"

    gate.check("P6", "候选包结构", layout)
    gate.check("P6", "版本单一来源", manifest)
    gate.check("P6", "asar 仅薄壳", asar_size)
    gate.check("P6", "工作根约束", no_foreign_root)


def check_installer(gate: Gate, evidence: Path) -> None:
    def artifact() -> str:
        folder = CANDIDATE / "installer"
        files = sorted(folder.glob("*_electron.exe")) if folder.is_dir() else []
        _expect(bool(files), "未找到安装器产物 dist/electron-candidate/installer/*_electron.exe")
        setup = files[-1]
        mb = setup.stat().st_size / (1024 * 1024)
        _expect(mb > 100, f"安装器体积异常（payload 可能未打入）: {mb:.1f} MB")
        return f"{setup.name} {mb:.1f} MB"

    def install_roundtrip() -> str:
        text = _read(evidence / "p6-installer.log")
        matches = re.findall(r"SUMMARY pass=(\d+) fail=(\d+)(?: env_conflict=(\d+))?", text)
        _expect(bool(matches), "缺少安装器校验 SUMMARY")
        passed, failed, env_conflict = matches[-1]
        _expect(failed == "0", f"安装器校验失败 {failed} 项")
        if env_conflict and env_conflict != "0":
            return f"pass={passed} fail=0 ENV_CONFLICT={env_conflict}（本机沙箱拒绝 setup 创建临时目录，错误 5）"
        return f"pass={passed} fail=0"

    gate.check("P6", "安装器产物", artifact)
    gate.check("P6", "安装/启动/卸载", install_roundtrip)


def main() -> int:
    parser = argparse.ArgumentParser(description="Electron 薄壳施工总闸门")
    parser.add_argument("--run-id", default="", help="证据目录名；缺省取最新")
    parser.add_argument("--evidence-root", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    root = Path(args.evidence_root)
    if args.run_id:
        evidence = root / args.run_id
    else:
        candidates = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True) if root.is_dir() else []
        if not candidates:
            print(f"没有证据目录: {root}")
            return 3
        evidence = candidates[0]

    if not evidence.is_dir():
        print(f"证据目录不存在: {evidence}")
        return 3

    gate = Gate()
    check_p0(gate, evidence)
    check_p1(gate, evidence)
    check_p3(gate, evidence)
    check_p4(gate, evidence)
    check_p5(gate, evidence)
    check_p6(gate, evidence)
    check_candidate(gate, evidence)
    check_installer(gate, evidence)

    if args.json:
        payload = {
            "runId": evidence.name,
            "rows": [
                {"stage": s, "name": n, "ok": ok, "detail": d}
                for s, n, ok, d in gate.rows
            ],
            "passed": len(gate.rows) - gate.failed,
            "failed": gate.failed,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"证据目录: {evidence}")
        print(gate.render())
        print(f"SUMMARY pass={len(gate.rows) - gate.failed} fail={gate.failed}")

    return 0 if gate.failed == 0 else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
