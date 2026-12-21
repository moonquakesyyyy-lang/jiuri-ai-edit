#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_release_alignment.py —— 发版门禁：后端 exe、前端 dist、源码版本三者必须同一批。

背景：docs/evidence/newbie-acceptance/newbie-20261030-1506 R1。安装目录里前端是新构建、
后端 exe 是旧包，旧包缺 `jiuri.agent_session_api` 和 `POST /api/v1/assets/scan`，
界面显示「引擎就绪」但素材扫描 405、Agent 对话 404。

检查分两层：
  静态（不启动进程，两种布局都做）：
    1. PyInstaller PYZ 里有 jiuri.api / jiuri.agent_session_api
    2. jiuri.api 字节码常量里有 "/api/v1/assets/scan"；agent_session_api 里有 "/api/v1/agent"
    3. 包内 jiuri.version 的 APP_VERSION / API_VERSION / BUILD_ID == 源码 backend/jiuri/version.py
    4. 包内 frontend/dist/build-info.json（vite 构建时写入）== 包内后端版本
  实机（仅 Electron 布局 jiuri-backend.exe，用 --mode worker 私有协议起本地服务）：
    5. GET  /api/v1/health 的 app.version / app.api_version == build-info.json
    6. 服务端实际下发的 /build-info.json == health 版本（证明服务的是同批前端）
    7. POST /api/v1/assets/scan 不是 404/405
    8. GET  /api/v1/agent/contract、/api/v1/agent/sessions、/api/v1/agent/selection/agent 路由存在

用法：
    python scripts/verify_release_alignment.py --target dist/electron-candidate/win-unpacked
    python scripts/verify_release_alignment.py --target D:/J2 --no-source-check   # 只看已装目录自洽
    python scripts/verify_release_alignment.py --target dist/九日AI剪辑            # pywebview 旧布局，仅静态

--target 可以是：安装根（含 resources/backend/jiuri-backend.exe）、backend 目录、
pywebview onedir（含 九日AI剪辑.exe），或直接给 exe 路径。

退出码：0 全部通过；1 有检查失败；2 参数/环境问题（找不到 exe、读不了归档）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

ELECTRON_EXE = "jiuri-backend.exe"
PYWEBVIEW_EXE = "九日AI剪辑.exe"
REQUIRED_MODULES = ("jiuri.api", "jiuri.agent_session_api", "jiuri.version")


class Report:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, ok: bool | None, detail: str = "") -> bool:
        status = "SKIP" if ok is None else ("PASS" if ok else "FAIL")
        self.items.append({"check": name, "status": status, "detail": detail})
        print(f"{status} {name}: {detail}", flush=True)
        return bool(ok)

    @property
    def failed(self) -> int:
        return sum(1 for i in self.items if i["status"] == "FAIL")

    @property
    def passed(self) -> int:
        return sum(1 for i in self.items if i["status"] == "PASS")


# ---------------------------------------------------------------- 定位
def resolve_exe(target: Path) -> tuple[Path, str]:
    """返回 (exe, layout)；layout 为 electron / pywebview。"""
    if target.is_file():
        return target, ("electron" if target.name.lower() == ELECTRON_EXE else "pywebview")
    for rel, layout in (
        (Path("resources") / "backend" / ELECTRON_EXE, "electron"),
        (Path(ELECTRON_EXE), "electron"),
        (Path(PYWEBVIEW_EXE), "pywebview"),
    ):
        exe = target / rel
        if exe.is_file():
            # 安装根本身也有 九日AI剪辑.exe（launcher），所以 electron 优先
            return exe, layout
    raise FileNotFoundError(f"{target} 下找不到 {ELECTRON_EXE} 或 {PYWEBVIEW_EXE}")


def frontend_dist_of(exe: Path) -> Path:
    return exe.parent / "_internal" / "frontend" / "dist"


# ---------------------------------------------------------------- 静态
def _code_strings(code: types.CodeType):
    for const in code.co_consts:
        if isinstance(const, str):
            yield const
        elif isinstance(const, types.CodeType):
            yield from _code_strings(const)


def _as_code(obj) -> types.CodeType:
    if isinstance(obj, types.CodeType):
        return obj
    if isinstance(obj, tuple):  # 旧版 PyInstaller: (is_pkg, code)
        for part in obj:
            if isinstance(part, types.CodeType):
                return part
    raise TypeError(f"PYZ 条目不是 code 对象: {type(obj)!r}")


