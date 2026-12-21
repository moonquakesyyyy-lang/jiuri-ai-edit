#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Electron 整改真实门禁（R4）。

与旧 `gate_electron_shell.py` 的区别——旧版只检查「字段非空」，等于自己给自己发证书：

1. 结果结构化：每条检查输出 `jiuri-remediation-result/1` 记录，带 id / status / detail / evidence。
2. 清单逐文件重算 SHA256，并双向核对（声明缺失、产物未声明都算失败）。
3. asar 内容在 Python 里直接解析头部，不依赖 node，也不只看体积。
4. 证据必须带原生退出码；空日志没有退出码 = BLOCKED，不是 PASS。
5. 正常入口与兼容模式分表：compat 的 PASS 不能算 normal 的 PASS。
6. `--self-test` 用合成夹具证明门禁真的会失败（负例集）。

退出码：0=PASS，1=FAIL，2=ENV_CONFLICT，3=BLOCKED。
优先级：FAIL > ENV_CONFLICT > BLOCKED > SKIP > PASS。

用法：
    python scripts/gate_electron_remediation.py --run-id 20261028-173755
    python scripts/gate_electron_remediation.py --self-test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TZ = timezone(timedelta(hours=8))
SCHEMA = "jiuri-remediation-result/1"
DEFAULT_EVIDENCE = ROOT / "docs" / "evidence" / "electron-remediation"
DEFAULT_CANDIDATE = ROOT / "dist" / "electron-candidate"

PASS, FAIL, ENV, BLOCKED, SKIP = "PASS", "FAIL", "ENV_CONFLICT", "BLOCKED", "SKIP"
EXIT_CODES = {PASS: 0, FAIL: 1, ENV: 2, BLOCKED: 3, SKIP: 0}
PRIORITY = (FAIL, ENV, BLOCKED, SKIP, PASS)

#: 候选包必须存在的产物（相对 win-unpacked）。
REQUIRED_ARTIFACTS = [
    "九日AI剪辑.exe",
    "jiuri-shell.exe",
    "resources/app.asar",
    "resources/backend/jiuri-backend.exe",
    "resources/backend/_internal",
    "resources/backend/legacy/runtime/python/python.exe",
    "resources/backend/LICENSES/ELECTRON-SHELL-NOTICES.txt",
]
#: 必须出现在 build-manifest.json 里的产物（缺一条就是清单不完整）。
DECLARED_ARTIFACTS = [
    "九日AI剪辑.exe",
    "jiuri-shell.exe",
    "resources/app.asar",
    "resources/backend/jiuri-backend.exe",
]
#: 薄壳 asar 允许的文件集合（多一个少一个都算失败）。
ASAR_ALLOWED = {
    "/main.cjs", "/preload.cjs", "/ipc.cjs", "/backend-client.cjs",
    "/data-root.cjs", "/updater.cjs", "/build-meta.json", "/package.json",
}
LAUNCHER_MAX_BYTES = 512 * 1024
SHELL_MIN_BYTES = 100 * 1024 * 1024
ASAR_MAX_BYTES = 1024 * 1024


# ---------------------------------------------------------------- 基础工具
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    return raw.decode("utf-8", errors="replace")


def asar_list(path: Path) -> list[str]:
    """直接解析 asar 头部（pickle 格式），不依赖 node。"""
    data = path.read_bytes()
    if len(data) < 16:
        raise ValueError("asar 文件过小")
    json_len = struct.unpack("<I", data[12:16])[0]
    if json_len <= 0 or 16 + json_len > len(data):
        raise ValueError(f"asar 头部长度异常: {json_len}")
    header = json.loads(data[16:16 + json_len].decode("utf-8"))

    out: list[str] = []

    def walk(node: dict, prefix: str) -> None:
        for name, meta in (node.get("files") or {}).items():
            if isinstance(meta, dict) and "files" in meta:
                walk(meta, prefix + "/" + name)
            else:
                out.append(prefix + "/" + name)

    walk(header, "")
    return sorted(out)


def expected_version() -> tuple[str, str]:
    sys.path.insert(0, str(ROOT / "scripts"))
    from app_version import read_app_version, read_build_id  # noqa: PLC0415

    return read_app_version(), read_build_id()


def read_version_info(path: Path) -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    from electron_launcher_build import read_version_info as _read  # noqa: PLC0415

    return _read(path)


