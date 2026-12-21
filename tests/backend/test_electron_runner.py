# -*- coding: utf-8 -*-
"""P1：私有控制协议 / worker / guardian 的真实子进程测试。

原则：控制协议的超时、EOF、Job 回收、强杀都必须真起隔离子进程，
不用 mock Popen 冒充通过。Windows 专属项在非 Windows 上跳过。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
for extra in (DESKTOP, ROOT / "backend"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import electron_protocol as proto  # noqa: E402
from electron_protocol import (  # noqa: E402
    E_AUTH, E_PROTOCOL, E_STATE, E_TIMEOUT, E_UNKNOWN_OP, MAX_LINE_BYTES,
    OP_APP_INFO, OP_INIT, OP_START, OP_STOP, STATE_INITIALIZED, STATE_NEW,
    STATE_READY, LineReader, LineWriter, ProtocolError, RequestTracker,
    StateMachine, decode_request, encode,
)
from jiuri.version import APP_VERSION, BUILD_ID  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "nt", reason="guardian/Job 是 Windows 专属")

PY = sys.executable
GUARDIAN = DESKTOP / "electron_guardian.py"
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- 基础设施
class JsonlProc:
    """带超时读行的子进程包装；stdout 只按 JSONL 解析。"""

    def __init__(self, args: list[str], env: dict | None = None, cwd: Path | None = None):
        merged = dict(os.environ)
        merged.update(env or {})
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(cwd or ROOT), env=merged, shell=False,
            creationflags=CREATE_NO_WINDOW)
        self._out: queue.Queue = queue.Queue()
        self._err: list[str] = []
        self._raw: list[bytes] = []
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self) -> None:
        for raw in iter(self.proc.stdout.readline, b""):
            self._raw.append(raw)
            self._out.put(raw)

    def _pump_err(self) -> None:
        for raw in iter(self.proc.stderr.readline, b""):
            self._err.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, message: dict) -> None:
        self.proc.stdin.write(encode(message))
        self.proc.stdin.flush()

    def send_raw(self, data: bytes) -> None:
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def next_message(self, timeout: float = 10.0) -> dict:
        raw = self._out.get(timeout=timeout)
        return proto.decode_line(raw.rstrip(b"\r\n"))

    def wait_for(self, predicate, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.next_message(timeout=max(0.05, deadline - time.monotonic()))
            if predicate(message):
                return message
        raise AssertionError("等待消息超时")

    def stderr_text(self) -> str:
        return "\n".join(self._err)

    def wait_exit(self, timeout: float = 20.0) -> int:
        return self.proc.wait(timeout=timeout)

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def _guardian(tmp_path: Path, parent_pid: int | None = None,
              env: dict | None = None, legacy: bool = False) -> JsonlProc:
    args = [PY, str(GUARDIAN), "--parent-pid", str(parent_pid or os.getpid()),
            "--data-dir", str(tmp_path / "data")]
    if not legacy:
        args.append("--no-legacy")
    return JsonlProc(args, env=env)


def _init_args(tmp_path: Path, shell_gate: bool = False) -> dict:
    return {
        "secret": "s" * 48,
        "bootstrapSecret": "b" * 48,
        "dataDir": str(tmp_path / "data"),
        "shellGate": shell_gate,
        "legacyEnabled": False,
    }


def _init(proc: JsonlProc, tmp_path: Path, request_id: str = "i1",
          shell_gate: bool = False) -> dict:
    proc.send({"protocol": 1, "id": request_id, "op": OP_INIT,
               "args": _init_args(tmp_path, shell_gate)})
    return proc.wait_for(lambda m: m.get("id") == request_id, timeout=20)


def _ready(proc: JsonlProc, timeout: float = 40.0) -> dict:
    return proc.wait_for(lambda m: m.get("event") == "READY", timeout=timeout)


def _request(proc: JsonlProc, request_id: str, op: str, args: dict | None = None) -> dict:
    proc.send({"protocol": 1, "id": request_id, "op": op, "args": args or {}})
    return proc.wait_for(lambda m: m.get("id") == request_id, timeout=30)


def _health(base_url: str, token: str) -> tuple[int, dict]:
    req = urllib.request.Request(base_url + "/api/v1/health")
    req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
    except ImportError:  # pragma: no cover - psutil 是测试依赖
        return False
    try:
        return psutil.Process(pid).is_running()
    except Exception:
        return False


def _wait_pid_gone(pid: int, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid)


def _children(pid: int) -> list[int]:
    """业务子进程；conhost.exe 是 Windows 控制台宿主，不算业务进程。"""
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return []
    try:
        out = []
        for child in psutil.Process(pid).children(recursive=True):
            try:
                if child.name().lower() == "conhost.exe":
                    continue
            except Exception:
                continue
            out.append(child.pid)
        return out
    except Exception:
        return []


def _listening(pid: int) -> list:
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return []
    try:
        return [c for c in psutil.Process(pid).net_connections(kind="tcp")
                if c.status == "LISTEN"]
    except Exception:
        return []


# ---------------------------------------------------------------- 纯协议单元
def test_decode_rejects_broken_json_and_oversize():
    with pytest.raises(ProtocolError) as exc:
        decode_request(b"{not json")
    assert exc.value.code == E_PROTOCOL
    with pytest.raises(ProtocolError) as exc:
        decode_request(b"x" * (MAX_LINE_BYTES + 10))
    assert exc.value.code == E_PROTOCOL
    with pytest.raises(ProtocolError) as exc:
        decode_request(b'{"protocol":1,"id":"a","op":"NOPE","args":{}}')
    assert exc.value.code == E_UNKNOWN_OP
    with pytest.raises(ProtocolError) as exc:
        decode_request(b'{"protocol":2,"id":"a","op":"STOP","args":{}}')
    assert exc.value.code == E_PROTOCOL


def test_state_machine_blocks_out_of_order_ops():
    machine = StateMachine()
    assert machine.state == STATE_NEW
    machine.check(OP_INIT)
    with pytest.raises(ProtocolError) as exc:
        machine.check(OP_START)
    assert exc.value.code == E_STATE
    machine.to(STATE_INITIALIZED)
    machine.check(OP_START)
    machine.to(STATE_READY)
    machine.check(OP_APP_INFO)
    with pytest.raises(ProtocolError):
        machine.check(OP_INIT)


def test_request_tracker_drops_late_and_duplicate_ids():
    tracker = RequestTracker()
    box = tracker.register("a")
    with pytest.raises(ProtocolError):
        tracker.register("a")
    assert tracker.deliver({"id": "a", "ok": True}) is True
    assert tracker.deliver({"id": "a", "ok": True}) is False  # 晚到回应不得复用
    assert tracker.deliver({"id": "ghost", "ok": True}) is False
    assert box.get_nowait()["id"] == "a"
    tracker.register("b")
    assert tracker.fail_all(ProtocolError(E_TIMEOUT, "超时")) == ["b"]


def test_line_reader_enforces_limit():
    import io
    reader = LineReader(io.BytesIO(b"x" * (MAX_LINE_BYTES + 5)))
    with pytest.raises(ProtocolError) as exc:
        reader.read_line()
    assert exc.value.code == E_PROTOCOL
    ok = LineReader(io.BytesIO(b'{"a":1}\n'))
    assert ok.read_line() == b'{"a":1}'
    assert ok.read_line() is None


def test_line_writer_rejects_oversize_payload():
    import io
    writer = LineWriter(io.BytesIO())
    with pytest.raises(ProtocolError):
        writer.write({"protocol": 1, "id": "x", "blob": "y" * (MAX_LINE_BYTES + 1)})


# ---------------------------------------------------------------- worker
def test_worker_has_no_children_or_listener_before_start(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--mode", "worker"])
    try:
        time.sleep(0.8)
        assert proc.proc.poll() is None
        assert _children(proc.proc.pid) == []
        assert _listening(proc.proc.pid) == []
        proc.send({"protocol": 1, "id": "i", "op": OP_INIT,
                   "args": _init_args(tmp_path)})
        response = proc.wait_for(lambda m: m.get("id") == "i", timeout=10)
        assert response["ok"] is True
        assert _children(proc.proc.pid) == []
        assert _listening(proc.proc.pid) == []
    finally:
        proc.close()


def test_worker_rejects_start_before_init(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--mode", "worker"])
    try:
        proc.send({"protocol": 1, "id": "s", "op": OP_START, "args": {},
                   "auth": "s" * 48})
        response = proc.wait_for(lambda m: m.get("id") == "s", timeout=10)
        assert response["ok"] is False
        assert response["error"]["code"] == E_STATE
    finally:
        proc.close()


def test_worker_handshake_timeout_without_init(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--mode", "worker"])
    try:
        started = time.monotonic()
        code = proc.wait_exit(timeout=12)
        assert code == 2
        assert time.monotonic() - started < 10
        assert _children(proc.proc.pid) == []
    finally:
        proc.close()


def test_worker_eof_before_start_exits_without_business(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--mode", "worker"])
    try:
        proc.send({"protocol": 1, "id": "i", "op": OP_INIT,
                   "args": _init_args(tmp_path)})
        assert proc.wait_for(lambda m: m.get("id") == "i", timeout=10)["ok"] is True
        proc.proc.stdin.close()
        assert proc.wait_exit(timeout=10) == 0
        assert _children(proc.proc.pid) == []
    finally:
        proc.close()


def test_worker_rejects_request_without_control_secret(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--mode", "worker"])
    try:
        proc.send({"protocol": 1, "id": "i", "op": OP_INIT,
                   "args": _init_args(tmp_path)})
        assert proc.wait_for(lambda m: m.get("id") == "i", timeout=10)["ok"] is True
        proc.send({"protocol": 1, "id": "s", "op": OP_START, "args": {},
                   "auth": "s" * 48})
        assert proc.wait_for(lambda m: m.get("id") == "s", timeout=10)["ok"] is True
        proc.wait_for(lambda m: m.get("event") == "READY", timeout=40)
        proc.send({"protocol": 1, "id": "x", "op": OP_APP_INFO, "args": {}})
        response = proc.wait_for(lambda m: m.get("id") == "x", timeout=10)
        assert response["ok"] is False
        assert response["error"]["code"] == E_AUTH
    finally:
        proc.close()


# ---------------------------------------------------------------- guardian
def test_guardian_rejects_missing_parent(tmp_path):
    proc = JsonlProc([PY, str(GUARDIAN), "--parent-pid", "999999",
                      "--data-dir", str(tmp_path / "data"), "--no-legacy"])
    try:
        message = proc.wait_for(lambda m: m.get("event") == "EXIT", timeout=10)
        assert message["ok"] is False
        assert message["error"]["code"] == "E_PARENT"
        assert proc.wait_exit(timeout=10) == 4
    finally:
        proc.close()


def test_guardian_job_assignment_failure_stops_everything(tmp_path):
    proc = _guardian(tmp_path, env={"JIURI_ELECTRON_TEST_FAIL_JOB": "1"})
    try:
        response = _init(proc, tmp_path)
        assert response["ok"] is False
        assert response["error"]["code"] == "E_JOB"
        assert proc.wait_exit(timeout=15) == 3
        assert _children(proc.proc.pid) == []
    finally:
        proc.close()


def test_guardian_ready_health_and_clean_stop(tmp_path):
    proc = _guardian(tmp_path)
    try:
        response = _init(proc, tmp_path)
        assert response["ok"] is True, response
        assert response["result"]["jobAssigned"] is True
        worker_pid = response["result"]["workerPid"]
        assert _pid_alive(worker_pid)

        ready = _ready(proc)
        assert ready["baseUrl"].startswith("http://127.0.0.1:")
        # 版本断言从单源取，不在测试里写第二份版本字面量
        assert ready["appVersion"] == APP_VERSION
        assert ready["buildId"] == BUILD_ID
        assert ready["legacy"]["state"] == "disabled"
        status, health = _health(ready["baseUrl"], ready["sessionToken"])
        assert status == 200
        assert health["app"]["version"] == APP_VERSION

        # 无 Bearer 必须 401
        req = urllib.request.Request(ready["baseUrl"] + "/api/v1/health")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 401

        stop = _request(proc, "stop-1", OP_STOP)
        assert stop["ok"] is True
        exit_message = proc.wait_for(lambda m: m.get("event") == "EXIT", timeout=25)
        assert exit_message["ok"] is True
        assert proc.wait_exit(timeout=25) == 0
        assert _wait_pid_gone(worker_pid, timeout=6)

        # 端口释放：能重新绑定同一端口
        port = int(ready["baseUrl"].rsplit(":", 1)[1])
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    finally:
        proc.close()


def test_guardian_protocol_errors_are_explicit(tmp_path):
    proc = _guardian(tmp_path)
    try:
        assert _init(proc, tmp_path)["ok"] is True
        _ready(proc)

        proc.send({"protocol": 1, "id": "u1", "op": "DROP_TABLE", "args": {}})
        unknown = proc.wait_for(lambda m: m.get("id") == "u1", timeout=10)
        assert unknown["ok"] is False
        assert unknown["error"]["code"] == E_UNKNOWN_OP

        proc.send_raw(b"{broken\n")
        broken = proc.wait_for(lambda m: m.get("id") == "unknown", timeout=10)
        assert broken["ok"] is False
        assert broken["error"]["code"] == E_PROTOCOL

        proc.send_raw(b"y" * (MAX_LINE_BYTES + 100) + b"\n")
        oversize = proc.wait_for(lambda m: m.get("id") == "unknown", timeout=10)
        assert oversize["ok"] is False
        assert oversize["error"]["code"] == E_PROTOCOL

        duplicate = _init(proc, tmp_path, request_id="i2")
        assert duplicate["ok"] is False
        assert duplicate["error"]["code"] == E_STATE

        info = _request(proc, "a1", OP_APP_INFO)
        assert info["ok"] is True
        assert info["result"]["pid"] > 0
        assert "sessionToken" not in info["result"]
    finally:
        proc.close()


def test_guardian_stdout_is_protocol_only(tmp_path):
    proc = _guardian(tmp_path)
    try:
        _init(proc, tmp_path)
        _ready(proc)
        _request(proc, "a1", OP_APP_INFO)
        _request(proc, "stop", OP_STOP)
        proc.wait_for(lambda m: m.get("event") == "EXIT", timeout=25)
        proc.wait_exit(timeout=25)
        assert proc._raw, "没有收到任何协议行"
        for raw in proc._raw:
            message = json.loads(raw.decode("utf-8"))
            assert message["protocol"] == 1
    finally:
        proc.close()


def test_guardian_concurrent_requests_keep_ids(tmp_path):
    proc = _guardian(tmp_path)
    try:
        _init(proc, tmp_path)
        _ready(proc)
        for index in range(24):
            proc.send({"protocol": 1, "id": "c%02d" % index, "op": OP_APP_INFO,
                       "args": {}})
        seen = set()
        deadline = time.monotonic() + 30
        while len(seen) < 24 and time.monotonic() < deadline:
            message = proc.next_message(timeout=5)
            if message.get("id", "").startswith("c"):
                assert message["ok"] is True
                seen.add(message["id"])
        assert len(seen) == 24
    finally:
        proc.close()


def test_guardian_parent_exit_kills_worker_and_job(tmp_path):
    fake_parent = subprocess.Popen([PY, "-c", "import time; time.sleep(120)"],
                                   creationflags=CREATE_NO_WINDOW)
    proc = _guardian(tmp_path, parent_pid=fake_parent.pid)
    try:
        assert _init(proc, tmp_path)["ok"] is True
        ready = _ready(proc)
        worker_pid = int(ready["pid"])
        assert _pid_alive(worker_pid)
        fake_parent.kill()
        fake_parent.wait(timeout=10)
        assert proc.wait_exit(timeout=10) == 0
        assert _wait_pid_gone(worker_pid, timeout=6)
    finally:
        proc.close()
        try:
            fake_parent.kill()
        except OSError:
            pass


def test_guardian_killed_by_os_reaps_worker(tmp_path):
    proc = _guardian(tmp_path)
    worker_pid = 0
    try:
        assert _init(proc, tmp_path)["ok"] is True
        ready = _ready(proc)
        worker_pid = int(ready["pid"])
        assert _pid_alive(worker_pid)
        proc.proc.kill()
        proc.proc.wait(timeout=10)
        assert _wait_pid_gone(worker_pid, timeout=8)
    finally:
        proc.close()


def test_guardian_detects_parent_exit_while_worker_suspended(tmp_path):
    psutil = pytest.importorskip("psutil")
    fake_parent = subprocess.Popen([PY, "-c", "import time; time.sleep(120)"],
                                   creationflags=CREATE_NO_WINDOW)
    proc = _guardian(tmp_path, parent_pid=fake_parent.pid)
    try:
        assert _init(proc, tmp_path)["ok"] is True
        ready = _ready(proc)
        worker_pid = int(ready["pid"])
        psutil.Process(worker_pid).suspend()
        fake_parent.kill()
        fake_parent.wait(timeout=10)
        assert proc.wait_exit(timeout=10) == 0
        assert _wait_pid_gone(worker_pid, timeout=8)
    finally:
        proc.close()
        try:
            fake_parent.kill()
        except OSError:
            pass


def test_guardian_worker_crash_reports_exit(tmp_path):
    proc = _guardian(tmp_path)
    try:
        assert _init(proc, tmp_path)["ok"] is True
        ready = _ready(proc)
        worker_pid = int(ready["pid"])
        import psutil
        psutil.Process(worker_pid).kill()
        message = proc.wait_for(lambda m: m.get("event") == "EXIT", timeout=15)
        assert message["ok"] is False
        assert message["error"]["code"] == "E_EXIT"
        assert proc.wait_exit(timeout=15) == 0
    finally:
        proc.close()


def test_guardian_stop_after_stop_is_rejected(tmp_path):
    proc = _guardian(tmp_path)
    try:
        assert _init(proc, tmp_path)["ok"] is True
        _ready(proc)
        proc.send({"protocol": 1, "id": "s1", "op": OP_STOP, "args": {}})
        proc.send({"protocol": 1, "id": "s2", "op": OP_APP_INFO, "args": {}})
        seen: dict[str, dict] = {}
        deadline = time.monotonic() + 25
        while len(seen) < 2 and time.monotonic() < deadline:
            message = proc.next_message(timeout=5)
            if message.get("id") in ("s1", "s2"):
                seen[message["id"]] = message
        assert seen["s1"]["ok"] is True
        assert seen["s2"]["ok"] is False
        assert seen["s2"]["error"]["code"] in (E_STATE, "E_STOPPING", "E_EOF")
        proc.wait_for(lambda m: m.get("event") == "EXIT", timeout=25)
        assert proc.wait_exit(timeout=25) == 0
    finally:
        proc.close()


def test_restart_single_flight_lock(tmp_path):
    from backend_runner import BackendRunner
    runner = BackendRunner(data_dir=str(tmp_path / "data"), legacy_enabled=False)
    assert runner._restart_lock.acquire(blocking=False)
    try:
        with pytest.raises(ProtocolError) as exc:
            runner.legacy_restart()
        assert exc.value.code == E_STATE
    finally:
        runner._restart_lock.release()