def open_pyz(exe: Path):
    from PyInstaller.archive.readers import CArchiveReader

    carchive = CArchiveReader(str(exe))
    names = [n for n in carchive.toc.keys() if n.lower().endswith(".pyz")]
    if not names:
        raise RuntimeError(f"{exe} 内没有 PYZ 归档（不是 PyInstaller onedir 产物？）")
    return carchive.open_embedded_archive(names[0])


def packaged_version(pyz) -> dict:
    """执行包内 jiuri.version 的字节码（只有常量赋值）取版本，不靠常量顺序猜。"""
    namespace: dict = {"__name__": "jiuri.version"}
    exec(_as_code(pyz.extract("jiuri.version")), namespace)  # noqa: S102 - 自家构建产物
    return {
        "app_version": str(namespace.get("APP_VERSION", "")),
        "api_version": str(namespace.get("API_VERSION", "")),
        "build_id": str(namespace.get("BUILD_ID", "")),
    }


def source_version() -> dict:
    namespace: dict = {}
    exec((ROOT / "backend" / "jiuri" / "version.py").read_text(encoding="utf-8"), namespace)  # noqa: S102
    return {
        "app_version": str(namespace["APP_VERSION"]),
        "api_version": str(namespace["API_VERSION"]),
        "build_id": str(namespace.get("BUILD_ID", "")),
    }


def check_static(report: Report, exe: Path, source_check: bool) -> dict | None:
    try:
        pyz = open_pyz(exe)
    except Exception as exc:  # 归档读不了属于环境问题，交给 main 返回 2
        raise RuntimeError(f"读取 PYZ 失败: {exc!r}") from exc
    modules = set(pyz.toc.keys())

    missing = [m for m in REQUIRED_MODULES if m not in modules]
    report.add("PYZ 模块", not missing,
               "缺少 " + ", ".join(missing) if missing else ", ".join(REQUIRED_MODULES))

    if "jiuri.api" in modules:
        found = "/api/v1/assets/scan" in set(_code_strings(_as_code(pyz.extract("jiuri.api"))))
        report.add("路由 POST /api/v1/assets/scan（字节码）", found,
                   "jiuri.api 已注册" if found else "jiuri.api 里没有这条路由，是旧包")
    if "jiuri.agent_session_api" in modules:
        strings = set(_code_strings(_as_code(pyz.extract("jiuri.agent_session_api"))))
        ok = "/api/v1/agent" in strings and "/sessions" in strings
        report.add("路由 /api/v1/agent/*（字节码）", ok,
                   "agent_session_api 前缀与 /sessions 都在" if ok else "agent_session_api 缺路由常量")

    if "jiuri.version" not in modules:
        return None
    packed = packaged_version(pyz)
    report.add("包内后端版本", True,
               f"{packed['app_version']} / api {packed['api_version']} / {packed['build_id']}")
    if source_check:
        src = source_version()
        same = src == packed
        report.add("包内版本 == 源码 version.py", same,
                   "一致" if same else f"源码 {src} ≠ 包内 {packed}（后端没用当前工作树重打）")
    return packed


def read_build_info(dist: Path) -> dict | None:
    path = dist / "build-info.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def check_frontend(report: Report, dist: Path, packed: dict | None) -> dict | None:
    if not (dist / "index.html").is_file():
        report.add("包内前端 dist", False, f"缺少 {dist / 'index.html'}")
        return None
    info = read_build_info(dist)
    if info is None:
        report.add("前端 build-info.json", False,
                   f"{dist} 没有 build-info.json：前端不是用带版本注入的 vite.config 构建的")
        return None
    report.add("前端 build-info.json", True,
               f"{info.get('app_version')} / api {info.get('api_version')} @ {info.get('built_at')}")
    if packed is not None:
        same = (str(info.get("app_version")) == packed["app_version"]
                and str(info.get("api_version")) == packed["api_version"])
        report.add("前端版本 == 包内后端版本", same,
                   "一致" if same else
                   f"前端 {info.get('app_version')}/{info.get('api_version')} ≠ "
                   f"后端 {packed['app_version']}/{packed['api_version']}")
    return info