# ---------------------------------------------------------------- 结果
class Result:
    def __init__(self, run_id: str, stage: str) -> None:
        self.run_id = run_id
        self.stage = stage
        self.checks: list[dict] = []

    def add(self, cid: str, status: str, detail: str,
            evidence: list[str] | None = None) -> None:
        self.checks.append({"id": cid, "status": status, "detail": detail,
                            "evidence": evidence or []})

    def run(self, cid: str, fn) -> None:
        try:
            status, detail, evidence = fn()
        except FileNotFoundError as exc:
            self.add(cid, BLOCKED, f"证据缺失: {exc}", [])
        except Exception as exc:  # noqa: BLE001 - 门禁要把失败原因原样报出来
            self.add(cid, FAIL, f"{type(exc).__name__}: {exc}", [])
        else:
            self.add(cid, status, detail, evidence)

    @property
    def summary(self) -> dict:
        counts = {key: 0 for key in (PASS, FAIL, ENV, BLOCKED, SKIP)}
        for item in self.checks:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        return counts

    @property
    def verdict(self) -> str:
        counts = self.summary
        for status in PRIORITY:
            if counts.get(status, 0):
                return status
        return PASS

    def to_dict(self) -> dict:
        verdict = self.verdict
        return {
            "schema": SCHEMA,
            "runId": self.run_id,
            "stage": self.stage,
            "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
            "checks": self.checks,
            "summary": self.summary,
            "verdict": verdict,
            "exitCode": EXIT_CODES[verdict],
        }

    def render(self) -> str:
        width = max((len(c["id"]) for c in self.checks), default=10)
        lines = [f"{c['status']:<12} {c['id']:<{width}}  {c['detail']}" for c in self.checks]
        counts = self.summary
        lines.append(
            "SUMMARY " + " ".join(f"{k}={v}" for k, v in counts.items())
            + f" verdict={self.verdict}")
        return "\n".join(lines)


# ---------------------------------------------------------------- 候选包检查
def check_artifacts(candidate: Path):
    unpacked = candidate / "win-unpacked"
    if not unpacked.is_dir():
        return BLOCKED, f"缺少 {unpacked}", []
    missing = [rel for rel in REQUIRED_ARTIFACTS if not (unpacked / rel).exists()]
    if missing:
        return FAIL, "缺少 " + ", ".join(missing), []
    launcher = unpacked / "九日AI剪辑.exe"
    shell = unpacked / "jiuri-shell.exe"
    if launcher.stat().st_size > LAUNCHER_MAX_BYTES:
        return FAIL, f"九日AI剪辑.exe {launcher.stat().st_size} 字节，疑似仍是 Electron 本体", []
    if shell.stat().st_size < SHELL_MIN_BYTES:
        return FAIL, f"jiuri-shell.exe 只有 {shell.stat().st_size} 字节", []
    return PASS, f"{len(REQUIRED_ARTIFACTS)} 项齐全", []


def check_manifest_rehash(candidate: Path):
    manifest_path = candidate / "build-manifest.json"
    if not manifest_path.is_file():
        return BLOCKED, "缺少 build-manifest.json", []
    data = read_json(manifest_path)
    declared = data.get("files") or {}
    if not declared:
        return FAIL, "manifest 没有文件哈希", []

    unpacked = candidate / "win-unpacked"
    problems: list[str] = []
    normalised: set[str] = set()
    for rel, expected in declared.items():
        norm = str(rel).replace("\\", "/")
        normalised.add(norm)
        target = unpacked / norm
        if not target.is_file():
            problems.append(f"声明但缺失 {norm}")
            continue
        actual = sha256_file(target)
        if actual.lower() != str(expected).lower():
            problems.append(f"哈希不符 {norm}")
    for rel in DECLARED_ARTIFACTS:
        if rel not in normalised:
            problems.append(f"产物未声明 {rel}")
    if problems:
        return FAIL, "; ".join(problems), [str(manifest_path)]
    return PASS, f"{len(declared)} 个文件哈希一致", [str(manifest_path)]


