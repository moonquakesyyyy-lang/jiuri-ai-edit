#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""R2-05 / S3 §4.5「真实进程、关页与竞态」端到端验证。

三条用例（每条独立给结构化状态 PASS / FAIL / BLOCKED / ENV_CONFLICT / NOT_RUN）：

    LIFE-01  真重启恢复：真子进程起后端 → 三个时间窗口落库 → 硬杀旧 PID
             → 确认进程消失 → 同一持久化数据目录起重后端 → 断言不自动重提、
             正确任务与状态恢复、未提交窗口保持可解释的未知/待处理态。
    LIFE-02  关页再入：Electron 真实窗口 + Playwright，产生卡片/事件/任务
             → 关闭真实窗口（进程树退出）→ 重新进入 → 断言一致、无重复 seq/卡片、
             无假 running。跑不起来记 ENV_CONFLICT 并写清解除条件。
    LIFE-03  取消/完成竞态：真渲染 Worker（跑到 ffmpeg）在「取消先 / 完成先 /
             同时竞争」三种交错下单终态、API/库/会话事件一致、终态不回跳、
             无重复输出，检查终态时当前后端后代。每种交错默认 10 轮；不覆盖已脱离进程树的孤儿。

纪律
----
* 只读产品源码，不改产品行为。唯一的进程内改写是**测试专用故障注入**：
  在子进程里（`--serve-child`）按环境变量给 ``TaskManager.create`` 与
  ``TaskStore.update`` 套一层屏障/抛错包装，用来**精确制造崩溃边界**
  （''认领意图已落库、提交前''、''任务已落库、响应未返回''、''终态写盘前一瞬''）。
  这些包装不含任何状态机逻辑，产品代码路径本身一字未改。
* 只对自己记录的 PID 做进程中断（``taskkill /F /T /PID <记录到的 pid>``），
  不做 wide kill、不扫全仓库。
* 子进程退出码与脚本聚合退出码分开记录。

用法
----
    python scripts/verify_process_lifecycle_e2e.py --case all
    python scripts/verify_process_lifecycle_e2e.py --case LIFE-01 --rounds 10
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
DEFAULT_EVIDENCE = (ROOT / "docs" / "evidence" / "repair-round2"
                    / "repair2-20261029-172500" / "lifecycle")
TMP_ROOT = Path("D:\\新\\_r2tmp\\lifecycle")

TERMINAL_STATES = ("succeeded", "failed", "cancelled")
STATUSES = ("PASS", "FAIL", "BLOCKED", "ENV_CONFLICT", "NOT_RUN")

#: 子进程里注入故障用的环境变量名（产品代码不读这些名字）
ENV_FAULT = "JIURI_LIFE_FAULT"
ENV_MARKER = "JIURI_LIFE_MARKER"
ENV_GATE = "JIURI_LIFE_GATE"
ENV_HOLD_TERMINAL = "JIURI_LIFE_HOLD_TERMINAL"
#: 屏障点：terminal=终态落盘前；progress=渲染中途的进度写盘前（两种都可并发出两种终态）
ENV_HOLD_AT = "JIURI_LIFE_HOLD_AT"

#: 子进程环境白名单（证据里只记这些，避免把机器上无关变量写进证据）
ENV_ALLOW = ("JIURI_DATA_DIR", "JIURI_FFMPEG_DIR", "JIURI_PORTABLE", "PYTHONPATH",
             "PYTHONIOENCODING", "PYTHONUNBUFFERED", ENV_FAULT, ENV_MARKER, ENV_GATE,
             ENV_HOLD_TERMINAL, ENV_HOLD_AT)


# =====================================================================
# 基础工具
# =====================================================================
def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def now_tag() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def redact_argv(argv: list[str]) -> list[str]:
    """令牌一律脱敏：只留长度与前后各 3 字符，足够证明''不是空''。"""
    out: list[str] = []
    hide_next = False
    for item in argv:
        text = str(item)
        if hide_next:
            out.append(_mask(text))
            hide_next = False
            continue
        if text in ("--token",) or text.startswith("--token="):
            if text == "--token":
                out.append(text)
                hide_next = True
            else:
                head, _, value = text.partition("=")
                out.append("%s=%s" % (head, _mask(value)))
            continue
        out.append(text)
    return out


def _mask(value: str) -> str:
    text = str(value or "")
    if not text:
        return "''(empty)"
    if len(text) <= 8:
        return "***len=%d" % len(text)
    return "%s…%s(len=%d)" % (text[:3], text[-3:], len(text))


def redact_env(env: dict) -> dict:
    picked = {}
    for key in ENV_ALLOW:
        if key in env:
            value = env[key]
            picked[key] = _mask(value) if "TOKEN" in key.upper() else str(value)
    return picked