# ---------------------------------------------------------------- 实机（Electron worker 协议）
class Worker:
    """按 desktop/backend_runner.py 的 JSONL 协议起一个独立 worker。"""

    def __init__(self, exe: Path, data_dir: Path, log_path: Path, timeout: float, *, legacy_enabled: bool = False):
        self.exe = exe
        self.data_dir = data_dir
        self.timeout = timeout
        self.legacy_enabled = legacy_enabled
        self.secret = secrets.token_hex(24)
        self.lines: queue.Queue = queue.Queue()
        self.log = open(log_path, "wb")
        env = dict(os.environ)
        for key in ("JIURI_SHELL_GATE", "JIURI_BOOTSTRAP_SECRET", "JIURI_ELECTRON_TEST_FAIL_JOB"):
            env.pop(key, None)
        env["JIURI_DATA_DIR"] = str(data_dir)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            [str(exe), "--mode", "worker", "--data-dir", str(data_dir)] + ([] if legacy_enabled else ["--no-legacy"]),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            cwd=str(exe.parent), env=env, creationflags=flags)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            try:
                self.lines.put(json.loads(raw.decode("utf-8")))
            except ValueError:
                continue
        self.lines.put(None)

    def send(self, request_id: str, op: str, args: dict | None = None, auth: bool = True) -> None:
        msg = {"protocol": 1, "id": request_id, "op": op, "args": args or {}}
        if auth:
            msg["auth"] = self.secret
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def wait_for(self, predicate, what: str) -> dict:
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                msg = self.lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if msg is None:
                raise RuntimeError(f"worker 在 {what} 前退出（exit={self.proc.poll()}）")
            if msg.get("event") == "EXIT":
                raise RuntimeError(f"worker 在 {what} 前报 EXIT: {msg.get('error')}")
            if predicate(msg):
                return msg
        raise TimeoutError(f"等待 {what} 超时（{self.timeout:.0f}s）")

    def start(self) -> dict:
        self.send("v-init", "INIT", {"secret": self.secret, "dataDir": str(self.data_dir),
                                     "shellGate": False, "legacyEnabled": self.legacy_enabled}, auth=False)
        init = self.wait_for(lambda m: m.get("id") == "v-init", "INIT 回应")
        if not init.get("ok"):
            raise RuntimeError(f"INIT 失败: {init.get('error')}")
        self.send("v-start", "START")
        started = self.wait_for(lambda m: m.get("id") == "v-start", "START 回应")
        if not started.get("ok"):
            raise RuntimeError(f"START 失败: {started.get('error')}")
        return self.wait_for(lambda m: m.get("event") == "READY", "READY")

    def stop(self) -> None:
        try:
            if self.proc.poll() is None:
                self.send("v-stop", "STOP")
                self.proc.wait(timeout=15)
        except Exception:
            pass
        if self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self.log.close()


def http(method: str, url: str, token: str = "", body: dict | None = None,
         timeout: float = 20) -> tuple[int, dict | str]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    text = raw.decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def _route_exists(status: int, payload) -> bool:
    """404/405 或兜底路由的「资源不存在: api/...」都算路由不存在。"""
    if status in (404, 405):
        message = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
        # 业务 404（比如会话不存在）不会带兜底路由的这句话；405 一律视为没注册
        return status == 404 and "资源不存在: api/" not in message
    return True