def check_manifest_identity(candidate: Path):
    manifest_path = candidate / "build-manifest.json"
    if not manifest_path.is_file():
        return BLOCKED, "缺少 build-manifest.json", []
    data = read_json(manifest_path)
    app_version, build_id = expected_version()
    if data.get("appVersion") != app_version:
        return FAIL, f"appVersion={data.get('appVersion')} 期望 {app_version}", []
    if data.get("buildId") != build_id:
        return FAIL, f"buildId={data.get('buildId')} 期望 {build_id}", []
    return PASS, f"{app_version} / {build_id}", [str(manifest_path)]


def check_asar(candidate: Path):
    asar = candidate / "win-unpacked" / "resources" / "app.asar"
    if not asar.is_file():
        return BLOCKED, "缺少 app.asar", []
    size = asar.stat().st_size
    if size > ASAR_MAX_BYTES:
        return FAIL, f"app.asar 过大: {size} 字节", []
    files = set(asar_list(asar))
    extra = sorted(files - ASAR_ALLOWED)
    missing = sorted(ASAR_ALLOWED - files)
    if extra:
        return FAIL, "asar 含非薄壳文件: " + ", ".join(extra), []
    if missing:
        return FAIL, "asar 缺少: " + ", ".join(missing), []
    return PASS, f"{len(files)} 个文件，{size} 字节", []


def check_launcher_version(candidate: Path):
    exe = candidate / "win-unpacked" / "九日AI剪辑.exe"
    if not exe.is_file():
        return BLOCKED, "缺少 九日AI剪辑.exe", []
    app_version, build_id = expected_version()
    info = read_version_info(exe)
    product = str(info.get("ProductVersion") or "")
    if not product.startswith(app_version):
        return FAIL, f"ProductVersion={product} 期望前缀 {app_version}", []
    if build_id and build_id not in product:
        return FAIL, f"ProductVersion={product} 未包含构建号 {build_id}", []
    return PASS, product, []


def check_shell_version(candidate: Path):
    """Electron 本体：只验「是 PE 且体积对」，版本号是 Electron 自己的，不是应用版本。"""
    exe = candidate / "win-unpacked" / "jiuri-shell.exe"
    if not exe.is_file():
        return BLOCKED, "缺少 jiuri-shell.exe", []
    with exe.open("rb") as fh:
        magic = fh.read(2)
    if magic != b"MZ":
        return FAIL, "jiuri-shell.exe 不是 PE 文件", []
    size = exe.stat().st_size
    if size < SHELL_MIN_BYTES:
        return FAIL, f"jiuri-shell.exe 只有 {size} 字节", []
    info = read_version_info(exe)
    product = str(info.get("ProductVersion") or "")
    if not product:
        return FAIL, "jiuri-shell.exe 缺少版本资源", []
    return PASS, f"PE {size} 字节 ProductVersion={product}", []


# ---------------------------------------------------------------- 证据检查
EXIT_RE = re.compile(r"nativeExitCode=(-?\d+)")
#: 这些日志必须有原生退出码文件；其余日志（安装器/GUI）由各自的 SUMMARY/JSON 自证。
EXIT_REQUIRED = {"backend", "frontend-tests", "frontend-types", "shell-tests",
                 "models-audio-gate"}


def check_evidence_exitcodes(evidence: Path):
    """空日志没有退出码 = BLOCKED；有退出码但非零 = FAIL。"""
    logs = sorted(p for p in evidence.glob("*.log*") if p.is_file())
    if not logs:
        return BLOCKED, "证据目录没有任何日志", []
    problems: list[str] = []
    blocked: list[str] = []
    for log in logs:
        stem = log.name.split(".log")[0]
        exit_file = evidence / f"{stem}.exit.txt"
        text = read_text(log)
        if exit_file.is_file():
            match = EXIT_RE.search(read_text(exit_file))
            if not match:
                blocked.append(f"{exit_file.name} 无法解析退出码")
                continue
            if int(match.group(1)) != 0:
                problems.append(f"{log.name} 原生退出码 {match.group(1)}")
            # 退出码 0 且日志为空 = 静默成功（如 vue-tsc -b），不算缺证据
            continue
        if not text.strip():
            blocked.append(f"{log.name} 为空且无退出码")
        elif stem in EXIT_REQUIRED:
            blocked.append(f"{log.name} 缺少退出码文件")
    if problems:
        return FAIL, "; ".join(problems), []
    if blocked:
        return BLOCKED, "; ".join(blocked), []
    return PASS, f"{len(logs)} 份日志均带退出码", []