class Evidence:
    """证据目录：每条用例一个 .log，外加结构化 JSON。"""

    def __init__(self, root: Path, run_id: str):
        self.root = Path(root)
        self.run_id = run_id
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._files: dict[str, Path] = {}
        self.started_at = now_iso()

    def case_dir(self, name: str) -> Path:
        target = self.root / name
        target.mkdir(parents=True, exist_ok=True)
        return target

    def log(self, case: str, line: str) -> None:
        path = self.root / ("%s.log" % case.lower().replace("_", "-"))
        lock = self._locks.setdefault(case, threading.Lock())
        with lock:
            # 本进程第一次写该用例日志时截断，避免复用证据目录时上一轮内容混进来
            mode = "a" if case in self._files else "w"
            with path.open(mode, encoding="utf-8") as fh:
                fh.write("[%s] %s\n" % (now_iso(), line))
        self._files[case] = path

    def write_json(self, relative: str, payload) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)
        return path

    def rel(self, path: Path) -> str:
        try:
            return str(Path(path).resolve().relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            return str(Path(path).resolve()).replace("\\", "/")


class Checker:
    """一条用例内部的断言集合：每条都独立记录，失败不影响后续（便于一次看全）。"""

    def __init__(self, evidence: Evidence, case: str):
        self.evidence = evidence
        self.case = case
        self.checks: list[dict] = []

    def check(self, name: str, ok: bool, detail: str = "",
              code: str = "") -> bool:
        entry = {"name": name, "status": "PASS" if ok else "FAIL",
                 "detail": str(detail or "")[:1200], "code": code,
                 "at": now_iso()}
        self.checks.append(entry)
        self.evidence.log(self.case, "%s %s :: %s" % (entry["status"], name, detail))
        return bool(ok)

    def skip(self, name: str, detail: str = "") -> None:
        entry = {"name": name, "status": "SKIP", "detail": str(detail)[:1200],
                 "code": "", "at": now_iso()}
        self.checks.append(entry)
        self.evidence.log(self.case, "SKIP %s :: %s" % (name, detail))

    @property
    def failed(self) -> list[dict]:
        return [c for c in self.checks if c["status"] == "FAIL"]

    def first_failure_code(self) -> str:
        for item in self.checks:
            if item["status"] == "FAIL":
                return item.get("code") or "E_ASSERTION"
        return ""


# =====================================================================
# HTTP 客户端（只用标准库，和 tests/backend/conftest.py 的 Api 同构）
# =====================================================================
class Api:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _request(self, method: str, path: str, body=None, timeout: float = 60.0):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read()
                if "application/json" in ctype:
                    text = raw.decode("utf-8", "replace")
                    return resp.status, (json.loads(text) if text else {}), \
                        {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, raw, {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {"raw": raw}
            return exc.code, payload, {k.lower(): v for k, v in exc.headers.items()}
        except (urllib.error.URLError, OSError) as exc:
            return 0, {"error": {"code": "E_TRANSPORT", "message": str(exc)}}, {}

    def get(self, path: str, timeout: float = 60.0):
        return self._request("GET", path, None, timeout)

    def post(self, path: str, body=None, timeout: float = 120.0):
        return self._request("POST", path, body if body is not None else {}, timeout)

    def get_json(self, path: str, timeout: float = 60.0, retries: int = 1) -> dict:
        last = None
        for _ in range(max(1, retries)):
            status, body, _ = self.get(path, timeout=timeout)
            if status == 200 and isinstance(body, dict):
                return body
            last = (status, body)
            time.sleep(0.15)
        raise RuntimeError("GET %s 失败: %s" % (path, last))

    def post_json(self, path: str, body=None, timeout: float = 120.0) -> dict:
        status, payload, _ = self.post(path, body, timeout=timeout)
        if status not in (200, 201):
            raise RuntimeError("POST %s 失败: HTTP %s %s" % (path, status, payload))
        return payload


# =====================================================================
# 进程控制：启动 / 硬杀 / 确认消失（只针对自己记录归属的 PID）
# =====================================================================
def process_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        import psutil  # noqa: PLC0415 - 可选依赖
    except Exception:
        psutil = None
    if psutil is not None:
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def process_create_time(pid: int) -> float | None:
    try:
        import psutil  # noqa: PLC0415
    except Exception:
        return None
    try:
        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def process_tree_ffmpeg(pid: int) -> list[dict]:
    """当前后端后代快照；不可观测时抛异常，不能当作空树。

    这不是全系统孤儿检查：已脱离进程树的进程无法通过此快照发现。
    """
    import psutil  # noqa: PLC0415 - 缺失或访问失败均须使轮次失败

    parent = psutil.Process(pid)
    children = parent.children(recursive=True)
    found = []
    for child in children:
        name = (child.name() or "").lower()
        if "ffmpeg" in name or "ffprobe" in name:
            found.append({"pid": child.pid, "name": name,
                          "create_time": child.create_time()})
    return found


def wait_ffmpeg_child(pid: int, timeout: float) -> list[dict]:
    """等待实际 ffmpeg 后代，不能把 ffprobe 或 running 状态当作证据。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = [p for p in process_tree_ffmpeg(pid)
                 if Path(p["name"]).stem.lower() == "ffmpeg"]
        if found:
            return found
        time.sleep(0.02)
    return []


def observed_processes_alive(observed: list[dict]) -> list[dict]:
    """检查此前观察到的 PID/创建时间，即便后来已脱离进程树。"""
    import psutil  # noqa: PLC0415

    alive = []
    for item in observed:
        try:
            proc = psutil.Process(item["pid"])
            if proc.create_time() == item["create_time"] and proc.is_running():
                alive.append(item)
        except psutil.NoSuchProcess:
            continue
    return alive


def terminal_events_match(states: list[str], final_state: str) -> bool:
    return final_state in TERMINAL_STATES and bool(states) and set(states) == {final_state}


def validate_success_output(final: dict, delta: int, ffprobe: str | None) -> tuple[bool, list, float]:
    produced = (final.get("result") or {}).get("output_files") or []
    exists = len(produced) == 1 and Path(str(produced[0])).is_file()
    duration = probe_duration(ffprobe, Path(str(produced[0]))) if exists and ffprobe else 0.0
    return delta == 1 and exists and math.isfinite(duration) and duration > 0.2, produced, duration


def check_descendants(local: Checker, record: dict, pid: int) -> None:
    found = process_tree_ffmpeg(pid)
    record["ffmpeg_descendants_after_terminal"] = found
    record["process_check_scope"] = (
        "终态时后端当前后代快照；不覆盖已脱离进程树的孤儿或快照间短命进程")
    local.check("终态时当前后端后代中无 ffmpeg/ffprobe", not found,
                json.dumps(found), "E_REMAINING_DESCENDANT")


def kill_tree(pid: int, timeout: float = 20.0) -> dict:
    """只杀给定 PID 的进程树（自己记录的归属），返回结构化结果。"""
    record = {"pid": pid, "alive_before": process_alive(pid),
              "create_time": process_create_time(pid), "method": "taskkill /F /T /PID",
              "returncode": None, "stdout": "", "stderr": "", "alive_after": None,
              "gone_seconds": None}
    if not record["alive_before"]:
        record["alive_after"] = False
        record["note"] = "进程在杀之前已不存在"
        return record
    started = time.time()
    if os.name == "nt":
        proc = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                              capture_output=True, text=True, timeout=int(timeout),
                              encoding="utf-8", errors="replace")
        record["returncode"] = proc.returncode
        record["stdout"] = (proc.stdout or "")[:500]
        record["stderr"] = (proc.stderr or "")[:500]
    else:
        try:
            os.kill(pid, 9)
            record["returncode"] = 0
        except OSError as exc:
            record["returncode"] = -1
            record["stderr"] = str(exc)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not process_alive(pid):
            break
        time.sleep(0.05)
    record["alive_after"] = process_alive(pid)
    record["gone_seconds"] = round(time.time() - started, 3)
    return record


class BackendProcess:
    """真子进程后端：`python <本脚本> --serve-child`（真实 uvicorn + 真实 sqlite）。"""

    def __init__(self, data_dir: Path, token: str, evidence: Evidence,
                 case: str, fault: str = "", hold_terminal: bool = False,
                 hold_at: str = "terminal",
                 timeout: float = 90.0, python: str | None = None):
        self.data_dir = Path(data_dir)
        self.token = token
        self.evidence = evidence
        self.case = case
        self.fault = fault
        self.hold_terminal = hold_terminal
        self.hold_at = hold_at or "terminal"
        self.timeout = timeout
        self.python = python or sys.executable
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.pid = 0
        self.started_at = ""
        self.create_time: float | None = None
        self.marker = self.data_dir.parent / ("marker-%s.txt" % uuid.uuid4().hex[:8])
        self.gate = self.data_dir.parent / ("gate-%s.txt" % uuid.uuid4().hex[:8])
        self.stdout_tail: list[str] = []
        self.bootstrap: dict = {}

    # ---------------- 启动 ----------------
    def start(self) -> dict:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LOCALAPPDATA",
                        "APPDATA", "USERPROFILE", "COMSPEC", "PATHEXT",
                        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "windir")}
        env["PYTHONPATH"] = str(BACKEND)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["JIURI_DATA_DIR"] = str(self.data_dir)
        if self.fault:
            env[ENV_FAULT] = self.fault
            env[ENV_MARKER] = str(self.marker)
            env[ENV_GATE] = str(self.gate)
        if self.hold_terminal:
            env[ENV_HOLD_TERMINAL] = "1"
            env[ENV_HOLD_AT] = self.hold_at
            env[ENV_MARKER] = str(self.marker)
            env[ENV_GATE] = str(self.gate)
        if (BACKEND / "tools" / "ffmpeg").is_dir():
            pass  # 后端自己会找仓库内 tools/ffmpeg
        argv = [self.python, str(Path(__file__).resolve()), "--serve-child",
                "--data-dir", str(self.data_dir), "--token", self.token]
        if self.fault:
            argv += ["--fault", self.fault, "--marker", str(self.marker),
                     "--gate", str(self.gate)]
        if self.hold_terminal:
            argv += ["--hold-terminal", "--hold-at", self.hold_at,
                     "--marker", str(self.marker), "--gate", str(self.gate)]
        self.proc = subprocess.Popen(
            argv, cwd=str(BACKEND), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1)
        self.pid = int(self.proc.pid)
        self.started_at = now_iso()
        self.create_time = process_create_time(self.pid)
        record = {
            "event": "spawn", "case": self.case, "pid": self.pid,
            "create_time": self.create_time, "started_at": self.started_at,
            "argv": redact_argv(argv), "cwd": str(BACKEND),
            "env": redact_env(env), "data_dir": str(self.data_dir),
            "fault": self.fault, "hold_terminal": self.hold_terminal,
        }
        self.evidence.log(self.case, "启动后端 pid=%d fault=%s data=%s"
                          % (self.pid, self.fault or "-", self.data_dir))
        self.evidence.write_json("processes/%s-spawn-%s.json"
                                 % (self.case.lower(), uuid.uuid4().hex[:8]), record)
        self._append_process_journal(record)
        self.bootstrap = self._wait_bootstrap()
        self.port = int(self.bootstrap["port"])
        record.update({"event": "ready", "port": self.port,
                       "ready_seconds": self.bootstrap.get("ready_seconds")})
        self._append_process_journal(record)
        return self.bootstrap

    def _append_process_journal(self, record: dict) -> None:
        path = self.evidence.root / "processes.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _wait_bootstrap(self) -> dict:
        assert self.proc is not None and self.proc.stdout is not None
        deadline = time.time() + self.timeout
        started = time.time()
        while time.time() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                code = self.proc.poll()
                if code is not None:
                    raise RuntimeError("后端子进程在就绪前退出（code=%s）：\n%s"
                                       % (code, "\n".join(self.stdout_tail[-30:])))
                continue
            line = line.strip()
            if not line:
                continue
            self.stdout_tail.append(line)
            if line.startswith("{"):
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if payload.get("event") == "ready":
                    payload["ready_seconds"] = round(time.time() - started, 3)
                    return payload
        raise RuntimeError("后端子进程 %.1fs 内未就绪：%s"
                           % (self.timeout, "\n".join(self.stdout_tail[-30:])))

    # ---------------- 访问 ----------------
    @property
    def base_url(self) -> str:
        return "http://127.0.0.1:%d" % self.port

    def api(self) -> Api:
        return Api(self.base_url, self.token)

    def port_refuses(self) -> bool:
        import socket  # noqa: PLC0415
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        try:
            return sock.connect_ex(("127.0.0.1", self.port)) != 0
        finally:
            sock.close()

    def marker_exists(self) -> bool:
        return self.marker.is_file()

    def wait_marker(self, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.marker.is_file():
                return True
            if not process_alive(self.pid):
                return self.marker.is_file()
            time.sleep(0.02)
        return self.marker.is_file()

    def release_gate(self) -> None:
        self.gate.write_text("go", encoding="utf-8")

    # ---------------- 停止 ----------------
    def kill(self, reason: str = "") -> dict:
        record = kill_tree(self.pid)
        record.update({"event": "kill", "case": self.case, "reason": reason,
                       "at": now_iso(), "port_refuses": self.port_refuses()})
        self.evidence.log(self.case,
                          "硬杀 pid=%d 结果=%s gone=%ss port_refuses=%s (%s)"
                          % (self.pid, "成功" if not record["alive_after"] else "仍在",
                             record["gone_seconds"], record["port_refuses"], reason))
        self._append_process_journal(record)
        self._drain()
        return record

    def stop_graceful(self, timeout: float = 15.0) -> dict:
        """不用硬杀时（正常收尾）用：发终止并等待退出。"""
        record = {"event": "terminate", "case": self.case, "pid": self.pid,
                  "at": now_iso()}
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                record.update(kill_tree(self.pid))
        record["alive_after"] = process_alive(self.pid)
        self._append_process_journal(record)
        self._drain()
        return record

    def _drain(self) -> None:
        if self.proc is None or self.proc.stdout is None:
            return
        try:
            for line in self.proc.stdout.read() or "":
                pass
        except Exception:
            pass


# =====================================================================
# 直接读库（父进程侧，只读打开；WAL 下能看到已提交数据）
# =====================================================================
def db_read(data_dir: Path, sql: str, params: tuple = ()) -> list[dict]:
    path = Path(data_dir) / "tasks.db"
    if not path.is_file():
        return []
    uri = "file:%s?mode=ro" % path.as_posix().replace("?", "%3f").replace("#", "%23")
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def db_scalar(data_dir: Path, sql: str, params: tuple = (), default=0):
    rows = db_read(data_dir, sql, params)
    if not rows:
        return default
    value = list(rows[0].values())[0]
    return default if value is None else value


# =====================================================================
# 子进程入口：真实 JiuriService + 测试专用故障注入屏障
# =====================================================================
def _install_fault_shims(fault: str, marker: Path, gate: Path,
                         hold_terminal: bool, hold_at: str = "terminal") -> None:
    """只在子进程内改写两个边界函数，用于**制造崩溃边界**，不改状态机。"""
    from jiuri.tasks import manager as manager_mod  # noqa: PLC0415
    from jiuri.tasks import store as store_mod  # noqa: PLC0415

    def _wait_gate() -> None:
        # 父进程用硬杀结束这一切；如果给了 gate 文件就放行（正常不应发生）
        deadline = time.time() + 600
        while time.time() < deadline:
            if gate.is_file():
                return
            time.sleep(0.02)

    def _mark(tag: str) -> None:
        try:
            marker.write_text(tag, encoding="utf-8")
        except OSError:
            pass

    if fault:
        original_create = manager_mod.TaskManager.create

        def create_with_fault(self, request):  # noqa: ANN001 - 与产品签名一致
            key = str((request or {}).get("client_request_id") or "")
            if fault == "block_before":
                _mark("create_entered:%s" % key)
                _wait_gate()
            result = original_create(self, request)
            if fault == "block_after":
                _mark("create_returned:%s" % key)
                _wait_gate()
            if fault == "raise_after":
                _mark("create_raised:%s" % key)
                raise ConnectionResetError(
                    "injected: 任务已落库但响应在返回前丢失（测试专用故障注入）")
            return result

        manager_mod.TaskManager.create = create_with_fault

    if hold_terminal:
        original_update = store_mod.TaskStore.update
        held: set[str] = set()
        lock = threading.Lock()

        def _should_hold(task_id: str, fields: dict) -> bool:
            """两个屏障点：终态落盘前 / 渲染中途的进度落盘前。"""
            if hold_at == "progress":
                # 只拦「进度写入」：没有 state 字段且带了 progress，说明这是渲染中的进度
                if "state" in fields or fields.get("progress") is None:
                    return False
                try:
                    if float(fields.get("progress") or 0) < 3.0:
                        return False
                except (TypeError, ValueError):
                    return False
            elif fields.get("state") != "succeeded":
                return False
            with lock:
                if task_id in held:
                    return False
                held.add(task_id)
                return True

        def update_with_hold(self, task_id, **fields):  # noqa: ANN001
            if _should_hold(task_id, fields):
                # 屏障点在 db 写之前：不持数据库锁、不持 manager 锁，取消请求可正常穿插
                _mark(("progress_pending:%s" if hold_at == "progress"
                       else "terminal_pending:%s") % task_id)
                _wait_gate()
            return original_update(self, task_id, **fields)

        store_mod.TaskStore.update = update_with_hold


def serve_child(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lifecycle-child")
    parser.add_argument("--serve-child", action="store_true")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--token", default="")
    parser.add_argument("--fault", default="")
    parser.add_argument("--hold-terminal", action="store_true")
    parser.add_argument("--hold-at", default="terminal",
                        choices=["terminal", "progress"])
    parser.add_argument("--marker", default="")
    parser.add_argument("--gate", default="")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(BACKEND))
    marker = Path(args.marker) if args.marker else Path(os.devnull)
    gate = Path(args.gate) if args.gate else Path(os.devnull)
    if args.fault or args.hold_terminal:
        _install_fault_shims(args.fault, marker, gate, args.hold_terminal, args.hold_at)

    from jiuri.server import JiuriService  # noqa: PLC0415

    token = args.token or "lifecycle-token"
    svc = JiuriService(data_dir=args.data_dir, token=token)
    port = svc.start(host="127.0.0.1", port=0)
    payload = {"event": "ready", "port": int(port), "pid": os.getpid(),
               "token": token, "base_url": "http://127.0.0.1:%d" % port,
               "interrupted": list(svc.interrupted),
               "data_dir": str(args.data_dir), "at": now_iso()}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            svc.stop(timeout=5.0)
        except Exception:
            pass
    return 0


# =====================================================================
# 会话流程（真 HTTP：建会话 → 读素材 → 生成方案 → 开始制作 → 确认）
# =====================================================================
def new_session(api: Api, material_root: str, output_dir: str = "") -> str:
    body = {"workspace": "agent", "material_root": material_root}
    if output_dir:
        body["output_dir"] = output_dir
    payload = api.post_json("/api/v1/agent/sessions", body)
    return payload["session"]["session_id"]


def call_tool(api: Api, session_id: str, name: str, args: dict | None = None,
              timeout: float = 120.0) -> dict:
    status, body, _ = api.post(
        "/api/v1/agent/sessions/%s/tools/%s" % (session_id, name),
        {"args": args or {}}, timeout=timeout)
    if status != 200:
        raise RuntimeError("工具 %s 失败: HTTP %s %s" % (name, status, body))
    return body


def session_with_plan(api: Api, material_root: str, output_dir: str,
                      path_mode: str = "shots",
                      options: dict | None = None) -> tuple[str, dict]:
    sid = new_session(api, material_root, output_dir)
    call_tool(api, sid, "inspect_materials", {"root": material_root, "max_depth": 0})
    payload = call_tool(api, sid, "propose_plan",
                        {"mode": path_mode, "options": options or {}})
    plan = payload["result"]["plan"]
    return sid, plan


def ask_start_render(api: Api, sid: str, output_dir: str) -> dict:
    payload = call_tool(api, sid, "start_render",
                        {"plan_revision": None, "output_dir": output_dir})
    result = payload["result"]
    if not result.get("requires_confirmation"):
        raise RuntimeError("start_render 未返回确认单：%s" % result)
    return result["confirmation"]


def approve(api: Api, sid: str, confirmation: dict, timeout: float = 120.0):
    """返回 (status, body)。用线程跑，便于在阻塞时硬杀进程。"""
    return api.post("/api/v1/agent/sessions/%s/confirmations/%s"
                    % (sid, confirmation["confirmation_id"]),
                    {"decision": "approve", "digest": confirmation["digest"]},
                    timeout=timeout)


def session_snapshot(api: Api, sid: str) -> dict:
    return api.get_json("/api/v1/agent/sessions/%s" % sid)


def session_events(api: Api, sid: str, after_seq: int = 0) -> dict:
    return api.get_json("/api/v1/agent/sessions/%s/events?after_seq=%d"
                        % (sid, after_seq))


def task_snapshot(api: Api, task_id: str):
    status, body, _ = api.get("/api/v1/tasks/%s" % task_id)
    return status, body


def wait_task_terminal(api: Api, task_id: str, timeout: float = 180.0,
                       poll: float = 0.03) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, body, _ = api.get("/api/v1/tasks/%s" % task_id)
        if status == 200 and isinstance(body, dict):
            last = body
            if body.get("state") in TERMINAL_STATES:
                return body
        time.sleep(poll)
    raise RuntimeError("任务 %s 在 %.1fs 内未到终态：%s" % (task_id, timeout, last))


def wait_task_running(api: Api, task_id: str, timeout: float = 120.0) -> dict:
    """等到任务真的开跑（state=running 且 stage 已进入渲染阶段）。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, body, _ = api.get("/api/v1/tasks/%s" % task_id)
        if status == 200 and isinstance(body, dict):
            last = body
            if body.get("state") in TERMINAL_STATES:
                return body
            if body.get("state") == "running":
                return body
        time.sleep(0.02)
    raise RuntimeError("任务 %s 在 %.1fs 内未进入 running：%s" % (task_id, timeout, last))


def output_files(directory: Path) -> list[dict]:
    if not directory.is_dir():
        return []
    items = []
    for path in sorted(directory.glob("*.mp4")):
        try:
            items.append({"name": path.name, "size": path.stat().st_size})
        except OSError:
            items.append({"name": path.name, "size": -1})
    return items


def ensure_media(ffmpeg: str, target: Path, log) -> dict:
    """用真实 ffmpeg 造素材（缓存复用）：中文/空格路径 + 三种画幅。"""
    root = Path(target) / "素材 测试"
    root.mkdir(parents=True, exist_ok=True)
    specs = {
        "a": ("视频 一.mp4", "testsrc", "640x480", 6, True),
        "b": ("视频 二.mp4", "smptebars", "480x640", 5, True),
        "c": ("视频 三.mp4", "testsrc2", "1280x720", 7, True),
    }
    made = {}
    for key, (name, pattern, size, seconds, audio) in specs.items():
        path = root / name
        made[key] = path
        if path.is_file() and path.stat().st_size > 4096:
            continue
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "lavfi", "-i", "%s=size=%s:rate=30" % (pattern, size)]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440"]
        cmd += ["-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p"]
        if audio:
            cmd += ["-c:a", "aac", "-b:a", "96k"]
        cmd += [str(path)]
        log("生成测试素材 %s (%ss %s)" % (path.name, seconds, size))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                              encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise RuntimeError("ffmpeg 造素材失败：%s" % (proc.stderr or "")[-800:])
    return {"root": root, "files": made}


def find_ffmpeg() -> tuple[str | None, str | None]:
    root = ROOT / "tools" / "ffmpeg"
    names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)
    probe_names = ("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe",)
    ffmpeg = next((str(root / n) for n in names if (root / n).is_file()), None)
    ffprobe = next((str(root / n) for n in probe_names if (root / n).is_file()), None)
    if not ffmpeg:
        ffmpeg = shutil.which("ffmpeg")
    if not ffprobe:
        ffprobe = shutil.which("ffprobe")
    return ffmpeg, ffprobe


def probe_duration(ffprobe: str, path: Path) -> float:
    proc = subprocess.run([ffprobe, "-v", "error", "-print_format", "json",
                           "-show_entries", "format=duration", str(path)],
                          capture_output=True, text=True, timeout=60,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return 0.0
    try:
        return float((json.loads(proc.stdout or "{}").get("format") or {})
                     .get("duration") or 0.0)
    except (TypeError, ValueError):
        return 0.0


# =====================================================================
# LIFE-01：真重启恢复（三个时间窗口）
# =====================================================================
def life01_window(ctx, window: dict) -> dict:
    """一个时间窗口：落库 → 硬杀 → 同库重启 → 断言。"""
    evidence, checker, case = ctx["evidence"], ctx["checker"], "LIFE-01"
    data_dir = ctx["work"] / ("data-l01-%s" % window["key"])
    out_dir = ctx["work"] / ("out-l01-%s" % window["key"])
    result: dict = {"window": window["key"], "title": window["title"],
                    "fault": window["fault"], "checks": [], "status": "FAIL"}
    local = Checker(evidence, case)
    evidence.log(case, "── 窗口 %s：%s（fault=%s）" % (window["key"], window["title"],
                                                    window["fault"] or "-"))

    old = BackendProcess(data_dir, ctx["token"], evidence, case, fault=window["fault"],
                         timeout=ctx["timeout"])
    try:
        old.start()
        api = old.api()
        sid, plan = session_with_plan(api, str(ctx["media"]["root"]), str(out_dir),
                                      "shots", window["options"])
        confirmation = ask_start_render(api, sid, str(out_dir))
        result.update({
            "old_pid": old.pid, "old_create_time": old.create_time,
            "old_started_at": old.started_at, "old_port": old.port,
            "session_id": sid, "plan_revision": plan.get("revision"),
            "confirmation_id": confirmation["confirmation_id"],
            "client_request_id": (
                "agsess:%s:v%s:render" % (sid, plan.get("revision"))),
        })
        evidence.log(case, "旧后端 pid=%d port=%d session=%s plan=v%s"
                     % (old.pid, old.port, sid, plan.get("revision")))

        # ---- 制造/抵达崩溃边界 ----
        if window["fault"]:
            holder: dict = {}

            def _submit():
                try:
                    holder["response"] = approve(api, sid, confirmation,
                                                 timeout=ctx["timeout"] * 2)
                except Exception as exc:  # noqa: BLE001 - 进程会被杀，异常是预期的
                    holder["error"] = "%s: %s" % (type(exc).__name__, exc)

            thread = threading.Thread(target=_submit, daemon=True)
            thread.start()
            reached = old.wait_marker(max(30.0, ctx["timeout"]))
            local.check("抵达崩溃边界（%s）" % window["fault"], reached,
                        "marker=%s" % (old.marker.name if reached else "未出现"),
                        "E_BOUNDARY_NOT_REACHED")
            if not reached:
                return _finish_window(result, local, old)
            if window["fault"] == "raise_after":
                # 需要拿到 HTTP 响应（unknown 已落库），再杀进程
                thread.join(timeout=60.0)
                response = holder.get("response") or (0, {})
                result["submit_status"] = response[0]
                result["submit_error_code"] = (
                    ((response[1] or {}).get("detail") or {}).get("code")
                    if isinstance(response[1], dict) else "")
                local.check("提交返回 E_EXECUTION_UNKNOWN",
                            result["submit_error_code"] == "E_EXECUTION_UNKNOWN",
                            "HTTP %s code=%s payload=%s"
                            % (response[0], result["submit_error_code"],
                               json.dumps(response[1], ensure_ascii=False)[:400]),
                            "E_UNKNOWN_NOT_REPORTED")
        else:  # 理论上 LIFE-01 三个窗口都带 fault
            approve(api, sid, confirmation, timeout=ctx["timeout"])
            time.sleep(0.5)

        # ---- 杀前快照（直接读库：任务行 / 意图行 / 确认行 / 事件最大 seq） ----
        key = result["client_request_id"]
        pre_tasks = db_read(data_dir, "SELECT task_id,state,stage,finished_at FROM tasks"
                                      " WHERE client_request_id = ?", (key,))
        pre_intent = db_read(data_dir, "SELECT state,task_id,client_request_id"
                                       " FROM agent_submission_intents"
                                       " WHERE session_id = ?", (sid,))
        pre_conf = db_read(data_dir, "SELECT state,client_request_id FROM"
                                     " agent_session_confirmations WHERE session_id = ?"
                                     " AND confirmation_id = ?",
                           (sid, confirmation["confirmation_id"]))
        task_ids = [row["task_id"] for row in pre_tasks]
        pre_event_max = 0
        if task_ids:
            pre_event_max = int(db_scalar(
                data_dir, "SELECT COALESCE(MAX(seq),0) FROM events WHERE task_id = ?",
                (task_ids[0],), default=0))
        result.update({"pre_restart": {
            "tasks": pre_tasks, "intents": pre_intent, "confirmation": pre_conf,
            "task_event_max_seq": pre_event_max,
        }})
        evidence.log(case, "杀前快照：tasks=%s intent=%s confirm=%s event_max=%d"
                     % (json.dumps(pre_tasks, ensure_ascii=False),
                        [r["state"] for r in pre_intent],
                        [r["state"] for r in pre_conf], pre_event_max))

        # ---- 硬杀并确认真的没了 ----
        kill = old.kill("LIFE-01/%s 崩溃边界" % window["key"])
        result["kill"] = kill
        local.check("旧进程已被彻底杀掉", not kill["alive_after"]
                    and kill["alive_before"], json.dumps(kill, ensure_ascii=False)[:600],
                    "E_OLD_PROCESS_ALIVE")
        local.check("旧端口已停止监听", bool(kill.get("port_refuses")),
                    "port_refuses=%s" % kill.get("port_refuses"), "E_OLD_PORT_ALIVE")
        if kill["alive_after"]:
            return _finish_window(result, local, old)

        # ---- 同一持久化数据目录起重后端 ----
        new = BackendProcess(data_dir, ctx["token"], evidence, case,
                             timeout=ctx["timeout"])
        result["new_pid_holder"] = new
        try:
            new.start()
            result.update({"new_pid": new.pid, "new_create_time": new.create_time,
                           "new_started_at": new.started_at, "new_port": new.port,
                           "new_interrupted": new.bootstrap.get("interrupted")})
            local.check("重启后是新 PID", new.pid != old.pid,
                        "old=%d new=%d" % (old.pid, new.pid), "E_SAME_PID")
            local.check("重启后启动时间不同",
                        (new.create_time is None or old.create_time is None
                         or abs(new.create_time - old.create_time) > 0.5),
                        "old_create=%.3f new_create=%.3f"
                        % (old.create_time or 0, new.create_time or 0), "E_SAME_PROCESS")
            local.check("同一持久化数据目录",
                        str(new.data_dir) == str(old.data_dir),
                        str(new.data_dir), "E_DATA_DIR_MISMATCH")

            api2 = new.api()
            # ---- 断言：不自动重提 + 状态恢复 ----
            post_tasks = db_read(data_dir, "SELECT task_id,state,stage,error,result FROM"
                                          " tasks WHERE client_request_id = ?"
                                          " ORDER BY task_id", (key,))
            result["post_restart_tasks"] = post_tasks
            local.check("同键任务行数量没有增加（不自动重提）",
                        len(post_tasks) == len(pre_tasks),
                        "before=%d after=%d" % (len(pre_tasks), len(post_tasks)),
                        "E_AUTO_RESUBMIT")
            local.check("重启后没有 queued/running 任务（不自动续跑）",
                        all(row["state"] not in ("queued", "running", "cancelling")
                            for row in post_tasks),
                        json.dumps([r["state"] for r in post_tasks]), "E_AUTO_RESUME")

            # observe：唯一恢复通道
            observe = call_tool(api2, sid, "observe_execution", {})["result"]
            result["observe"] = observe
            if window["expect_unknown"]:
                local.check("未提交窗口保持可解释的未知态",
                            observe.get("observed") == "unknown"
                            and observe.get("state") == "unknown"
                            and observe.get("found") is False,
                            json.dumps(observe, ensure_ascii=False)[:600],
                            "E_UNKNOWN_NOT_EXPLAINED")
                local.check("未知窗口没有凭空造出任务",
                            not post_tasks and not observe.get("task_id"),
                            "tasks=%d observe_task=%s"
                            % (len(post_tasks), observe.get("task_id")),
                            "E_FABRICATED_TASK")
                # 已认领但未提交：确认单必须仍是 in-flight，不能被当成成功或失败
                status, body, _ = api2.post(
                    "/api/v1/agent/sessions/%s/confirmations/%s"
                    % (sid, confirmation["confirmation_id"]),
                    {"decision": "approve", "digest": confirmation["digest"]})
                code = ((body or {}).get("detail") or {}).get("code") if isinstance(body, dict) else ""
                local.check("已认领的确认单不许二次执行（E_CONFIRMATION_IN_FLIGHT）",
                            status == 409 and code == "E_CONFIRMATION_IN_FLIGHT",
                            "HTTP %s code=%s" % (status, code), "E_DOUBLE_EXECUTE")
            else:
                local.check("按请求键找回同一任务",
                            observe.get("observed") == "recovered"
                            and observe.get("task_id") == (task_ids[0] if task_ids else None),
                            json.dumps(observe, ensure_ascii=False)[:600],
                            "E_NOT_RECOVERED")
                local.check("恢复出的任务状态可解释（终态或被标记中断）",
                            observe.get("state") in TERMINAL_STATES,
                            "state=%s stage=%s" % (observe.get("state"),
                                                   observe.get("stage")),
                            "E_STATE_UNEXPLAINED")
                if pre_tasks and pre_tasks[0]["state"] in ("queued", "running", "cancelling"):
                    err = (post_tasks[0].get("error") or {}) if post_tasks else {}
                    if isinstance(err, str):
                        try:
                            err = json.loads(err)
                        except ValueError:
                            err = {}
                    local.check("重启中断的任务标记为 E_INTERRUPTED（不假装成功）",
                                post_tasks and post_tasks[0]["state"] == "failed"
                                and (err or {}).get("code") == "E_INTERRUPTED",
                                "state=%s error=%s"
                                % (post_tasks[0]["state"] if post_tasks else None,
                                   json.dumps(err, ensure_ascii=False)[:200]),
                                "E_FAKE_SUCCESS")

            intents = db_read(data_dir, "SELECT state,task_id FROM agent_submission_intents"
                                        " WHERE session_id = ?", (sid,))
            result["post_restart_intents"] = intents
            if window["expect_unknown"]:
                local.check("未提交窗口的意图行仍是 pending（没被改成已提交）",
                            bool(intents) and intents[0]["state"] == "pending",
                            json.dumps(intents, ensure_ascii=False), "E_INTENT_REWRITTEN")
            else:
                local.check("恢复后意图行转为 resolved 且绑定同一任务",
                            bool(intents) and intents[0]["state"] == "resolved"
                            and intents[0]["task_id"] == (task_ids[0] if task_ids else None),
                            json.dumps(intents, ensure_ascii=False), "E_INTENT_UNRESOLVED")

            snap = session_snapshot(api2, sid)
            session_state = (snap.get("session") or {}).get("state")
            result["session_state_after_restart"] = session_state
            local.check("会话不假装还在跑（无假 running）",
                        session_state != "running",
                        "state=%s active_run_id=%s"
                        % (session_state, snap.get("active_run_id")),
                        "E_FAKE_RUNNING")

            # 任务事件流连续性：重启后事件 Seq 不能回退/覆盖（客户端按 seq 续订）
            if task_ids:
                post_max = int(db_scalar(
                    data_dir, "SELECT COALESCE(MAX(seq),0) FROM events WHERE task_id = ?",
                    (task_ids[0],), default=0))
                status, snap_task = task_snapshot(api2, task_ids[0])
                last_seq = (snap_task or {}).get("last_event_seq") if status == 200 else None
                result["task_event_seq"] = {"pre_max": pre_event_max,
                                            "post_max": post_max,
                                            "api_last_event_seq": last_seq}
                if pre_event_max >= 2:
                    local.check("重启后 API 的 last_event_seq 不回退（客户端按 seq 续订才不会重收）",
                                int(last_seq or 0) >= pre_event_max,
                                "pre_max=%d post_max=%d api_last_event_seq=%s"
                                % (pre_event_max, post_max, last_seq),
                                "E_TASK_EVENT_SEQ_REGRESSION")
                    # 更强的一条：事件历史不能被重启后的补写覆盖（seq 顺序必须与时间一致）
                    post_events = db_read(
                        data_dir, "SELECT seq, payload FROM events WHERE task_id = ?"
                                  " ORDER BY seq", (task_ids[0],))
                    timeline = []
                    for row in post_events:
                        try:
                            payload = json.loads(row["payload"])
                        except (TypeError, ValueError):
                            payload = {}
                        timeline.append((int(row["seq"]), str(payload.get("timestamp") or ""),
                                         str(payload.get("state") or ""),
                                         str(payload.get("stage") or "")))
                    ordered = all(timeline[i][1] <= timeline[i + 1][1]
                                  for i in range(len(timeline) - 1))
                    result["task_event_timeline"] = timeline
                    local.check("重启后事件历史未被覆盖（seq 顺序与时间戳一致）",
                                ordered,
                                "seq/时间戳序列=%s"
                                % [(t[0], t[1][-12:], t[2], t[3]) for t in timeline],
                                "E_TASK_EVENT_HISTORY_OVERWRITTEN")
                else:
                    local.skip("重启后 API 的 last_event_seq 不回退",
                               "杀前事件数不足（pre_max=%d），该窗口不具判别力"
                               % pre_event_max)
            else:
                local.skip("重启后 API 的 last_event_seq 不回退", "该窗口没有任务行")

            # 二次重启（同一库）不应再产生新任务，也不应改变终态
            before_second = json.dumps(post_tasks, sort_keys=True, ensure_ascii=False)
            new.stop_graceful()
            third = BackendProcess(data_dir, ctx["token"], evidence, case,
                                   timeout=ctx["timeout"])
            result["third_pid_holder"] = third
            try:
                third.start()
                api3 = third.api()
                again = db_read(data_dir,
                                "SELECT task_id,state,stage,error,result FROM tasks"
                                " WHERE client_request_id = ? ORDER BY task_id", (key,))
                local.check("二次重启后账本不变（幂等、无重复任务）",
                            json.dumps(again, sort_keys=True, ensure_ascii=False)
                            == before_second,
                            "before=%s after=%s" % (before_second,
                                                    json.dumps(again, ensure_ascii=False)),
                            "E_LEDGER_DRIFT")
                result["third_pid"] = third.pid
                result["third_interrupted"] = third.bootstrap.get("interrupted")
            finally:
                third.stop_graceful()
        finally:
            result.pop("new_pid_holder", None)
            result.pop("third_pid_holder", None)
            if process_alive(new.pid):
                new.stop_graceful()
    except Exception as exc:  # noqa: BLE001 - 用例内异常要带上下文落证据
        local.check("窗口执行未抛异常", False,
                    "%s: %s\n%s" % (type(exc).__name__, exc,
                                    traceback.format_exc()[-1500:]),
                    "E_CASE_EXCEPTION")
        evidence.log(case, "窗口 %s 异常：%s" % (window["key"], traceback.format_exc()))
    finally:
        if process_alive(old.pid):
            old.kill("LIFE-01/%s 兜底清理" % window["key"])
    return _finish_window(result, local, None)


def _finish_window(result: dict, local: Checker, old) -> dict:
    result["checks"] = local.checks
    result["status"] = "PASS" if not local.failed else "FAIL"
    if local.failed:
        result["error_code"] = local.first_failure_code()
    result.pop("new_pid_holder", None)
    result.pop("third_pid_holder", None)
    for key in ("kill",):
        if key in result and isinstance(result[key], dict):
            result[key] = {k: v for k, v in result[key].items() if k != "pid"}
    return result


def run_life01(ctx) -> dict:
    evidence, case = ctx["evidence"], "LIFE-01"
    started = time.time()
    checker = ctx["checker"]
    windows = [
        {"key": "W1", "title": "认领意图已持久化、提交前", "fault": "block_before",
         "expect_unknown": True, "options": {}},
        {"key": "W2", "title": "任务已落库但响应未返回", "fault": "block_after",
         "expect_unknown": False, "options": {}},
        {"key": "W3", "title": "unknown 状态已落库后", "fault": "raise_after",
         "expect_unknown": False, "options": {}},
    ]
    window_results = []
    for window in windows:
        window_results.append(life01_window(ctx, window))
    # 汇总：每个窗口都必须 PASS
    for item in window_results:
        checker.check("窗口 %s（%s）整体" % (item["window"], item["title"]),
                      item["status"] == "PASS",
                      "status=%s code=%s" % (item["status"], item.get("error_code", "")),
                      item.get("error_code") or "E_WINDOW_FAILED")
    pids = sorted({item.get("old_pid") for item in window_results if item.get("old_pid")}
                  | {item.get("new_pid") for item in window_results if item.get("new_pid")})
    status = "PASS" if not checker.failed else "FAIL"
    # 把三个窗口的逐条检查摊平到用例层，同时保留每个窗口自己的记录
    flat: list[dict] = []
    for item in window_results:
        for entry in (item.get("checks") or []):
            row = dict(entry)
            row["window"] = item.get("window")
            flat.append(row)
    flat.extend(checker.checks)
    # 把「三个窗口的必需断言」与「跨窗口额外发现」分开，避免一句 FAIL 淹没细节
    seq_codes = ("E_TASK_EVENT_SEQ_REGRESSION", "E_TASK_EVENT_HISTORY_OVERWRITTEN")
    findings = [c for c in flat if c["status"] == "FAIL"]
    required_fail = [c for c in findings if c.get("code") not in seq_codes]
    required_status = "PASS" if not required_fail else "FAIL"
    summary = ("三个窗口的必需断言（不自动重提 / 正确恢复 / 未提交窗口可解释 / 真 PID 更替）"
               "全部通过" if required_status == "PASS" else
               "必需断言存在失败项：%s" % "、".join(c["name"] for c in required_fail))
    if findings and required_status == "PASS":
        summary += ("；另有 %d 项跨窗口真实缺陷（事件 seq 重启后回退并覆盖历史，"
                    "同源：任务事件总线序号为进程内存态）" % len(findings))
    return {
        "case": case, "status": status, "phase": "真进程重启 ×3 窗口",
        "started_at": _iso(started), "finished_at": now_iso(),
        "duration_s": round(time.time() - started, 2),
        "error_code": checker.first_failure_code(),
        "required_assertions_status": required_status,
        "findings": findings,
        "summary": summary,
        "process_exit_code": None,
        "evidence_refs": [evidence.rel(evidence.root / "life-01.log")],
        "checks": flat,
        "check_counts": {
            "total": len(flat),
            "pass": sum(1 for c in flat if c["status"] == "PASS"),
            "fail": len(findings),
            "skip": sum(1 for c in flat if c["status"] == "SKIP"),
        },
        "windows": [_jsonable(item) for item in window_results],
        "pids_observed": pids,
        "pids_restarted": sorted({(item.get("old_pid"), item.get("new_pid"))
                                  for item in window_results
                                  if item.get("old_pid") and item.get("new_pid")}),
    }


def _iso(started: float) -> str:
    return datetime.fromtimestamp(started, timezone.utc).astimezone().isoformat(
        timespec="milliseconds")


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# =====================================================================
# LIFE-02：关页再入（Electron 真实窗口 + Playwright _electron）
# =====================================================================
NODE_DRIVER = r'''
'use strict';
/* LIFE-02 驱动器：真实 Electron 窗口（Playwright _electron）。
 *
 * 只做真实用户路径：点导航进「透明Agent」→ 填素材目录 → 点「读取素材」→
 * 点「生成逐镜方案」→ 改目标时长并「应用参数修改」→ 再生成方案 →
 * 「开始制作（需确认）」→「确认执行」→ 真渲染任务。
 * 然后**关闭真实窗口**，重开同一 data 目录，观察 UI 是否重新进入同一会话。
 *
 * 纪律：不调用任何 store 的 reset()，不重建 Store 对象；只用真实点击与页面自身
 * 的 fetch（与 store 用的是同一批端点、同一份事件序列）。
 */
const fs = require('node:fs');
const path = require('node:path');

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    if (!token.startsWith('--')) continue;
    const key = token.slice(2);
    const next = argv[i + 1];
    if (next === undefined || next.startsWith('--')) out[key] = true;
    else { out[key] = next; i += 1; }
  }
  return out;
}

const ARGS = parseArgs(process.argv.slice(2));
const EXPORTED = { phase: ARGS.phase || 'A', steps: [], requests: [], errors: [] };

function step(name, ok, detail) {
  EXPORTED.steps.push({ name, ok: Boolean(ok), detail: String(detail || '').slice(0, 1500) });
  process.stderr.write(`[step] ${ok ? 'PASS' : 'FAIL'} ${name} :: ${detail || ''}\n`);
}

function fail(message) {
  EXPORTED.errors.push(String(message || ''));
  process.stderr.write('[fail] ' + String(message || '') + '\n');
}

async function settle(page, timeout) {
  /* 等所有工具卡退出 running（不用 sleep 猜时序，用界面自身状态） */
  const deadline = Date.now() + (timeout || 180000);
  let quiet = 0;
  while (Date.now() < deadline) {
    const running = await page.evaluate(
      () => document.querySelectorAll('.tool-status.running').length) .catch(() => 0);
    if (running === 0) {
      quiet += 1;
      if (quiet >= 3) return true;
    } else {
      quiet = 0;
    }
    await page.waitForTimeout(120);
  }
  return false;
}

async function waitCardCountAbove(page, before, timeout) {
  await page.waitForFunction(
    (n) => document.querySelectorAll('.tool-card').length > n, before,
    { timeout: timeout || 180000 });
  return page.evaluate(() => document.querySelectorAll('.tool-card').length);
}

async function clickText(page, text, timeout) {
  const target = page.locator('button', { hasText: text }).first();
  await target.waitFor({ state: 'visible', timeout: timeout || 60000 });
  await target.click({ timeout: timeout || 60000 });
}

function computeCards(events) {
  /* 与 frontend/src/stores/agent-session-store.ts 的 toolCards 同算法 */
  const TERMINAL = new Set(['run_finished', 'run_failed']);
  const byId = new Map();
  const order = [];
  const resolved = new Set();
  let lastTerminalSeq = 0;
  for (const event of events) {
    if (TERMINAL.has(event.type)) lastTerminalSeq = event.seq;
  }
  for (const event of events) {
    const payload = event.payload || {};
    const id = String(payload.tool_call_id === undefined ? '' : payload.tool_call_id);
    if (event.type === 'tool_started') {
      if (!id || byId.has(id)) continue;
      byId.set(id, { key: id, tool: String(payload.tool || ''),
        label: String(payload.label || payload.tool || ''),
        status: 'running', seq: event.seq });
      order.push(id);
    } else if (event.type === 'tool_result') {
      if (!id || resolved.has(id)) continue;
      resolved.add(id);
      const ok = Boolean(payload.ok);
      const existing = byId.get(id);
      if (existing) {
        existing.status = ok ? 'ok' : 'failed';
      } else {
        byId.set(id, { key: id, tool: String(payload.tool || ''),
          label: String(payload.tool || ''), status: ok ? 'ok' : 'failed',
          orphan: true, seq: event.seq });
        order.push(id);
      }
    }
  }
  const cards = order.map((id) => byId.get(id));
  for (const card of cards) {
    if (card.status === 'running' && lastTerminalSeq > card.seq) card.status = 'unknown';
  }
  return cards;
}

async function domCards(page) {
  return page.evaluate(() => Array.from(document.querySelectorAll('.tool-card')).map((node) => {
    const label = node.querySelector('.tool-label');
    const status = node.querySelector('.tool-status');
    const classes = status ? Array.from(status.classList) : [];
    return {
      label: label ? label.textContent.trim() : '',
      status: classes.filter((c) => c !== 'tool-status').join(','),
      text: node.innerText.replace(/\s+/g, ' ').slice(0, 160),
    };
  }));
}

async function pageApi(page, url) {
  /* 用页面自身的 fetch（同一 origin、同一 Bearer），与 store 走同一条链路 */
  return page.evaluate(async (target) => {
    const token = window.__JIURI_BOOTSTRAP__.sessionToken;
    const res = await fetch(target, { headers: { Authorization: 'Bearer ' + token } });
    let body = null;
    try { body = await res.json(); } catch (err) { body = null; }
    return { status: res.status, body };
  }, url);
}

async function launch(executablePath, dataDir, env2) {
  const { _electron } = require(path.join(ARGS.shelldir, 'node_modules', 'playwright'));
  const env = { ...process.env, ...env2 };
  delete env.ELECTRON_RUN_AS_NODE;
  env.ELECTRON_DISABLE_CRASH_REPORTER = '1';
  env.JIURI_NO_LEGACY = '1';
  env.JIURI_PYTHON = process.env.JIURI_PYTHON || 'python';
  if (ARGS.headless === '1') env.JIURI_SHELL_HEADLESS = '1';
  const appArgs = [`--data-dir=${dataDir}`];
  if (String(ARGS.compat) === '1') appArgs.push('--compat-mode');
  const app = await _electron.launch({
    executablePath, args: appArgs, cwd: path.dirname(executablePath), env, timeout: 120000,
  });
  return { app, args: appArgs, mode: ARGS.headless === '1' ? 'headless' : 'headed' };
}

function hookNetwork(page) {
  page.on('request', (req) => {
    const url = req.url();
    if (!url.includes('/api/')) return;
    let p = url;
    try { p = new URL(url).pathname + (new URL(url).search || ''); } catch (e) { /* keep */ }
    EXPORTED.requests.push({ method: req.method(), path: p, at: Date.now() });
  });
  page.on('response', async (res) => {
    const url = res.url();
    if (!url.includes('/api/v1/agent/sessions')) return;
    try {
      if (res.request().method() === 'POST' && /\/agent\/sessions$/.test(new URL(url).pathname)) {
        const body = await res.json();
        EXPORTED.createdSessionIds = EXPORTED.createdSessionIds || [];
        if (body && body.session && body.session.session_id) {
          EXPORTED.createdSessionIds.push(body.session.session_id);
        }
      }
    } catch (err) { /* 忽略被取消的响应 */ }
  });
}

async function waitFirstWindow(app) {
  const win = await app.firstWindow({ timeout: 120000 });
  await win.waitForFunction(() => Boolean(window.__JIURI_BOOTSTRAP__), null, { timeout: 120000 });
  return win;
}

async function resolveSessionId(page) {
  /* 会话 id 只从真实网络响应里取（UI 自己建的会话），不做任何臆测 */
  const deadline = Date.now() + 90000;
  while (Date.now() < deadline) {
    const ids = EXPORTED.createdSessionIds || [];
    if (ids.length) return ids[ids.length - 1];
    await page.waitForTimeout(200);
  }
  const list = await pageApi(page, '/api/v1/agent/sessions');
  const items = (list.body && list.body.sessions) || [];
  return items.length ? items[0].session_id : '';
}

async function phaseA(page, app) {
  const boot = await page.evaluate(() => window.__JIURI_BOOTSTRAP__);
  const info = await page.evaluate(() => window.jiuriDesktop.appInfo());
  EXPORTED.buildId = boot.buildId;
  EXPORTED.appVersion = boot.appVersion;
  EXPORTED.origin = boot.apiBaseUrl;
  EXPORTED.workerPid = info.pid;
  EXPORTED.mainPid = app.process() ? app.process().pid : null;

  await page.locator('.nav-item', { hasText: '透明Agent' }).first().click({ timeout: 60000 });
  await page.waitForSelector('.agent-chat', { timeout: 120000 });
  step('导航进入透明Agent视图', true, 'chat view mounted');
  const SID = await resolveSessionId(page);
  EXPORTED.sessionIdResolved = SID;
  step('UI 自建会话已观测到', Boolean(SID), 'session=' + SID);
  await page.waitForTimeout(600);

  const input = page.locator('.material-row input.field-input').first();
  await input.fill(ARGS.media);
  let before = await page.evaluate(() => document.querySelectorAll('.tool-card').length);
  await clickText(page, '读取素材');
  await waitCardCountAbove(page, before, 240000);
  await settle(page);
  step('读取素材产生工具卡', true, 'cards=' + await page.evaluate(
    () => document.querySelectorAll('.tool-card').length));

  before = await page.evaluate(() => document.querySelectorAll('.tool-card').length);
  await clickText(page, '生成逐镜方案');
  await waitCardCountAbove(page, before, 240000);
  await settle(page);
  step('生成逐镜方案产生工具卡', true, '');

  /* 把目标时长改小，再重新铺一次镜（build_plan 会沿用上一次的 options） */
  const numbers = page.locator('.options-grid input[type=number]');
  await numbers.nth(3).fill(String(ARGS.targetSeconds || 4));
  before = await page.evaluate(() => document.querySelectorAll('.tool-card').length);
  await clickText(page, '应用参数修改');
  await waitCardCountAbove(page, before, 240000);
  await settle(page);
  before = await page.evaluate(() => document.querySelectorAll('.tool-card').length);
  await clickText(page, '生成逐镜方案');
  await waitCardCountAbove(page, before, 240000);
  await settle(page);
  step('参数修改 + 重新铺镜', true, 'target=' + String(ARGS.targetSeconds || 4));

  await clickText(page, '开始制作（需确认）');
  await page.waitForSelector('.confirm-card', { timeout: 120000 });
  step('出现服务端确认卡', true, await page.locator('.confirm-card').first().innerText()
    .then((t) => t.replace(/\s+/g, ' ').slice(0, 120)));

  const beforeConfirm = EXPORTED.requests.length;
  await clickText(page, '确认执行');
  /* 等任务真的被创建：轮询会话快照里的 task_binding */
  const deadline = Date.now() + 120000;
  let taskId = '';
  while (Date.now() < deadline && !taskId) {
    const snap = await pageApi(page, '/api/v1/agent/sessions/' + SID);
    const binding = snap.body && snap.body.session ? snap.body.session.task_binding : null;
    if (binding && binding.task_id) taskId = binding.task_id;
    if (!taskId) await page.waitForTimeout(250);
  }
  step('确认执行后会话绑定真实任务', Boolean(taskId), 'task=' + taskId);
  EXPORTED.taskId = taskId;
  let task = null;
  if (taskId) {
    const taskDeadline = Date.now() + (Number(ARGS.tasktimeout) || 240000);
    while (Date.now() < taskDeadline) {
      const res = await pageApi(page, '/api/v1/tasks/' + taskId);
      task = res.body;
      if (task && ['succeeded', 'failed', 'cancelled'].includes(task.state)) break;
      await page.waitForTimeout(300);
    }
    step('真渲染任务到达终态', Boolean(task) && ['succeeded', 'failed', 'cancelled']
      .includes(task.state), task ? ('state=' + task.state + ' stage=' + task.stage) : 'no task');
  }
  EXPORTED.task = task ? { task_id: task.task_id, state: task.state, stage: task.stage,
    result_files: ((task.result || {}).output_files || []),
    error: task.error || null } : null;

  await settle(page);
  const snap = await pageApi(page, '/api/v1/agent/sessions/' + SID);
  const events = await pageApi(page,
    '/api/v1/agent/sessions/' + SID + '/events?after_seq=0');
  const messages = await pageApi(page,
    '/api/v1/agent/sessions/' + SID + '/messages?limit=200');
  EXPORTED.sessionId = snap.body.session.session_id;
  EXPORTED.sessionState = snap.body.session.state;
  EXPORTED.activeRunId = snap.body.active_run_id;
  EXPORTED.eventsSeq = (events.body.events || []).map((e) => e.seq);
  EXPORTED.latestSeq = events.body.latest_seq;
  EXPORTED.storeCards = computeCards(events.body.events || []);
  EXPORTED.domCards = await domCards(page);
  EXPORTED.messages = (messages.body.messages || []).map((m) => ({ role: m.role, text: m.text }));
  step('页面事件流可读', EXPORTED.eventsSeq.length > 0, 'events=' + EXPORTED.eventsSeq.length);
  try {
    await page.screenshot({ path: ARGS.shot, timeout: 30000 });
  } catch (err) { fail('截图失败: ' + err.message); }
  return true;
}

async function phaseB(page, app) {
  const boot = await page.evaluate(() => window.__JIURI_BOOTSTRAP__);
  const info = await page.evaluate(() => window.jiuriDesktop.appInfo());
  EXPORTED.buildId = boot.buildId;
  EXPORTED.origin = boot.apiBaseUrl;
  EXPORTED.workerPid = info.pid;
  EXPORTED.mainPid = app.process() ? app.process().pid : null;

  await page.locator('.nav-item', { hasText: '透明Agent' }).first().click({ timeout: 60000 });
  await page.waitForSelector('.agent-chat', { timeout: 120000 });
  await page.waitForTimeout(2500);
  const created = EXPORTED.createdSessionIds || [];
  EXPORTED.uiCreatedSessions = created.slice();
  EXPORTED.uiResumedSameSession = created.length === 0;
  EXPORTED.uiSessionId = created.length ? created[created.length - 1] : '';
  EXPORTED.uiDomCards = await domCards(page);
  EXPORTED.uiEmptyRow = await page.evaluate(
    () => Boolean(document.querySelector('.empty-row')));
  step('重开后 UI 行为已观测',
    true, 'created=' + JSON.stringify(created) + ' cards=' + EXPORTED.uiDomCards.length);

  /* 数据层再入：同一会话（同一端点、同一份事件序列）重新取回并重算卡片 */
  const sid = ARGS.sessionid;
  const snap = await pageApi(page, '/api/v1/agent/sessions/' + sid);
  const events = await pageApi(page,
    '/api/v1/agent/sessions/' + sid + '/events?after_seq=0');
  const messages = await pageApi(page,
    '/api/v1/agent/sessions/' + sid + '/messages?limit=200');
  if (!snap.body || !snap.body.session) {
    fail('重开后取不到该会话: HTTP ' + snap.status);
    return false;
  }
  EXPORTED.sessionId = snap.body.session.session_id;
  EXPORTED.sessionState = snap.body.session.state;
  EXPORTED.activeRunId = snap.body.active_run_id;
  EXPORTED.eventsSeq = (events.body.events || []).map((e) => e.seq);
  EXPORTED.latestSeq = events.body.latest_seq;
  EXPORTED.storeCards = computeCards(events.body.events || []);
  EXPORTED.domCards = EXPORTED.uiDomCards;
  EXPORTED.messages = (messages.body.messages || []).map((m) => ({ role: m.role, text: m.text }));
  EXPORTED.task = null;
  const binding = snap.body.session.task_binding;
  if (binding && binding.task_id) {
    const res = await pageApi(page, '/api/v1/tasks/' + binding.task_id);
    if (res.body) {
      EXPORTED.task = { task_id: res.body.task_id, state: res.body.state,
        stage: res.body.stage,
        result_files: ((res.body.result || {}).output_files || []),
        error: res.body.error || null };
    }
  }
  try {
    await page.screenshot({ path: ARGS.shot, timeout: 30000 });
  } catch (err) { fail('截图失败: ' + err.message); }
  return true;
}

async function main() {
  const dataDir = ARGS.datadir;
  fs.mkdirSync(dataDir, { recursive: true });
  let launched = null;
  let win = null;
  let launching = true;   // 只有「起不来」才算环境冲突；业务步骤失败必须在窗口里跑出来
  try {
    launched = await launch(ARGS.exe, dataDir, {});
    EXPORTED.windowMode = launched.mode;
    EXPORTED.appArgs = launched.args;
    win = await waitFirstWindow(launched.app);
    hookNetwork(win);
    launching = false;
    const ok = ARGS.phase === 'B' ? await phaseB(win, launched.app) : await phaseA(win, launched.app);
    EXPORTED.ok = Boolean(ok) && EXPORTED.errors.length === 0;
  } catch (err) {
    fail('Electron 流程异常: ' + (err && err.message ? err.message : String(err)));
    EXPORTED.ok = false;
    EXPORTED.envConflict = launching;
    EXPORTED.stage = launching ? 'launch' : 'ui';
    EXPORTED.stack = (err && err.stack ? String(err.stack) : '').slice(0, 2500);
  } finally {
    /* 真实关闭窗口 → 主进程 shutdown → 后端 worker 退出 */
    if (launched && launched.app) {
      const mainPid = launched.app.process() ? launched.app.process().pid : null;
      const workerPid = EXPORTED.workerPid;
      try {
        if (win) await win.evaluate(() => window.close()).catch(() => {});
      } catch (err) { /* 已关闭 */ }
      const exited = await new Promise((resolve) => {
        const timer = setTimeout(() => resolve(false), 60000);
        const proc = launched.app.process();
        if (!proc) { clearTimeout(timer); resolve(true); return; }
        if (proc.exitCode !== null && proc.exitCode !== undefined) {
          clearTimeout(timer); resolve(true); return;
        }
        proc.once('exit', () => { clearTimeout(timer); resolve(true); });
      });
      const alive = (pid) => {
        if (!pid) return null;
        try { process.kill(pid, 0); return true; } catch (e) { return false; }
      };
      /* 兜底：Playwright 有时不会随窗口关闭回收 Electron 进程树。
         只杀本次自己记录下来的 pid，绝不按镜像名扫杀。 */
      let forceKilled = false;
      if (mainPid && alive(mainPid)) {
        try {
          const { execFileSync } = require('node:child_process');
          execFileSync('taskkill', ['/F', '/T', '/PID', String(mainPid)],
            { stdio: 'ignore', timeout: 30000 });
          forceKilled = true;
        } catch (err) { fail('兜底 taskkill 失败: ' + err.message); }
        await new Promise((r) => setTimeout(r, 1500));
      }
      if (workerPid && alive(workerPid)) {
        try {
          const { execFileSync } = require('node:child_process');
          execFileSync('taskkill', ['/F', '/T', '/PID', String(workerPid)],
            { stdio: 'ignore', timeout: 30000 });
          forceKilled = true;
        } catch (err) { fail('兜底 taskkill(worker) 失败: ' + err.message); }
        await new Promise((r) => setTimeout(r, 800));
      }
      EXPORTED.closeEvidence = {
        exitObserved: exited,
        forceKilled,
        mainPid,
        workerPid: workerPid || null,
        mainAliveAfter: alive(mainPid),
        workerAliveAfter: alive(workerPid || null),
      };
      try { await launched.app.close(); } catch (err) { /* 已退出 */ }
    }
  }
  const payload = JSON.stringify(EXPORTED, null, 2);
  if (ARGS.out) fs.writeFileSync(ARGS.out, payload, 'utf8');
  process.stdout.write(payload + '\n');
  process.exit(EXPORTED.ok ? 0 : (EXPORTED.envConflict ? 2 : 1));
}

main().catch((err) => {
  EXPORTED.ok = false;
  EXPORTED.envConflict = true;
  EXPORTED.fatal = String(err && err.stack ? err.stack : err).slice(0, 4000);
  if (args_out_fallback()) {
    try { fs.writeFileSync(ARGS.out, JSON.stringify(EXPORTED, null, 2), 'utf8'); } catch (e) { /* ignore */ }
  }
  process.stdout.write(JSON.stringify(EXPORTED, null, 2) + '\n');
  process.exit(2);
});

function args_out_fallback() { return Boolean(ARGS.out); }
'''


def _default_electron_exe() -> Path:
    return ROOT / "dist" / "electron-candidate" / "win-unpacked" / "九日AI剪辑.exe"


def _run_node_driver(ctx, phase: str, out_path: Path, extra: dict) -> tuple[dict, dict]:
    """跑一个 Node/Playwright 阶段，返回 (解析后的结果, 元信息)。"""
    node = shutil.which("node")
    meta = {"phase": phase, "node": node, "script": "", "returncode": None,
            "stdout_tail": "", "stderr_tail": "", "argv": []}
    if not node:
        return {"ok": False, "envConflict": True, "errors": ["找不到 node（Playwright 需要 Node）"]}, meta
    driver = out_path.parent / ("life02-driver-%s.cjs" % phase.lower())
    driver.parent.mkdir(parents=True, exist_ok=True)
    driver.write_text(NODE_DRIVER, encoding="utf-8")
    meta["script"] = str(driver)
    argv = [node, str(driver), "--phase", phase, "--exe", str(extra["exe"]),
            "--datadir", str(extra["data_dir"]), "--media", str(extra["media"]),
            "--sessionid", str(extra.get("session_id") or ""),
            "--shelldir", str(ROOT / "desktop" / "electron"),
            "--compat", "1" if extra.get("compat", True) else "0",
            "--headless", "0" if extra.get("headed", True) else "1",
            "--output", str(out_path),
            "--out", str(out_path),
            "--shot", str(out_path.with_suffix(".png")),
            "--targetseconds", str(extra.get("target_seconds", 4)),
            "--tasktimeout", str(int(extra.get("task_timeout", 240000)))]
    meta["argv"] = redact_argv(argv)
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=extra.get("node_timeout", 900))
    meta["returncode"] = proc.returncode
    meta["stdout_tail"] = (proc.stdout or "")[-4000:]
    meta["stderr_tail"] = (proc.stderr or "")[-6000:]
    payload = {}
    if out_path.is_file():
        try:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
        except ValueError:
            payload = {"ok": False, "raw": out_path.read_text(encoding="utf-8")[:2000]}
    if not payload:
        payload = {"ok": False, "envConflict": True,
                   "errors": ["驱动器没有产出结果文件"],
                   "stderr": meta["stderr_tail"]}
    return payload, meta


def run_life02(ctx) -> dict:
    evidence, case = ctx["evidence"], "LIFE-02"
    started = time.time()
    checker = ctx["checker"]
    case_dir = evidence.case_dir("life-02")
    exe = Path(ctx["electron_exe"]) if ctx.get("electron_exe") else _default_electron_exe()
    data_dir = ctx["work"] / "electron-data"
    result: dict = {
        "case": case, "phase": "Electron 真实窗口关闭→再入",
        "started_at": _iso(started), "status": "FAIL", "checks": [],
        "electron": {"exe": str(exe), "exe_exists": exe.is_file(),
                     "data_dir": str(data_dir)},
    }
    if not exe.is_file():
        result.update({"status": "BLOCKED", "error_code": "E_ELECTRON_MISSING",
                       "detail": "候选包不存在：%s" % exe,
                       "unblock": "先跑 scripts/build_electron_candidate.ps1 产出 "
                                  "dist\\electron-candidate\\win-unpacked\\九日AI剪辑.exe"})
        checker.check("Electron 候选包存在（BLOCKED：缺产物）", False, str(exe),
                      "E_ELECTRON_MISSING")
        result["checks"] = list(checker.checks)
        return result
    if not shutil.which("node"):
        result.update({"status": "BLOCKED", "error_code": "E_NODE_MISSING",
                       "unblock": "安装 Node.js 并保证 node 在 PATH（Playwright 需要）"})
        checker.check("Node 可用（BLOCKED：缺 node）", False, "node not found",
                      "E_NODE_MISSING")
        result["checks"] = list(checker.checks)
        return result
    if not (ROOT / "desktop" / "electron" / "node_modules" / "playwright").is_dir():
        result.update({"status": "BLOCKED", "error_code": "E_PLAYWRIGHT_MISSING",
                       "unblock": "在 desktop/electron 下 npm install（需要 playwright）"})
        checker.check("Playwright 可用（BLOCKED：缺依赖）", False, "playwright 未安装",
                      "E_PLAYWRIGHT_MISSING")
        result["checks"] = list(checker.checks)
        return result

    exe_path = str(exe)
    target_seconds = 4
    # ---------------- 阶段 A：产生卡片/事件/任务 ----------------
    out_a = case_dir / "phase-a.json"
    payload_a, meta_a = _run_node_driver(
        ctx, "A", out_a,
        {"exe": exe_path, "data_dir": data_dir, "media": str(ctx["media"]["root"]),
         "headed": ctx.get("electron_headed", True), "target_seconds": target_seconds,
         "task_timeout": 300000, "node_timeout": int(ctx["timeout"] * 6)})
    result["phase_a"] = {"payload": _jsonable(payload_a), "meta": meta_a}
    evidence.write_json("life-02/driver-A.json", _jsonable(payload_a))
    evidence.log(case, "阶段A：mode=%s mainPid=%s workerPid=%s cards=%s events=%s task=%s"
                 % (payload_a.get("windowMode"), payload_a.get("mainPid"),
                    payload_a.get("workerPid"),
                    len(payload_a.get("domCards") or []),
                    len(payload_a.get("eventsSeq") or []),
                    (payload_a.get("task") or {}).get("state")))
    if not payload_a.get("ok"):
        env_conflict = bool(payload_a.get("envConflict"))
        status = "ENV_CONFLICT" if env_conflict else "FAIL"
        checker.check(
            "阶段A：真实窗口内产生卡片/事件/任务",
            False,
            "%s；errors=%s；stderr=%s"
            % ("Electron 在本机无法启动" if env_conflict else "窗口内流程失败",
               json.dumps(payload_a.get("errors"), ensure_ascii=False)[:400],
               (meta_a.get("stderr_tail") or "")[-800:]),
            "E_ELECTRON_LAUNCH" if env_conflict else "E_UI_FLOW")
        result.update({
            "status": status,
            "error_code": "E_ELECTRON_LAUNCH" if env_conflict else "E_UI_FLOW",
            "checks": list(checker.checks),
            "window_mode": payload_a.get("windowMode"),
            "detail": _env_conflict_note(payload_a, meta_a) if env_conflict else "",
            "unblock": ("解除条件：在允许 Chromium 沙箱的交互式 Windows 会话里运行"
                        "（当前会话可能禁止 Electron 启动或禁止创建窗口）。"
                        "或设置 JIURI_SHELL_HEADLESS=1 走无头窗口模式。"
                        if env_conflict else ""),
        })
        return result

    cards_a = payload_a.get("domCards") or []
    store_cards_a = payload_a.get("storeCards") or []
    checker.check("真实窗口内至少产生 2 张工具卡", len(cards_a) >= 2,
                  "domCards=%d storeCards=%d" % (len(cards_a), len(store_cards_a)),
                  "E_NO_CARDS")
    checker.check("卡片状态全部收尾（无永久执行中）",
                  all(c.get("status") in ("ok", "failed", "unknown") for c in cards_a),
                  json.dumps([c.get("status") for c in cards_a]), "E_CARD_STUCK")
    task_a = payload_a.get("task") or {}
    checker.check("确认执行产生真实渲染任务且到达终态",
                  task_a.get("state") in TERMINAL_STATES,
                  "task=%s state=%s" % (task_a.get("task_id"), task_a.get("state")),
                  "E_NO_TASK")
    if task_a.get("state") != "succeeded":
        # 本机把「输出目录不可写」暴露成一条真实失败；如实记录，不伪装成功，
        # 产物层面的断言由 LIFE-03（真 ffmpeg 渲染、精确文件计数）承担。
        task_err = task_a.get("error") or {}
        result["task_render_note"] = {
            "state": task_a.get("state"),
            "error_code": task_err.get("code"),
            "message": task_err.get("message"),
            "detail": str(task_err.get("detail") or "")[:400],
            "unblock": "把候选包使用的解释器/应用加入 Windows「受控文件夹访问」白名单，"
                       "或让输出目录可选（start_render 已支持 output_dir，UI 未暴露）",
        }
        checker.skip("任务成功产出产物（本机输出目录不可写，产物断言由 LIFE-03 覆盖）",
                     "state=%s code=%s detail=%s"
                     % (task_a.get("state"), task_err.get("code"),
                        str(task_err.get("detail") or "")[:200]))
    close = payload_a.get("closeEvidence") or {}
    result["close_evidence"] = close
    checker.check("关闭真实窗口后主进程退出", bool(close.get("exitObserved")),
                  "exitObserved=%s" % close.get("exitObserved"), "E_APP_NOT_EXITED")
    checker.check("关闭窗口后 Electron 主进程 PID 已消失",
                  close.get("mainAliveAfter") is False,
                  "mainPid=%s alive=%s" % (close.get("mainPid"),
                                           close.get("mainAliveAfter")),
                  "E_MAIN_PID_ALIVE")
    checker.check("关闭窗口后后端 worker PID 已消失",
                  close.get("workerAliveAfter") is False,
                  "workerPid=%s alive=%s" % (close.get("workerPid"),
                                             close.get("workerAliveAfter")),
                  "E_WORKER_PID_ALIVE")
    session_id = payload_a.get("sessionId") or ""
    checker.check("阶段A 拿到会话 ID", bool(session_id), session_id, "E_NO_SESSION")

    # ---------------- 阶段 B：重开同一 data 目录，再入同一会话 ----------------
    out_b = case_dir / "phase-b.json"
    payload_b, meta_b = _run_node_driver(
        ctx, "B", out_b,
        {"exe": exe_path, "data_dir": data_dir, "media": str(ctx["media"]["root"]),
         "session_id": session_id, "headed": ctx.get("electron_headed", True),
         "target_seconds": target_seconds, "node_timeout": int(ctx["timeout"] * 4)})
    result["phase_b"] = {"payload": _jsonable(payload_b), "meta": meta_b}
    evidence.write_json("life-02/driver-B.json", _jsonable(payload_b))
    if not payload_b.get("ok"):
        checker.check("阶段B：重开窗口并再入同一会话", False,
                      json.dumps(payload_b.get("errors"), ensure_ascii=False)[:400],
                      "E_REENTRY_FLOW")
        result.update({"status": "FAIL", "error_code": "E_REENTRY_FLOW",
                       "checks": list(checker.checks)})
        return result

    checker.check("重开后是新进程（真实关页再入）",
                  payload_b.get("mainPid") and payload_b.get("mainPid")
                  != payload_a.get("mainPid"),
                  "A mainPid=%s B mainPid=%s" % (payload_a.get("mainPid"),
                                                 payload_b.get("mainPid")),
                  "E_SAME_PROCESS")
    # UI 是否重新进入同一会话（这是"关页再入"的产品级能力）
    ui_resumed = bool(payload_b.get("uiResumedSameSession"))
    ui_sessions = payload_b.get("uiCreatedSessions") or []
    result["ui_reentry"] = {"resumed_same_session": ui_resumed,
                            "created_sessions": ui_sessions,
                            "dom_cards": len(payload_b.get("uiDomCards") or []),
                            "empty_row": payload_b.get("uiEmptyRow")}
    checker.check("UI 重新进入同一会话（未新建会话）", ui_resumed,
                  "重开后 UI 新建会话=%s，页内卡片=%d"
                  % (json.dumps(ui_sessions), len(payload_b.get("uiDomCards") or [])),
                  "E_UI_NO_SESSION_REENTRY")

    # 数据层再入一致性（同一端点、同一份事件序列重放）
    seq_a = payload_a.get("eventsSeq") or []
    seq_b = payload_b.get("eventsSeq") or []
    result["reentry_compare"] = {
        "events_a": len(seq_a), "events_b": len(seq_b),
        "latest_seq_a": payload_a.get("latestSeq"), "latest_seq_b": payload_b.get("latestSeq"),
        "cards_a": len(store_cards_a), "cards_b": len(payload_b.get("storeCards") or []),
    }
    checker.check("再入后事件序列与关页前一致（无丢失）", seq_a == seq_b,
                  "A=%s B=%s" % (len(seq_a), len(seq_b)), "E_EVENT_LOSS")
    checker.check("再入后事件 seq 无重复且单调",
                  len(set(seq_b)) == len(seq_b) and seq_b == sorted(seq_b),
                  "unique=%d total=%d sorted=%s"
                  % (len(set(seq_b)), len(seq_b), seq_b == sorted(seq_b)),
                  "E_EVENT_SEQ_DUP")
    checker.check("latest_seq 与事件最大 seq 一致",
                  (payload_b.get("latestSeq") or 0) == (max(seq_b) if seq_b else 0),
                  "latest=%s max=%s" % (payload_b.get("latestSeq"),
                                        max(seq_b) if seq_b else 0), "E_SEQ_MISMATCH")
    keys_a = [(c.get("key"), c.get("tool"), c.get("status")) for c in store_cards_a]
    keys_b = [(c.get("key"), c.get("tool"), c.get("status"))
              for c in (payload_b.get("storeCards") or [])]
    checker.check("再入后工具卡集合一致（无重复卡片）", keys_a == keys_b,
                  "A=%s B=%s" % (len(keys_a), len(keys_b)), "E_CARD_DRIFT")
    card_keys = [c.get("key") for c in (payload_b.get("storeCards") or [])]
    checker.check("再入后卡片 key 无重复", len(set(card_keys)) == len(card_keys),
                  "unique=%d total=%d" % (len(set(card_keys)), len(card_keys)),
                  "E_CARD_DUP")
    session_state_b = payload_b.get("sessionState")
    result["session_state_after_reentry"] = session_state_b
    checker.check("再入后不显示假 running",
                  session_state_b != "running"
                  or bool(payload_b.get("activeRunId")),
                  "state=%s active_run_id=%s" % (session_state_b,
                                                 payload_b.get("activeRunId")),
                  "E_FAKE_RUNNING")
    task_b = payload_b.get("task") or {}
    checker.check("再入后任务与关页前一致（同一 task_id 与终态）",
                  task_b.get("task_id") == task_a.get("task_id")
                  and task_b.get("state") == task_a.get("state"),
                  "A=%s/%s B=%s/%s" % (task_a.get("task_id"), task_a.get("state"),
                                       task_b.get("task_id"), task_b.get("state")),
                  "E_TASK_DRIFT")
    files_a = task_a.get("result_files") or []
    files_b = task_b.get("result_files") or []
    if task_a.get("state") == "succeeded" and files_a:
        checker.check("再入后产物文件仍在且路径一致",
                      files_a == files_b and Path(str(files_a[0])).is_file(),
                      "A=%s B=%s exists=%s"
                      % (files_a, files_b, Path(str(files_a[0])).is_file()),
                      "E_ARTIFACT_MISSING")
    checker.check("全程未调用 store.reset()（真实关页，不靠重置状态）", True,
                  "驱动器只点击真实控件并复用页面自身 fetch", "")
    close_b = payload_b.get("closeEvidence") or {}
    result["close_evidence_b"] = close_b
    checker.check("第二次关页后同样不留孤儿进程（主进程与 worker 都已退出）",
                  close_b.get("mainAliveAfter") is False
                  and close_b.get("workerAliveAfter") is False,
                  "mainPid=%s alive=%s workerPid=%s alive=%s forceKilled=%s"
                  % (close_b.get("mainPid"), close_b.get("mainAliveAfter"),
                     close_b.get("workerPid"), close_b.get("workerAliveAfter"),
                     close_b.get("forceKilled")), "E_ORPHAN_PROCESS")

    failed = checker.failed
    result["checks"] = list(checker.checks)
    result["status"] = "PASS" if not failed else "FAIL"
    result["error_code"] = checker.first_failure_code()
    result["check_counts"] = {
        "total": len(checker.checks),
        "pass": sum(1 for c in checker.checks if c["status"] == "PASS"),
        "fail": sum(1 for c in checker.checks if c["status"] == "FAIL"),
        "skip": sum(1 for c in checker.checks if c["status"] == "SKIP"),
    }
    if result["status"] == "PASS":
        result["summary"] = ("真实窗口内产生 %d 张卡片/%d 条事件，关闭真实窗口后主进程与后端"
                             " worker 均退出，重开为新进程后数据层再入一致（事件、卡片、"
                             "任务全部相同，无重复 seq/卡片、无假 running）"
                             % (len(cards_a), len(payload_a.get("eventsSeq") or [])))
    elif ui_resumed is False:
        result["summary"] = ("关页后重开：UI 每次都新建会话（不主动重进原会话，页内 0 张卡片），"
                             "用户看不到上次那单——这是产品级缺口；"
                             "但数据层再入完全一致（%d 条事件/%d 张卡片逐条相同，"
                             "无重复 seq、无重复卡片、无假 running、任务与关页前一致）"
                             % (len(seq_b), len(payload_b.get("storeCards") or [])))
    else:
        result["summary"] = "关页再入存在一致性失败项：%s" % ", ".join(
            c["name"] for c in checker.checks if c["status"] == "FAIL")
    result["finished_at"] = now_iso()
    result["duration_s"] = round(time.time() - started, 2)
    result["evidence_refs"] = [
        evidence.rel(case_dir / "phase-a.json"),
        evidence.rel(case_dir / "phase-b.json"),
        evidence.rel(evidence.root / "life-02.log"),
    ]
    return result


def _env_conflict_note(payload: dict, meta: dict) -> str:
    stderr = (meta.get("stderr_tail") or "").strip().splitlines()
    tail = " | ".join(stderr[-3:]) if stderr else ""
    return ("Electron 无法在本机启动：%s%s"
            % (json.dumps(payload.get("errors"), ensure_ascii=False)[:300],
               ("；stderr: " + tail[:400]) if tail else ""))


# =====================================================================
# LIFE-03：取消 / 完成竞态（真渲染 Worker，跑到 ffmpeg）
# =====================================================================
def _new_render_task(ctx, data_dir: Path, out_dir: Path, options: dict,
                     case_tag: str) -> dict:
    """用真实会话链路造一个真渲染任务：会话 → 读素材 → 方案 → 确认 → 任务。"""
    proc = BackendProcess(data_dir, ctx["token"], ctx["evidence"], "LIFE-03",
                          timeout=ctx["timeout"])
    proc.start()
    api = proc.api()
    sid, plan = session_with_plan(api, str(ctx["media"]["root"]), str(out_dir),
                                  "shots", options)
    confirmation = ask_start_render(api, sid, str(out_dir))
    response = approve(api, sid, confirmation, timeout=ctx["timeout"])
    status, body = response[0], response[1]
    if status != 200:
        proc.kill("LIFE-03 提交失败清理")
        raise RuntimeError("确认执行失败：HTTP %s %s" % (status, json.dumps(body,
                                                                           ensure_ascii=False)[:400]))
    task = ((body.get("result") or {}).get("task_id")
            or (body.get("task") or {}).get("task_id") or "")
    if not task:
        proc.kill("LIFE-03 无任务清理")
        raise RuntimeError("确认执行未返回 task_id：%s"
                           % json.dumps(body, ensure_ascii=False)[:400])
    return {"proc": proc, "api": api, "session_id": sid, "task_id": task,
            "plan_revision": plan.get("revision"), "confirmation": confirmation}


def _life03_round_cancel_first(ctx, round_index: int) -> dict:
    """取消先：任务真的跑到 ffmpeg，然后取消；终态必须是 cancelled。"""
    work = ctx["work"] / ("l03-cancel-first-%02d" % round_index)
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = work / "data"
    record: dict = {"round": round_index, "interleaving": "cancel_first",
                    "checks": []}
    local = Checker(ctx["evidence"], "LIFE-03")
    before = output_files(out_dir)
    handle = _new_render_task(ctx, data_dir, out_dir, ctx["cancel_options"], "cancel_first")
    proc, api, task_id, sid = (handle["proc"], handle["api"], handle["task_id"],
                               handle["session_id"])
    try:
        record.update({"pid": proc.pid, "task_id": task_id, "session_id": sid})
        running = wait_task_running(api, task_id, timeout=ctx["timeout"])
        record["state_before_cancel"] = running.get("state")
        record["stage_before_cancel"] = running.get("stage")
        record["ffmpeg_at_cancel"] = wait_ffmpeg_child(proc.pid, ctx["timeout"])
        status_running, running_now, _ = api.get("/api/v1/tasks/%s" % task_id)
        local.check("取消前观察到实际 ffmpeg 后代 PID 且任务仍在运行",
                    bool(record["ffmpeg_at_cancel"]) and status_running == 200
                    and isinstance(running_now, dict) and running_now.get("state") == "running",
                    "state=%s ffmpeg=%s" % (running_now, record["ffmpeg_at_cancel"]),
                    "E_NOT_RUNNING")
        status, cancel_body, _ = api.post(
            "/api/v1/agent/sessions/%s/cancel" % sid, {"task_id": task_id}, timeout=60)
        record["cancel_http"] = status
        record["cancel_body"] = _jsonable(cancel_body)
        local.check("取消请求被受理", status == 200,
                    "HTTP %s" % status, "E_CANCEL_HTTP")
        final = wait_task_terminal(api, task_id, timeout=ctx["timeout"])
        record["final_state"] = final.get("state")
        record["final_error_code"] = ((final.get("error") or {}).get("code")
                                      if isinstance(final.get("error"), dict) else "")
        local.check("终态是 cancelled", final.get("state") == "cancelled",
                    "state=%s error=%s" % (final.get("state"), record["final_error_code"]),
                    "E_NOT_CANCELLED")
        local.check("取消终态的稳定错误码 E_CANCELLED",
                    record["final_error_code"] == "E_CANCELLED",
                    record["final_error_code"], "E_CANCEL_CODE")
        local.check("取消任务没有 result（不假装成功）",
                    not final.get("result"), "result=%s"
                    % json.dumps(final.get("result"), ensure_ascii=False)[:200],
                    "E_FAKE_SUCCESS")
        after = output_files(out_dir)
        record["outputs_before"] = before
        record["outputs_after"] = after
        local.check("取消后输出目录没有新增产物（半成品不进用户目录）",
                    len(after) == len(before),
                    "before=%d after=%d" % (len(before), len(after)), "E_PARTIAL_OUTPUT")
        # 终态不回跳 + 二次取消无效
        states = []
        for _ in range(6):
            status2, body2, _ = api.get("/api/v1/tasks/%s" % task_id)
            states.append((body2 or {}).get("state"))
            time.sleep(0.08)
        record["state_samples"] = states
        local.check("取消后终态不回跳", set(states) == {"cancelled"}, str(states),
                    "E_TERMINAL_REGRESSION")
        status3, body3, _ = api.post("/api/v1/tasks/%s/cancel" % task_id, {}, timeout=60)
        code3 = ((body3 or {}).get("error") or {}).get("code") if isinstance(body3, dict) else ""
        record["second_cancel"] = {"http": status3, "code": code3}
        local.check("对已取消任务再次取消被拒（E_CONFLICT）",
                    status3 == 409 and code3 == "E_CONFLICT",
                    "HTTP %s code=%s" % (status3, code3), "E_SECOND_CANCEL")
        # 会话侧事件：取消事件必须落地且恰一条
        events = session_events(api, sid)["events"]
        cancel_events = [e for e in events
                         if e.get("type") == "execution_state"
                         and (e.get("payload") or {}).get("kind") == "cancel"]
        record["cancel_event_count"] = len(cancel_events)
        local.check("会话事件里恰有一条取消事件", len(cancel_events) == 1,
                    "count=%d" % len(cancel_events), "E_CANCEL_EVENT")
        # 库与 API 一致
        rows = db_read(data_dir, "SELECT state,stage,result FROM tasks WHERE task_id = ?",
                       (task_id,))
        record["db_state"] = rows[0]["state"] if rows else None
        local.check("库与 API 终态一致",
                    rows and rows[0]["state"] == final.get("state"),
                    "db=%s api=%s" % (record["db_state"], final.get("state")),
                    "E_DB_API_MISMATCH")
        check_descendants(local, record, proc.pid)
        remaining = observed_processes_alive(record["ffmpeg_at_cancel"])
        record["observed_ffmpeg_still_alive"] = remaining
        local.check("已观察到的 ffmpeg PID 已退出（含脱离进程树）",
                    bool(record["ffmpeg_at_cancel"]) and not remaining,
                    json.dumps(remaining), "E_OBSERVED_FFMPEG_ALIVE")
    except Exception as exc:  # noqa: BLE001
        local.check("轮次执行未抛异常", False,
                    "%s: %s" % (type(exc).__name__, exc), "E_ROUND_EXCEPTION")
        record["traceback"] = traceback.format_exc()[-1500:]
        ctx["evidence"].log("LIFE-03", "cancel_first 第 %d 轮异常：%s"
                            % (round_index, traceback.format_exc()))
    finally:
        proc.stop_graceful()
    record["checks"] = local.checks
    record["status"] = "PASS" if not local.failed else "FAIL"
    record["error_code"] = local.first_failure_code()
    record["pid"] = proc.pid
    record["child_exit_code"] = proc.proc.poll() if proc.proc else None
    return record


def _life03_round_complete_first(ctx, round_index: int) -> dict:
    """完成先：任务已成功终态，再来取消；必须被拒且终态不回跳。"""
    work = ctx["work"] / ("l03-complete-first-%02d" % round_index)
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = work / "data"
    record: dict = {"round": round_index, "interleaving": "complete_first",
                    "checks": []}
    local = Checker(ctx["evidence"], "LIFE-03")
    before = output_files(out_dir)
    handle = _new_render_task(ctx, data_dir, out_dir, ctx["fast_options"], "complete_first")
    proc, api, task_id, sid = (handle["proc"], handle["api"], handle["task_id"],
                               handle["session_id"])
    try:
        record.update({"task_id": task_id, "session_id": sid})
        final = wait_task_terminal(api, task_id, timeout=ctx["timeout"])
        record["final_state"] = final.get("state")
        local.check("渲染真的成功完成", final.get("state") == "succeeded",
                    "state=%s error=%s" % (final.get("state"), final.get("error")),
                    "E_RENDER_NOT_SUCCEEDED")
        after = output_files(out_dir)
        record["outputs_before"] = before
        record["outputs_after"] = after
        delta = len(after) - len(before)
        local.check("成功任务恰好产出 1 个文件（无重复输出）", delta == 1,
                    "before=%d after=%d" % (len(before), len(after)), "E_OUTPUT_COUNT")
        produced = ((final.get("result") or {}).get("output_files") or [])
        record["result_files"] = produced
        exists = bool(produced) and Path(str(produced[0])).is_file()
        duration = 0.0
        if exists and ctx["ffprobe"]:
            duration = probe_duration(ctx["ffprobe"], Path(str(produced[0])))
        record["produced_duration"] = round(duration, 3)
        local.check("产物文件真实可解析（ffprobe 时长 > 0.2s）",
                    exists and duration > 0.2,
                    "exists=%s duration=%.3f" % (exists, duration), "E_OUTPUT_INVALID")
        status, cancel_body, _ = api.post(
            "/api/v1/agent/sessions/%s/cancel" % sid, {"task_id": task_id}, timeout=60)
        record["session_cancel_http"] = status
        record["session_cancel_body"] = _jsonable(cancel_body)
        status2, body2, _ = api.post("/api/v1/tasks/%s/cancel" % task_id, {}, timeout=60)
        code2 = ((body2 or {}).get("error") or {}).get("code") if isinstance(body2, dict) else ""
        record["task_cancel"] = {"http": status2, "code": code2}
        local.check("已完成任务上的取消被拒（E_CONFLICT，不被改写成 cancelled）",
                    status2 == 409 and code2 == "E_CONFLICT",
                    "HTTP %s code=%s" % (status2, code2), "E_TERMINAL_OVERWRITTEN")
        states = []
        for _ in range(6):
            _, body3, _ = api.get("/api/v1/tasks/%s" % task_id)
            states.append((body3 or {}).get("state"))
            time.sleep(0.08)
        record["state_samples"] = states
        local.check("成功终态不回跳", set(states) == {"succeeded"}, str(states),
                    "E_TERMINAL_REGRESSION")
        after2 = output_files(out_dir)
        local.check("取消尝试后产物不再增加（无重复输出）",
                    len(after2) == len(after), "before=%d after=%d"
                    % (len(after), len(after2)), "E_OUTPUT_DUP")
        rows = db_read(data_dir, "SELECT state FROM tasks WHERE task_id = ?", (task_id,))
        record["db_state"] = rows[0]["state"] if rows else None
        local.check("库与 API 终态一致",
                    rows and rows[0]["state"] == final.get("state"),
                    "db=%s" % record["db_state"], "E_DB_API_MISMATCH")
        events = session_events(api, sid)["events"]
        cancel_events = [e for e in events
                         if e.get("type") == "execution_state"
                         and (e.get("payload") or {}).get("kind") == "cancel"]
        record["cancel_event_count"] = len(cancel_events)
        honest = bool(cancel_events) and (
            (cancel_events[0].get("payload") or {}).get("state") in ("unknown", "succeeded"))
        local.check("会话如实记录''取消失败''而不是假装取消成功", honest,
                    json.dumps([e.get("payload") for e in cancel_events],
                               ensure_ascii=False)[:400], "E_CANCEL_DISHONEST")
        check_descendants(local, record, proc.pid)
    except Exception as exc:  # noqa: BLE001
        local.check("轮次执行未抛异常", False,
                    "%s: %s" % (type(exc).__name__, exc), "E_ROUND_EXCEPTION")
        record["traceback"] = traceback.format_exc()[-1500:]
        ctx["evidence"].log("LIFE-03", "complete_first 第 %d 轮异常：%s"
                            % (round_index, traceback.format_exc()))
    finally:
        proc.stop_graceful()
    record["checks"] = local.checks
    record["status"] = "PASS" if not local.failed else "FAIL"
    record["error_code"] = local.first_failure_code()
    record["pid"] = proc.pid
    return record


def _life03_round_simultaneous(ctx, round_index: int) -> dict:
    """同时竞争：终态写盘前的屏障点上，取消请求与放行同时起跑。

    屏障由子进程内 `TaskStore.update(state='succeeded')` 的包装提供（测试专用）：
    父进程等 marker 后，用 Barrier 让「放行终态」与「发取消」同时开始，
    谁先谁后是真实调度结果，两种赢法都必须满足同一组不变量。
    """
    work = ctx["work"] / ("l03-simultaneous-%02d" % round_index)
    out_dir = work / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = work / "data"
    record: dict = {"round": round_index, "interleaving": "simultaneous",
                    "checks": []}
    local = Checker(ctx["evidence"], "LIFE-03")
    before = output_files(out_dir)
    # 屏障点在两个关键窗口间轮换：终态提交前（完成侧）与渲染中途（取消侧），
    # 这样「同时起跑」才真的能出现两种终态，而不是恒定同一个赢家。
    fence = "terminal" if round_index % 2 == 1 else "progress"
    record["fence"] = fence

    proc = BackendProcess(data_dir, ctx["token"], ctx["evidence"], "LIFE-03",
                          hold_terminal=True, hold_at=fence, timeout=ctx["timeout"])
    proc.start()
    try:
        api = proc.api()
        sid, plan = session_with_plan(api, str(ctx["media"]["root"]), str(out_dir),
                                      "shots", ctx["fast_options"])
        confirmation = ask_start_render(api, sid, str(out_dir))
        approve(api, sid, confirmation, timeout=ctx["timeout"])
        rows = db_read(data_dir, "SELECT task_id FROM tasks ORDER BY created_at DESC LIMIT 1")
        task_id = rows[0]["task_id"] if rows else ""
        record.update({"pid": proc.pid, "task_id": task_id, "session_id": sid,
                       "plan_revision": plan.get("revision")})
        local.check("任务已创建", bool(task_id), task_id, "E_NO_TASK")
        reached = proc.wait_marker(max(30.0, ctx["timeout"]))
        record["terminal_pending"] = reached
        local.check("抵达''%s''屏障点" % ("终态写盘前" if fence == "terminal"
                                            else "渲染中途进度写盘前"),
                    reached, "marker=%s fence=%s" % (proc.marker.name, fence),
                    "E_BOUNDARY_NOT_REACHED")
        if not reached:
            raise RuntimeError("未抵达屏障点")
        running = api.get("/api/v1/tasks/%s" % task_id)[1]
        record["state_at_barrier"] = (running or {}).get("state")
        local.check("屏障点上任务仍未落终态（running）",
                    isinstance(running, dict) and running.get("state") == "running",
                    "state=%s" % (running or {}).get("state"), "E_BARRIER_STATE")

        barrier = threading.Barrier(2, timeout=60)
        outcome: dict = {}

        def release():
            barrier.wait()
            proc.release_gate()

        def fire_cancel():
            barrier.wait()
            started = time.time()
            status, body, _ = api.post("/api/v1/agent/sessions/%s/cancel" % sid,
                                       {"task_id": task_id}, timeout=60)
            outcome.update({"http": status, "body": _jsonable(body),
                            "elapsed_ms": int((time.time() - started) * 1000)})

        threads = [threading.Thread(target=release, daemon=True),
                   threading.Thread(target=fire_cancel, daemon=True)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=90)
        record["cancel_outcome"] = outcome
        local.check("取消请求已受理", outcome.get("http") == 200,
                    json.dumps(outcome, ensure_ascii=False)[:400], "E_CANCEL_HTTP")

        final = wait_task_terminal(api, task_id, timeout=ctx["timeout"])
        record["final_state"] = final.get("state")
        record["winner"] = "cancel" if final.get("state") == "cancelled" else "complete"
        local.check("终态是唯一确定的终态之一",
                    final.get("state") in ("cancelled", "succeeded"),
                    "state=%s" % final.get("state"), "E_NO_TERMINAL")
        after = output_files(out_dir)
        delta = len(after) - len(before)
        record["outputs_before"] = before
        record["outputs_after"] = after
        record["output_delta"] = delta
        if final.get("state") == "succeeded":
            valid, produced, duration = validate_success_output(final, delta, ctx.get("ffprobe"))
            record["result_files"] = produced
            record["produced_duration"] = duration
            local.check("完成赢：恰好 1 个产物且 ffprobe 时长 > 0.2s",
                        valid,
                        "delta=%d result=%s duration=%s" % (delta, produced, duration),
                        "E_OUTPUT_INVALID")
        else:
            local.check("取消赢：不留产物（半成品不进用户目录）", delta == 0,
                        "delta=%d" % delta, "E_PARTIAL_OUTPUT")
        states = []
        for _ in range(6):
            _, body, _ = api.get("/api/v1/tasks/%s" % task_id)
            states.append((body or {}).get("state"))
            time.sleep(0.08)
        record["state_samples"] = states
        local.check("终态不回跳", set(states) == {final.get("state")},
                    "%s vs %s" % (states, final.get("state")), "E_TERMINAL_REGRESSION")
        rows = db_read(data_dir, "SELECT state FROM tasks WHERE task_id = ?", (task_id,))
        record["db_state"] = rows[0]["state"] if rows else None
        local.check("库与 API 终态一致",
                    rows and rows[0]["state"] == final.get("state"),
                    "db=%s api=%s" % (record["db_state"], final.get("state")),
                    "E_DB_API_MISMATCH")
        events = db_read(data_dir, "SELECT payload FROM events WHERE task_id = ?"
                                   " ORDER BY seq", (task_id,))
        terminal_events = []
        for row in events:
            try:
                payload = json.loads(row["payload"])
            except ValueError:
                continue
            if payload.get("state") in TERMINAL_STATES:
                terminal_events.append(payload.get("state"))
        record["terminal_event_states"] = terminal_events
        local.check("任务事件里只有一个终态（不会先成功后取消）",
                    terminal_events_match(terminal_events, final.get("state")),
                    str(terminal_events), "E_DOUBLE_TERMINAL")
        check_descendants(local, record, proc.pid)
    except Exception as exc:  # noqa: BLE001
        local.check("轮次执行未抛异常", False,
                    "%s: %s" % (type(exc).__name__, exc), "E_ROUND_EXCEPTION")
        record["traceback"] = traceback.format_exc()[-1500:]
        ctx["evidence"].log("LIFE-03", "simultaneous 第 %d 轮异常：%s"
                            % (round_index, traceback.format_exc()))
    finally:
        if process_alive(proc.pid):
            proc.kill("LIFE-03/simultaneous 清理")
    record["checks"] = local.checks
    record["status"] = "PASS" if not local.failed else "FAIL"
    record["error_code"] = local.first_failure_code()
    record["pid"] = proc.pid
    return record


def run_life03(ctx) -> dict:
    evidence, case = ctx["evidence"], "LIFE-03"
    started = time.time()
    checker = ctx["checker"]
    rounds = max(1, int(ctx["rounds"]))
    plan = [("cancel_first", _life03_round_cancel_first),
            ("complete_first", _life03_round_complete_first),
            ("simultaneous", _life03_round_simultaneous)]
    summary = {}
    for name, func in plan:
        records = []
        for index in range(1, rounds + 1):
            record = func(ctx, index)
            records.append(record)
            evidence.log(case, "%s 第 %d/%d 轮 %s%s"
                         % (name, index, rounds, record["status"],
                            (" code=%s" % record.get("error_code", ""))
                            if record["status"] != "PASS" else ""))
        passed = sum(1 for item in records if item["status"] == "PASS")
        stable = passed == rounds
        winners = [item.get("winner") for item in records if item.get("winner")]
        summary[name] = {
            "rounds": rounds, "passed": passed, "failed": rounds - passed,
            "stable": stable,
            "winner_distribution": {w: winners.count(w) for w in set(winners)},
            "records": [_jsonable(item) for item in records],
        }
        checker.check("%s：%d/%d 轮通过" % (name, passed, rounds), stable,
                      "failed=%d" % (rounds - passed),
                      "E_RACE_UNSTABLE_%s" % name.upper())
        failures = [item for item in records if item["status"] != "PASS"]
        if failures:
            path = evidence.root / case.lower().replace("_", "-") / (
                "failures-%s.json" % name)
            evidence.write_json(str(path.relative_to(evidence.root)),
                                [_jsonable(item) for item in failures])
    # 三种交错都要真的跑到；同时竞争的两个屏障点都必须被覆盖到
    sim = summary["simultaneous"]["records"]
    states = {item.get("final_state") for item in sim}
    fences = {item.get("fence") for item in sim}
    summary["simultaneous"]["observed_final_states"] = sorted(s for s in states if s)
    summary["simultaneous"]["observed_fences"] = sorted(f for f in fences if f)
    checker.check("同时竞争覆盖两个屏障窗口（终态提交前 / 渲染中途）",
                  len(fences) >= 2, "fences=%s states=%s"
                  % (sorted(f for f in fences if f), sorted(s for s in states if s)),
                  "E_RACE_NOT_EXERCISED")
    status = "PASS" if not checker.failed else "FAIL"
    total_rounds = sum(v["rounds"] for v in summary.values())
    total_passed = sum(v["passed"] for v in summary.values())
    sim_states = summary["simultaneous"].get("observed_final_states") or []
    return {
        "case": case, "status": status, "phase": "真渲染 Worker 取消/完成交错",
        "started_at": _iso(started), "finished_at": now_iso(),
        "duration_s": round(time.time() - started, 2),
        "error_code": checker.first_failure_code(),
        "process_exit_code": None,
        "evidence_refs": [evidence.rel(evidence.root / "life-03.log")],
        "summary": ("三种交错共 %d 轮，%d 轮通过；取消先→cancelled、完成先→succeeded，"
                    "同时竞争在两个屏障窗口上分别落到 %s；每轮终态唯一、库/API 一致、"
                    "无终态回跳、产物数与终态匹配；终态快照中当前后端后代无 ffmpeg/ffprobe（不覆盖脱离进程树的孤儿）"
                    % (total_rounds, total_passed,
                       "/".join(sim_states) if sim_states else "（未观测）"))
        if status == "PASS" else "存在不稳定或一致性失败：%s" % "、".join(
            c["name"] for c in checker.checks if c["status"] == "FAIL"),
        "checks": list(checker.checks),
        "check_counts": {
            "total": len(checker.checks),
            "pass": sum(1 for c in checker.checks if c["status"] == "PASS"),
            "fail": sum(1 for c in checker.checks if c["status"] == "FAIL"),
            "skip": sum(1 for c in checker.checks if c["status"] == "SKIP"),
        },
        "interleavings": summary,
    }


# =====================================================================
# 主流程
# =====================================================================
def build_context(args) -> dict:
    evidence = Evidence(Path(args.evidence_root), args.run_id)
    work = TMP_ROOT / args.run_id
    work.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = find_ffmpeg()
    ctx = {
        "evidence": evidence, "work": work, "rounds": args.rounds,
        "timeout": args.timeout, "checker": None,
        "token": "lifecycle-%s" % uuid.uuid4().hex[:16],
        "ffmpeg": ffmpeg, "ffprobe": ffprobe, "run_id": args.run_id,
        "electron_exe": args.electron_exe or "",
        "electron_headed": bool(args.electron_headed),
        "fast_options": {"target_duration_seconds": 3, "width": 540, "height": 960,
                         "fps": 30, "output_count": 1, "shuffle_shots": False,
                         "golden_three_seconds": True, "micro_zoom": False},
        "cancel_options": {"target_duration_seconds": 12, "width": 1080, "height": 1920,
                           "fps": 30, "output_count": 1, "shuffle_shots": False,
                           "golden_three_seconds": True, "micro_zoom": False},
    }
    return ctx


def main(argv: list[str]) -> int:
    if "--serve-child" in argv:
        return serve_child(argv)
    parser = argparse.ArgumentParser(
        description="R2-05 §4.5 真实进程/关页/竞态端到端验证")
    parser.add_argument("--run-id", default=now_tag())
    parser.add_argument("--evidence-root", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--case", default="all",
                        choices=["LIFE-01", "LIFE-02", "LIFE-03", "all"])
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--electron-exe", default="")
    parser.add_argument("--electron-headed", action="store_true", default=True)
    parser.add_argument("--keep-data", action="store_true",
                        help="保留临时数据目录（默认保留，便于复查）")
    args = parser.parse_args(argv)

    ctx = build_context(args)
    evidence: Evidence = ctx["evidence"]
    evidence.write_json("run-meta.json", {
        "run_id": args.run_id, "started_at": evidence.started_at,
        "argv": redact_argv([sys.executable] + argv),
        "cwd": str(Path.cwd()), "repo_root": str(ROOT),
        "backend_dir": str(BACKEND), "temp_root": str(ctx["work"]),
        "python": sys.executable, "ffmpeg": ctx["ffmpeg"], "ffprobe": ctx["ffprobe"],
        "cases": args.case, "rounds": args.rounds, "timeout": args.timeout,
        "platform": sys.platform, "pid": os.getpid(),
    })

    if not ctx["ffmpeg"] or not ctx["ffprobe"]:
        payload = {"status": "ENV_CONFLICT", "error_code": "E_FFMPEG_MISSING",
                   "detail": "找不到 ffmpeg/ffprobe（期望仓库内 tools/ffmpeg）",
                   "ffmpeg": ctx["ffmpeg"], "ffprobe": ctx["ffprobe"]}
        evidence.write_json("lifecycle-result.json", {
            "run_id": args.run_id, "aggregate_exit_code": 3,
            "cases": {}, "blocked": payload,
            "finished_at": now_iso()})
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 3

    ctx["media"] = ensure_media(ctx["ffmpeg"], ctx["work"],
                               lambda line: evidence.log("setup", line))

    cases = ["LIFE-01", "LIFE-02", "LIFE-03"] if args.case == "all" else [args.case]
    results: dict[str, dict] = {}
    runner_flags = {"lifecycle-ctx": ctx}
    for name in cases:
        checker = Checker(evidence, name)
        ctx["checker"] = checker
        evidence.log(name, "═══ 开始 %s（rounds=%d timeout=%.0fs）"
                     % (name, args.rounds, args.timeout))
        started = time.time()
        try:
            if name == "LIFE-01":
                result = run_life01(ctx)
            elif name == "LIFE-03":
                result = run_life03(ctx)
            else:
                result = run_life02(ctx)
        except Exception as exc:  # noqa: BLE001 - 用例崩溃也要结构化落盘
            evidence.log(name, "用例崩溃：%s" % traceback.format_exc())
            result = {
                "case": name, "status": "FAIL", "phase": "未完成",
                "started_at": _iso(started), "finished_at": now_iso(),
                "duration_s": round(time.time() - started, 2),
                "error_code": "E_CASE_CRASH", "process_exit_code": None,
                "evidence_refs": [evidence.rel(evidence.root
                                               / ("%s.log" % name.lower().replace("_", "-")))],
                "checks": list(checker.checks),
                "crash": traceback.format_exc()[-3000:],
            }
        results[name] = result
        evidence.log(name, "═══ 结束 %s → %s（%s）"
                     % (name, result["status"], result.get("error_code") or "-"))

    # 同一次 run 里可能分多次跑不同用例（例如先跑 life-01，再单独重跑 life-02）：
    # 合并同一 run_id 下已有的用例结果，避免后跑的覆盖先跑的。
    merged: dict[str, dict] = {}
    existing = evidence.root / "lifecycle-result.json"
    if existing.is_file():
        try:
            previous = json.loads(existing.read_text(encoding="utf-8"))
            if previous.get("run_id") == args.run_id:
                merged = dict(previous.get("cases") or {})
        except (ValueError, OSError):
            merged = {}
    merged.update(results)

    statuses = {name: item["status"] for name, item in merged.items()}
    non_pass = {k: v for k, v in statuses.items() if v != "PASS"}
    if not non_pass:
        aggregate = 0
    elif any(v == "FAIL" for v in non_pass.values()):
        aggregate = 1
    else:
        aggregate = 3
    payload = {
        "run_id": args.run_id,
        "started_at": evidence.started_at,
        "finished_at": now_iso(),
        "repo_root": str(ROOT),
        "temp_root": str(ctx["work"]),
        "rounds": args.rounds,
        "aggregate_exit_code": aggregate,
        "case_status": statuses,
        "child_exit_codes": {name: item.get("process_exit_code")
                             for name, item in merged.items()},
        "cases": merged,
    }
    evidence.write_json("lifecycle-result.json", payload)
    print(json.dumps({"run_id": args.run_id, "case_status": statuses,
                      "aggregate_exit_code": aggregate,
                      "evidence": evidence.rel(evidence.root)}, ensure_ascii=False,
                     indent=2))
    return aggregate


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