def check_live(report: Report, exe: Path, build_info: dict | None, timeout: float,
               keep_logs: bool, work_root: Path) -> None:
    # 默认放仓库下 .smoke-release-gate/（已被 .gitignore 的 .smoke*/ 覆盖）。
    # 实测本机 r18 worker 在 %TEMP% 下建 data\logs 会 WinError 5（r17 不会），放仓库内正常。
    work = Path(work_root) / f"run-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    work.mkdir(parents=True)
    data_dir = work / "data"
    material = work / "material"
    data_dir.mkdir()
    material.mkdir()
    log_path = work / "worker-stderr.log"
    worker = Worker(exe, data_dir, log_path, timeout)
    try:
        try:
            ready = worker.start()
        except Exception as exc:
            tail = log_path.read_bytes()[-1500:].decode("utf-8", "replace") if log_path.exists() else ""
            report.add("实机启动后端（worker）", False, f"{exc}；stderr 尾部: {tail.strip()[-600:]}")
            return
        base = str(ready.get("baseUrl") or "").rstrip("/")
        token = str(ready.get("sessionToken") or "")
        report.add("实机启动后端（worker）", bool(base and token),
                   f"READY appVersion={ready.get('appVersion')} buildId={ready.get('buildId')}")
        if not base or not token:
            return

        status, health = http("GET", base + "/api/v1/health", token)
        app = health.get("app", {}) if isinstance(health, dict) else {}
        h_ver, h_api = str(app.get("version", "")), str(app.get("api_version", ""))
        report.add("GET /api/v1/health", status == 200, f"HTTP {status} app.version={h_ver} app.api_version={h_api}")
        if build_info is not None:
            same = h_ver == str(build_info.get("app_version")) and h_api == str(build_info.get("api_version"))
            report.add("health 版本 == 前端 build-info", same,
                       "一致" if same else f"health {h_ver}/{h_api} ≠ 前端 "
                       f"{build_info.get('app_version')}/{build_info.get('api_version')}")
        frontend = health.get("frontend", {}) if isinstance(health, dict) else {}
        report.add("health.frontend 使用 dist", bool(frontend.get("built")),
                   f"mode={frontend.get('mode')} root={frontend.get('root')}")

        status, served = http("GET", base + "/build-info.json")
        served_ok = (status == 200 and isinstance(served, dict)
                     and str(served.get("app_version")) == h_ver
                     and str(served.get("api_version")) == h_api)
        report.add("服务端下发的前端版本 == health", served_ok,
                   f"HTTP {status} {served}" if isinstance(served, dict) else
                   f"HTTP {status} /build-info.json 不存在（回落成了 index.html）")

        status, payload = http("POST", base + "/api/v1/assets/scan", token,
                               {"root": str(material), "max_depth": 0, "max_files": 1})
        report.add("POST /api/v1/assets/scan", status not in (404, 405) and status < 500,
                   f"HTTP {status}" + ("" if status == 200 else f" {str(payload)[:160]}"))

        for path in ("/api/v1/agent/contract", "/api/v1/agent/sessions",
                     "/api/v1/agent/selection/agent"):
            status, payload = http("GET", base + path, token)
            report.add(f"GET {path}", _route_exists(status, payload) and status < 500,
                       f"HTTP {status}" + ("" if status == 200 else f" {str(payload)[:160]}"))
    finally:
        worker.stop()
        if keep_logs:
            print(f"     实机日志保留在 {work}")
        else:
            import shutil
            shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- Hypit 门禁
#: 安装目录里 Hypit 运行时的相对位置（新旧布局都试）。
HYPIT_LAYOUTS = ("legacy", "backend/legacy", "resources/backend/legacy",
                 "resources/legacy", "_internal/legacy")
#: 判定「运行时被裁剪」的关键文件：只要它缺失/为空，CLI 一定跑不起来。
HYPIT_SENTINELS = (
    "vendor/hypit/packages/loader/src/node/distribution-resolution.ts",
    "vendor/hypit/packages/html-video/src/index.ts",
    "vendor/hypit/node_modules/@hypit/video/src/index.ts",
    "vendor/hypit/bin/hypit.mjs",
    "vendor/hypit/node/node.exe",
)
def find_legacy_root(exe: Path) -> Path | None:
    """从可执行文件往上找带 `vendor/hypit/catalog.json` 的 legacy 目录。"""
    for parent in [exe.parent, *list(exe.parents)[:5]]:
        for name in HYPIT_LAYOUTS:
            candidate = parent / name
            if (candidate / "vendor" / "hypit" / "catalog.json").is_file():
                return candidate
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _hypit_candidate(catalog: dict) -> dict | None:
    candidates = catalog.get("candidates") if isinstance(catalog, dict) else None
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        return candidates[0]
    return None