def check_gui_table(evidence: Path, mode: str):
    path = evidence / f"p4-gui-{mode}.json"
    if not path.is_file():
        return BLOCKED, f"缺少 p4-gui-{mode}.json", []
    data = read_json(path)
    if data.get("mode") != mode:
        return FAIL, f"结果表 mode={data.get('mode')} 与文件名 {mode} 不符", [str(path)]
    if data.get("envConflict") is True:
        # 本机跑不起来 ≠ 产品失败，但也绝不能算 PASS
        return ENV, (f"本机无法启动 {mode} 入口: "
                     f"{str(data.get('error') or '')[:120]}"), [str(path)]
    if data.get("failed", 1) != 0:
        return FAIL, f"failed={data.get('failed')}", [str(path)]
    if data.get("passed", 0) < 11:
        return FAIL, f"passed={data.get('passed')} 不足 11 项", [str(path)]
    return PASS, f"pass={data['passed']} fail=0 mode={mode}", [str(path)]


def check_gui_mode_separation(evidence: Path):
    """compat 的 PASS 不能算 normal 的 PASS。"""
    normal = evidence / "p4-gui-normal.json"
    if not normal.is_file():
        return BLOCKED, "缺少正常入口结果表 p4-gui-normal.json", []
    data = read_json(normal)
    if data.get("compat") is True:
        return FAIL, "正常入口结果表标记为 compat，属于模式冒充", [str(normal)]
    if data.get("mode") != "normal":
        return FAIL, f"正常入口结果表 mode={data.get('mode')}", [str(normal)]
    return PASS, "正常入口与兼容模式分表", [str(normal)]


def check_gui_runid(evidence: Path):
    tables = sorted(evidence.glob("p4-gui-*.json"))
    if not tables:
        return BLOCKED, "没有 GUI 结果表", []
    wrong = []
    for path in tables:
        data = read_json(path)
        if data.get("runId") != evidence.name:
            wrong.append(f"{path.name} runId={data.get('runId')}")
    if wrong:
        return FAIL, "; ".join(wrong), []
    return PASS, f"{len(tables)} 张结果表 RunId 一致", []


def check_models_audio(evidence: Path):
    path = evidence / "models-audio-gate.log.utf8.txt"
    if not path.is_file():
        return BLOCKED, "缺少 models-audio-gate 日志", []
    text = read_text(path)
    match = re.search(r"FAIL=(\d+)", text)
    if not match:
        return FAIL, "缺少 FAIL= 统计", [str(path)]
    if match.group(1) != "0":
        return FAIL, f"FAIL={match.group(1)}", [str(path)]
    return PASS, "FAIL=0", [str(path)]


def check_version_literals(evidence: Path):
    path = evidence / "models-audio-gate.log.utf8.txt"
    if not path.is_file():
        return BLOCKED, "缺少 models-audio-gate 日志", []
    text = read_text(path)
    line = next((ln for ln in text.splitlines() if "版本字面量扫描" in ln), "")
    if not line:
        return FAIL, "缺少版本字面量扫描行", [str(path)]
    match = re.search(r"(\d+)\s*处", line)
    if not match:
        return FAIL, f"无法解析: {line.strip()}", [str(path)]
    if match.group(1) != "0":
        return FAIL, f"{match.group(1)} 处", [str(path)]
    return PASS, "0 处", [str(path)]


