# -*- coding: utf-8 -*-
"""桌面启动链路集成：无界面自检（真实子进程、真实服务、真实健康检查）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop" / "main.py"


def _run_smoke(tmp_path: Path, extra: list[str] | None = None) -> tuple[int, dict]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "backend") + os.pathsep + str(ROOT / "desktop")
    env["JIURI_DATA_DIR"] = str(tmp_path / "data")
    cmd = [sys.executable, str(DESKTOP), "--smoke", "--data-dir", str(tmp_path / "data")]
    cmd += extra or []
    proc = subprocess.run(cmd, capture_output=True, timeout=180, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = (proc.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    payload = {}
    for line in reversed(out):
        line = line.strip()
        if line.startswith("{"):
            payload = json.loads(line)
            break
    return proc.returncode, payload


def test_desktop_smoke_reports_real_health(tmp_path):
    code, payload = _run_smoke(tmp_path)
    assert code == 0, payload
    assert payload["ok"] is True
    from jiuri.version import APP_VERSION as _V
    assert payload["version"] == _V
    assert payload["status"] in ("ok", "degraded")
    assert payload["ffmpeg"] is True
    assert payload["baseUrl"].startswith("http://127.0.0.1:")
    assert payload["frontend"]["mode"] in ("dist", "fallback")


def test_desktop_smoke_creates_user_dirs(tmp_path):
    code, _payload = _run_smoke(tmp_path)
    assert code == 0
    data = tmp_path / "data"
    assert (data / "tasks.db").is_file()
    assert (data / "logs").is_dir()
    assert (data / "logs" / "desktop.log").is_file()


@pytest.mark.skipif(not os.environ.get("JIURI_UI_TEST"),
                    reason="窗口冒烟需要交互式桌面会话；设 JIURI_UI_TEST=1 后运行")
def test_desktop_window_opens_and_closes(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "backend") + os.pathsep + str(ROOT / "desktop")
    proc = subprocess.run(
        [sys.executable, str(DESKTOP), "--smoke-window", "--data-dir", str(tmp_path / "data")],
        capture_output=True, timeout=180, env=env)
    assert proc.returncode == 0
    log = (tmp_path / "data" / "logs" / "desktop.log").read_text(encoding="utf-8")
    assert "[phase] shown enter" in log
    assert "[phase] loaded enter" in log
    assert "窗口已加载" in log
    assert "窗口已退出" in log


def test_watchdog_kills_hung_parent(tmp_path):
    """独立进程看门狗：父进程卡死且未写 loaded 标记时，必须杀掉它并以非零码退出。

    不依赖 GUI：用一个故意长眠的替身进程模拟「UI 线程卡死的主进程」。
    """
    import subprocess as sp
    import sys
    import time

    marker = tmp_path / "window-loaded.marker"
    sleeper = sp.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        started = time.time()
        proc = sp.run(
            [sys.executable, str(DESKTOP), "--watchdog-pid", str(sleeper.pid),
             "--watchdog-timeout", "2", "--watchdog-marker", str(marker)],
            capture_output=True, timeout=40)
        elapsed = time.time() - started
        assert proc.returncode == 3, f"看门狗应以 3 退出，实际 {proc.returncode}"
        assert elapsed < 30, f"看门狗超时未结束：{elapsed:.1f}s"
        sleeper.wait(timeout=10)
        assert sleeper.returncode is not None
        assert (tmp_path / "window-loaded.marker.timeout").is_file()
    finally:
        if sleeper.poll() is None:
            sleeper.kill()


def test_watchdog_exits_quietly_when_loaded(tmp_path):
    """窗口正常加载（标记已写）时，看门狗应立即退出 0，不误杀。"""
    import subprocess as sp
    import sys

    marker = tmp_path / "window-loaded.marker"
    marker.write_text("loaded", encoding="utf-8")
    sleeper = sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        proc = sp.run(
            [sys.executable, str(DESKTOP), "--watchdog-pid", str(sleeper.pid),
             "--watchdog-timeout", "20", "--watchdog-marker", str(marker)],
            capture_output=True, timeout=40)
        assert proc.returncode == 0
        assert sleeper.poll() is None, "已加载时不得杀进程"
    finally:
        sleeper.kill()