def check_hypit(report: Report, exe: Path, probe_browser: bool = True) -> None:
    """Hypit 运行时门禁：catalog 哈希 → 运行时完整性 → 执行开关 → 浏览器实测。

    这四项各自独立记分：少任何一项都会让「装完能不能出片」变成不可知。
    浏览器实测刻意放在最后且允许失败——它在 Low IL 目录下会崩，那正是要报出来的。
    """
    legacy_root = find_legacy_root(exe)
    if legacy_root is None:
        report.add("Hypit 运行时定位", False,
                   "安装目录里找不到 legacy/vendor/hypit/catalog.json（旧版是不是没打进去？）")
        return
    hypit = legacy_root / "vendor" / "hypit"
    report.add("Hypit 运行时定位", True, f"{legacy_root}")

    try:
        catalog = json.loads((hypit / "catalog.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.add("Hypit catalog 解析", False, f"{type(exc).__name__}: {exc}")
        return
    candidate = _hypit_candidate(catalog)
    if candidate is None:
        report.add("Hypit catalog 解析", False, "catalog 里没有 candidates[0]")
        return
    report.add("Hypit catalog 解析", True,
               f"id={candidate.get('id')} internal_test_only={candidate.get('internal_test_only')}")

    # 1) 关键文件哈希：catalog 记的 sha256 必须与实物一致（防止换文件不改清单）
    hashed, mismatched, missing = 0, [], []
    for key in ("node", "cli"):
        entry = candidate.get(key) or {}
        rel, expect = entry.get("path"), entry.get("sha256")
        target = legacy_root / rel if rel else None
        if not target or not target.is_file():
            missing.append(key)
            continue
        hashed += 1
        if expect and _sha256(target) != expect:
            mismatched.append(key)
    chrome = (candidate.get("chrome") or {}).get("real") or {}
    if chrome.get("path"):
        target = legacy_root / chrome["path"]
        if target.is_file():
            hashed += 1
            if chrome.get("sha256") and _sha256(target) != chrome["sha256"]:
                mismatched.append("chrome")
        else:
            missing.append("chrome")
    ok_hash = not mismatched and not missing and hashed >= 3
    report.add("Hypit 运行时哈希 == catalog", ok_hash,
               f"核对 {hashed} 项" + (f"；不符 {mismatched}" if mismatched else "")
               + (f"；缺失 {missing}" if missing else ""))

    # 2) 运行时完整性：装机后被裁掉 packages/*/src 会报 ERR_MODULE_NOT_FOUND，
    #    而且报错点在 loader 里，看起来像「环境问题」，极难自证。这里直接判死。
    absent = [rel for rel in HYPIT_SENTINELS if not (legacy_root / rel).is_file()]
    src_dirs = sorted(p for p in (hypit / "packages").glob("*/src") if p.is_dir()) \
        if (hypit / "packages").is_dir() else []
    empty_src = [p.parent.name for p in src_dirs if not any(p.iterdir())]
    ok_tree = not absent and not empty_src and len(src_dirs) >= 10
    detail = f"packages/*/src 目录 {len(src_dirs)} 个"
    if absent:
        detail += f"；缺关键文件 {absent[:3]}"
    if empty_src:
        detail += f"；空 src {empty_src[:5]}"
    if len(src_dirs) < 10:
        detail += "；少于 10 个（运行时疑似被裁剪，CLI 会报 ERR_MODULE_NOT_FOUND）"
    report.add("Hypit 运行时未被裁剪", ok_tree, detail)
    # 目录计数不能证明依赖可解析：真实加载CLI才能发现node_modules实化入口缺失。
    try:
        cli_probe = subprocess.run(
            [str(hypit / 'node/node.exe'), str(hypit / 'bin/hypit.mjs'), '--help'],
            cwd=str(hypit), capture_output=True, timeout=45)
        output = (cli_probe.stdout + cli_probe.stderr).decode('utf-8', errors='replace')
        report.add('Hypit CLI 实际加载', cli_probe.returncode == 0 and 'ERR_MODULE_NOT_FOUND' not in output,
                   'exit=%d；%s' % (cli_probe.returncode, output[-500:].strip()))
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.add('Hypit CLI 实际加载', False, str(exc))

    # 3) 执行开关：默认必须开着（P0 的结论），且模式只能是 local_only
    try:
        import configparser
        parser = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        parser.read(legacy_root / "config.ini", encoding="utf-8")
        enabled = parser.getboolean("Hypit", "execution_enabled", fallback=False)
        mode = (parser.get("Hypit", "execution_mode", fallback="") or "").strip()
    except Exception as exc:  # noqa: BLE001 - 读不到就判红，不猜
        report.add("Hypit 执行开关", False, f"读 config.ini 失败：{type(exc).__name__}: {exc}")
    else:
        report.add("Hypit 执行开关", enabled and mode == "local_only",
                   f"execution_enabled={enabled} execution_mode={mode!r}（要求 true + local_only）")

    # 4) 浏览器实测：sandbox 开、固定参数、必须产出非空 PNG。
    #    Low 完整性级别的目录会在这里崩 0x80000003 —— 这条就是为它准备的。
    if not probe_browser:
        report.add("Hypit 浏览器截图", None, "--no-hypit-browser")
        return
    executable = (legacy_root / chrome["path"]) if chrome.get("path") else None
    node = hypit / "node" / "node.exe"
    cli = hypit / "bin" / "hypit.mjs"
    if executable is None or not executable.is_file() or not node.is_file() or not cli.is_file():
        report.add("Hypit 浏览器截图", False, "catalog 里没有可用 chrome 路径")
        return
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="hypit-shot-"))
    try:
        page = work / "page.html"
        shot = work / "shot.png"
        page.write_text(
            "<!doctype html><html><body style='margin:0;background:#123456'>"
            "<h1 style='color:#fff;font:700 28px sans-serif;padding:24px'>local capture</h1>"
            "</body></html>", encoding="utf-8")
        args = [str(node), str(cli), "capture", "screenshot", str(page),
                "--to", str(shot), "--browser", str(executable),
                "--viewport", "800x600", "--timeout-ms", "60000", "--json"]
        try:
            env = dict(os.environ)
            env["TEMP"] = str(work / "tmp")
            env["TMP"] = str(work / "tmp")
            (work / "tmp").mkdir()
            # tsx caches its transient loader under %TEMP%\tsx-<user>.
            # Pre-create it so Windows ACL inheritance is applied before the
            # bundled Node process starts.
            (work / "tmp" / ("tsx-" + os.environ.get("USERNAME", "user"))).mkdir()
            proc = subprocess.run(args, cwd=str(work), env=env, capture_output=True, timeout=90,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            code = proc.returncode
            stdout = (proc.stdout or b"").decode("utf-8", "replace").strip()
            stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            report.add("Hypit 浏览器截图", False, f"启动异常 {type(exc).__name__}: {exc}")
            return
        size = shot.stat().st_size if shot.is_file() else 0
        ok = code == 0 and size > 0 and '"format": "hypit.capture@1"' in stdout
        report.add("Hypit 浏览器截图", ok,
                   f"exit={code} png={size}B" +
                   (f"；{stderr[-200:]}" if stderr and not ok else ""))
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="发版门禁：前后端同批 + 关键路由存在")
    parser.add_argument("--target", default=str(ROOT / "dist" / "electron-candidate" / "win-unpacked"),
                        help="安装根 / backend 目录 / onedir / exe 路径")
    parser.add_argument("--no-source-check", action="store_true",
                        help="不和当前工作树 version.py 比对（只验已装目录自洽）")
    parser.add_argument("--no-live", action="store_true", help="跳过实机启动探测")
    parser.add_argument("--no-hypit-browser", action="store_true",
                        help="跳过 Hypit 浏览器截图实测（只做运行时/开关的静态核对）")
    parser.add_argument("--timeout", type=float, default=90.0, help="实机启动等待秒数")
    parser.add_argument("--keep-logs", action="store_true", help="保留实机临时目录与 stderr")
    parser.add_argument("--work-dir", default=str(ROOT / ".smoke-release-gate"),
                        help="实机探测的临时数据根（默认仓库下 .smoke-release-gate/）")
    parser.add_argument("--json", default="", help="把结果另存为 JSON 文件")
    args = parser.parse_args(argv)

    try:
        exe, layout = resolve_exe(Path(args.target).resolve())
    except FileNotFoundError as exc:
        print(f"ERROR {exc}")
        return 2
    print(f"target={exe} layout={layout}")

    report = Report()
    try:
        packed = check_static(report, exe, not args.no_source_check)
    except RuntimeError as exc:
        print(f"ERROR {exc}")
        return 2
    build_info = check_frontend(report, frontend_dist_of(exe), packed)
    # Hypit 是「爆款复刻」的主链路，装完能不能出片必须在这里就有答案，
    # 不能等用户点「出片」才发现运行时被裁了、或浏览器在坏目录里崩。
    check_hypit(report, exe, probe_browser=not args.no_hypit_browser)

    if args.no_live:
        report.add("实机探测", None, "--no-live")
    elif layout != "electron":
        # pywebview 旧布局的 exe 是窗口程序，没有可脚本化的常驻服务入口；静态检查已覆盖模块与路由
        report.add("实机探测", None, "pywebview 布局无 headless 服务入口，只做静态检查")
    else:
        check_live(report, exe, build_info, args.timeout, args.keep_logs, Path(args.work_dir).resolve())

    print(f"SUMMARY pass={report.passed} fail={report.failed}")
    if args.json:
        Path(args.json).write_text(json.dumps({"target": str(exe), "layout": layout,
                                               "pass": report.passed, "fail": report.failed,
                                               "checks": report.items},
                                              ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