def check_payload(run_id: str, dist_root: Path):
    """R5 干净载荷：目录载荷 + bin + 清单 + 随包 node，四件齐全且自洽。"""
    out_root = dist_root / run_id
    if not out_root.is_dir():
        return BLOCKED, f"缺少 {out_root}", []
    audit_path = out_root / "payload-audit.json"
    bin_path = out_root / "payload.bin"
    manifest_path = out_root / "payload-manifest.json"
    node_path = out_root / "node.exe"
    missing = [p.name for p in (audit_path, bin_path, manifest_path, node_path)
               if not p.is_file()]
    if missing:
        return BLOCKED, "缺少 " + ", ".join(missing), []

    audit = read_json(audit_path)
    manifest = read_json(manifest_path)
    problems: list[str] = []
    if audit.get("schema") != "jiuri-electron-payload-manifest/1":
        problems.append(f"审计清单 schema={audit.get('schema')}")
    if manifest.get("format") != "jiuri-payload-v1":
        problems.append(f"安装清单 format={manifest.get('format')}")
    if manifest.get("standalone") is not True:
        problems.append("安装清单不是 standalone")
    if manifest.get("fileCount") != audit.get("fileCount"):
        problems.append(f"文件数不一致 {manifest.get('fileCount')} vs {audit.get('fileCount')}")
    if manifest.get("totalBytes") != audit.get("totalBytes"):
        problems.append("字节数不一致")
    if bin_path.stat().st_size != manifest.get("totalBytes"):
        problems.append(f"payload.bin {bin_path.stat().st_size} 与清单 {manifest.get('totalBytes')} 不符")
    # 逐条校验 offset 连续，防止清单被手改
    offset = 0
    for entry in manifest.get("files", []):
        if entry.get("offset") != offset:
            problems.append(f"offset 断链: {entry.get('path')}")
            break
        offset += entry.get("size", 0)
    if problems:
        return FAIL, "; ".join(problems), [str(manifest_path)]

    budget = audit.get("pathBudget") or {}
    detail = (f"{manifest['fileCount']} 文件 / {manifest['totalBytes'] / 2**30:.2f} GiB，"
              f"最长路径 {budget.get('maxFilePath')}/{budget.get('filePathLimit')}")
    if not budget.get("withinBudget"):
        return FAIL, detail + "（超预算）", [str(audit_path)]
    return PASS, detail, [str(audit_path), str(manifest_path)]


def check_installer(run_id: str, dist_root: Path):
    folder = dist_root / run_id / "install"
    files = sorted(folder.glob("*_electron.exe")) if folder.is_dir() else []
    if not files:
        return BLOCKED, f"未找到安装器产物: {folder}", []
    setup = files[-1]
    mb = setup.stat().st_size / (1024 * 1024)
    if mb < 100:
        return FAIL, f"安装器体积异常 {mb:.1f} MB", [str(setup)]
    return PASS, f"{setup.name} {mb:.1f} MB", [str(setup)]


def check_installer_roundtrip(evidence: Path):
    log = evidence / "p6-installer.log"
    if not log.is_file():
        return BLOCKED, "缺少 p6-installer.log", []
    matches = re.findall(r"SUMMARY pass=(\d+) fail=(\d+)(?: env_conflict=(\d+))?",
                         read_text(log))
    if not matches:
        return BLOCKED, "缺少安装器 SUMMARY", [str(log)]
    passed, failed, env_conflict = matches[-1]
    if failed != "0":
        return FAIL, f"安装器校验失败 {failed} 项", [str(log)]
    if env_conflict and env_conflict != "0":
        return ENV, (f"pass={passed} fail=0 ENV_CONFLICT={env_conflict}"
                     "（本机沙箱拒绝 setup 创建临时目录）"), [str(log)]
    return PASS, f"pass={passed}", [str(log)]


# ---------------------------------------------------------------- 组装
def build_result(run_id: str, evidence: Path, candidate: Path,
                 dist_root: Path | None = None) -> Result:
    dist_root = dist_root or (ROOT / "dist" / "electron-remediation")
    result = Result(run_id, "R4")
    result.run("candidate.artifacts", lambda: check_artifacts(candidate))
    result.run("candidate.manifest.rehash", lambda: check_manifest_rehash(candidate))
    result.run("candidate.manifest.identity", lambda: check_manifest_identity(candidate))
    result.run("candidate.asar.allowlist", lambda: check_asar(candidate))
    result.run("candidate.launcher.version", lambda: check_launcher_version(candidate))
    result.run("candidate.shell.version", lambda: check_shell_version(candidate))
    result.run("evidence.exitcodes", lambda: check_evidence_exitcodes(evidence))
    result.run("evidence.runid", lambda: check_gui_runid(evidence))
    result.run("gui.normal", lambda: check_gui_table(evidence, "normal"))
    result.run("gui.compat", lambda: check_gui_table(evidence, "compat"))
    result.run("gui.mode-separation", lambda: check_gui_mode_separation(evidence))
    result.run("gate.models-audio", lambda: check_models_audio(evidence))
    result.run("gate.version-literals", lambda: check_version_literals(evidence))
    result.run("payload.clean", lambda: check_payload(run_id, dist_root))
    result.run("installer.artifact", lambda: check_installer(run_id, dist_root))
    result.run("installer.roundtrip", lambda: check_installer_roundtrip(evidence))
    return result


# ---------------------------------------------------------------- 负例集
def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link_or_copy(source: Path, target: Path) -> None:
    import os
    import shutil

    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _fixture(root: Path, launcher: Path | None = None,
             shell: Path | None = None) -> tuple[Path, Path, Path]:
    """合成一个「全绿」的候选包 + 证据目录 + R5 产物，供负例逐条破坏。"""
    candidate = root / "candidate"
    unpacked = candidate / "win-unpacked"
    (unpacked / "resources" / "backend" / "_internal").mkdir(parents=True)
    (unpacked / "resources" / "backend" / "legacy" / "runtime" / "python").mkdir(parents=True)
    (unpacked / "resources" / "backend" / "LICENSES").mkdir(parents=True)
    if launcher is not None:
        _link_or_copy(launcher, unpacked / "九日AI剪辑.exe")
    else:
        (unpacked / "九日AI剪辑.exe").write_bytes(b"launcher")
    if shell is not None:
        _link_or_copy(shell, unpacked / "jiuri-shell.exe")
    else:
        (unpacked / "jiuri-shell.exe").write_bytes(b"MZ" + b"x" * (SHELL_MIN_BYTES + 1))
    (unpacked / "resources" / "backend" / "jiuri-backend.exe").write_bytes(b"backend")
    (unpacked / "resources" / "backend" / "legacy" / "runtime" / "python" / "python.exe").write_bytes(b"py")
    (unpacked / "resources" / "backend" / "LICENSES" / "ELECTRON-SHELL-NOTICES.txt").write_text("x", encoding="utf-8")

    header = {"files": {}}
    node = header
    for name in ("main.cjs", "preload.cjs", "ipc.cjs", "backend-client.cjs",
                 "data-root.cjs", "updater.cjs", "build-meta.json", "package.json"):
        node["files"][name] = {"size": 1, "offset": "0"}
    payload = json.dumps(header).encode("utf-8")
    blob = struct.pack("<I", 4) + struct.pack("<I", len(payload) + 8) \
        + struct.pack("<I", len(payload) + 4) + struct.pack("<I", len(payload)) + payload
    (unpacked / "resources" / "app.asar").write_bytes(blob)

    app_version, build_id = expected_version()
    declared = {}
    for rel in DECLARED_ARTIFACTS:
        declared[rel.replace("/", "\\")] = sha256_file(unpacked / rel)
    _write(candidate / "build-manifest.json", json.dumps({
        "runId": "fixture", "appVersion": app_version, "buildId": build_id,
        "files": declared}, ensure_ascii=False))

    evidence = root / "evidence" / "20261028-000000-000"
    evidence.mkdir(parents=True)
    for name in ("backend", "frontend-tests", "shell-tests"):
        _write(evidence / f"{name}.log.utf8.txt", "ok\n")
        _write(evidence / f"{name}.exit.txt", "nativeExitCode=0\n")
    _write(evidence / "models-audio-gate.log.utf8.txt",
           "PASS     scripts 版本字面量扫描    0 处\n总判定：PASS   PASS=41 FAIL=0\n")
    _write(evidence / "models-audio-gate.exit.txt", "nativeExitCode=0\n")
    for mode in ("normal", "compat"):
        _write(evidence / f"p4-gui-{mode}.json", json.dumps({
            "runId": evidence.name, "mode": mode, "compat": mode == "compat",
            "passed": 12, "failed": 0}, ensure_ascii=False))
    _write(evidence / "p6-installer.log", "SUMMARY pass=9 fail=0\n")

    # R5 产物：干净载荷 + bin + 清单 + 随包 node + 安装器
    dist_root = root / "dist"
    out_root = dist_root / evidence.name
    out_root.mkdir(parents=True)
    payload_files = {
        "九日AI剪辑.exe": b"launcher",
        "resources/app.asar": b"asar",
    }
    payload_dir = out_root / "payload"
    for rel, blob in payload_files.items():
        target = payload_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    entries = []
    offset = 0
    for rel in sorted(payload_files):
        blob = payload_files[rel]
        entries.append({"path": rel, "offset": offset, "size": len(blob),
                        "sha256": hashlib.sha256(blob).hexdigest()})
        offset += len(blob)
    (out_root / "payload.bin").write_bytes(b"".join(payload_files[r] for r in sorted(payload_files)))
    _write(out_root / "payload-manifest.json", json.dumps({
        "format": "jiuri-payload-v1", "standalone": True, "files": entries,
        "directories": [], "fileCount": len(entries), "totalBytes": offset},
        ensure_ascii=False))
    _write(out_root / "payload-audit.json", json.dumps({
        "schema": "jiuri-electron-payload-manifest/1", "fileCount": len(entries),
        "totalBytes": offset,
        "pathBudget": {"maxFilePath": 200, "filePathLimit": 259,
                       "maxDirPath": 180, "dirPathLimit": 247, "withinBudget": True}},
        ensure_ascii=False))
    (out_root / "node.exe").write_bytes(b"MZ")
    (out_root / "install").mkdir()
    (out_root / "install" / f"九日AI剪辑_Setup_{app_version}_electron.exe").write_bytes(
        b"x" * (101 * 1024 * 1024))
    return candidate, evidence, dist_root


def self_test() -> int:
    import shutil
    import tempfile

    # 真实 launcher（带版本资源）与「PE 形状的 100 MB 本体」各做一份模板，
    # 每个夹具用硬链接引用，避免 10 次 100 MB 写入。
    tpl_dir = Path(tempfile.mkdtemp(prefix="jiuri-gate-tpl-"))
    launcher_tpl = tpl_dir / "launcher.exe"
    shell_tpl = tpl_dir / "jiuri-shell.exe"
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        from app_version import read_app_version, read_build_id  # noqa: PLC0415
        from electron_launcher_build import compile_launcher  # noqa: PLC0415

        record = compile_launcher(tpl_dir / "build", read_app_version(), read_build_id())
        shutil.copy2(record["output"], launcher_tpl)
        with shell_tpl.open("wb") as fh:
            fh.write(launcher_tpl.read_bytes())
            fh.truncate(SHELL_MIN_BYTES + 4096)
    except Exception as exc:  # noqa: BLE001 - 模板失败要明确报出来，不能静默降级
        print(f"FAIL  夹具模板准备失败: {type(exc).__name__}: {exc}")
        shutil.rmtree(tpl_dir, ignore_errors=True)
        return 1

    cases: list[tuple[str, callable, str]] = []

    def gate(fx):
        candidate, evidence, dist_root = fx
        return build_result(evidence.name, evidence, candidate, dist_root)

    def _base(root: Path):
        return gate(_fixture(root, launcher_tpl, shell_tpl))

    def case(name: str, mutate, expected: str) -> None:
        cases.append((name, mutate, expected))

    def stale_manifest(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        manifest = read_json(fx[0] / "build-manifest.json")
        manifest["files"]["resources\\app.asar"] = "0" * 64
        _write(fx[0] / "build-manifest.json", json.dumps(manifest, ensure_ascii=False))
        return gate(fx)

    def missing_file(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        (fx[0] / "win-unpacked" / "resources" / "app.asar").unlink()
        return gate(fx)

    def extra_asar_file(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        header = {"files": {name: {"size": 1, "offset": "0"} for name in
                            ("main.cjs", "preload.cjs", "ipc.cjs", "backend-client.cjs",
                             "data-root.cjs", "updater.cjs", "build-meta.json", "package.json", "evil.js")}}
        payload = json.dumps(header).encode("utf-8")
        blob = struct.pack("<I", 4) + struct.pack("<I", len(payload) + 8) \
            + struct.pack("<I", len(payload) + 4) + struct.pack("<I", len(payload)) + payload
        (fx[0] / "win-unpacked" / "resources" / "app.asar").write_bytes(blob)
        manifest = read_json(fx[0] / "build-manifest.json")
        manifest["files"]["resources\\app.asar"] = sha256_file(
            fx[0] / "win-unpacked" / "resources" / "app.asar")
        _write(fx[0] / "build-manifest.json", json.dumps(manifest, ensure_ascii=False))
        return gate(fx)

    def tampered_log(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        _write(fx[1] / "backend.exit.txt", "nativeExitCode=1\n")
        return gate(fx)

    def wrong_runid(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        data = read_json(fx[1] / "p4-gui-normal.json")
        data["runId"] = "19990101-000000-000"
        _write(fx[1] / "p4-gui-normal.json", json.dumps(data, ensure_ascii=False))
        return gate(fx)

    def empty_log(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        _write(fx[1] / "frontend-tests.log.utf8.txt", "")
        (fx[1] / "frontend-tests.exit.txt").unlink()
        return gate(fx)

    def mixed_failed(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        data = read_json(fx[1] / "p4-gui-compat.json")
        data["failed"] = 1
        _write(fx[1] / "p4-gui-compat.json", json.dumps(data, ensure_ascii=False))
        return gate(fx)

    def installer_env_conflict(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        _write(fx[1] / "p6-installer.log", "SUMMARY pass=8 fail=0 env_conflict=1\n")
        return gate(fx)

    def compat_masquerade(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        data = read_json(fx[1] / "p4-gui-normal.json")
        data["compat"] = True
        _write(fx[1] / "p4-gui-normal.json", json.dumps(data, ensure_ascii=False))
        return gate(fx)

    def payload_bin_mismatch(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        out_root = fx[2] / fx[1].name
        (out_root / "payload.bin").write_bytes(b"short")
        return gate(fx)

    def payload_over_budget(root: Path):
        fx = _fixture(root, launcher_tpl, shell_tpl)
        audit = read_json(fx[2] / fx[1].name / "payload-audit.json")
        audit["pathBudget"]["maxFilePath"] = 279
        audit["pathBudget"]["withinBudget"] = False
        _write(fx[2] / fx[1].name / "payload-audit.json",
               json.dumps(audit, ensure_ascii=False))
        return gate(fx)

    case("全绿夹具", _base, PASS)
    case("清单过期（哈希不符）", stale_manifest, FAIL)
    case("产物缺失", missing_file, FAIL)
    case("asar 多出文件", extra_asar_file, FAIL)
    case("日志退出码非零", tampered_log, FAIL)
    case("RunId 不符", wrong_runid, FAIL)
    case("空日志无退出码", empty_log, BLOCKED)
    case("混合失败", mixed_failed, FAIL)
    case("安装器 ENV_CONFLICT", installer_env_conflict, ENV)
    case("compat 冒充 normal", compat_masquerade, FAIL)
    case("payload.bin 与清单不符", payload_bin_mismatch, FAIL)
    case("载荷路径超预算", payload_over_budget, FAIL)

    failures = 0
    try:
        for name, mutate, expected in cases:
            root = Path(tempfile.mkdtemp(prefix="jiuri-gate-selftest-"))
            try:
                result = mutate(root)
                actual = result.verdict
                detail = "" if actual == expected else " | " + "; ".join(
                    f"{c['id']}={c['status']}" for c in result.checks
                    if c["status"] not in (PASS, SKIP))
            finally:
                shutil.rmtree(root, ignore_errors=True)
            ok = actual == expected
            if not ok:
                failures += 1
            print(f"{'PASS' if ok else 'FAIL'}  {name:<24} 期望 {expected:<12} "
                  f"实际 {actual}{detail}")
    finally:
        shutil.rmtree(tpl_dir, ignore_errors=True)

    print(f"SUMMARY cases={len(cases)} failed={failures}")
    return 0 if failures == 0 else 1


# ---------------------------------------------------------------- 入口
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Electron 整改真实门禁（R4）")
    parser.add_argument("--run-id", default="", help="证据目录名；缺省取最新")
    parser.add_argument("--evidence-root", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--candidate", default=str(DEFAULT_CANDIDATE))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--report", default="", help="把结构化结果写入该路径")
    parser.add_argument("--self-test", action="store_true", help="跑负例集")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    root = Path(args.evidence_root)
    if args.run_id:
        evidence = root / args.run_id
    else:
        candidates = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True) \
            if root.is_dir() else []
        if not candidates:
            print(f"没有证据目录: {root}")
            return 3
        evidence = candidates[0]
    if not evidence.is_dir():
        print(f"证据目录不存在: {evidence}")
        return 3

    result = build_result(evidence.name, evidence, Path(args.candidate))
    payload = result.to_dict()

    if args.report:
        target = Path(args.report)
        if not target.is_absolute():
            target = ROOT / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"证据目录: {evidence}")
        print(result.render())
    return payload["exitCode"]


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
