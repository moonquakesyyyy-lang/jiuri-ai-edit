"""随包内置分析器（vendor/rea-video + vendor/rea-video-python）的解释器解析顺序。

背景：上游要 numpy / opencv / onnxruntime，绿色包必须自带解释器，不能指望用户装
Python。这些用例只锁**解析顺序**与**不需要环境变量也能找到**，不跑真分析
（真分析见 test_reference_analysis.py 里带 JIURI_REA_VIDEO_ROOT 的集成用例）。
"""
from __future__ import annotations

from pathlib import Path

from jiuri import paths as jiuri_paths
from jiuri.analysis import runner


def _fake_bundled_python(tmp_path: Path) -> Path:
    root = tmp_path / "vendor" / "rea-video-python"
    root.mkdir(parents=True)
    (root / "python.exe").write_bytes(b"")
    return root


def _fake_bundled_source(tmp_path: Path) -> Path:
    root = tmp_path / "vendor" / "rea-video"
    (root / "rea_video").mkdir(parents=True)
    (root / "rea_video" / "__init__.py").write_text("", encoding="utf-8")
    return root


def test_bundled_python_beats_path(monkeypatch, tmp_path):
    bundled = _fake_bundled_python(tmp_path)
    monkeypatch.setattr(jiuri_paths, "resource", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.delenv("JIURI_ANALYSIS_PYTHON", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: r"C:\fake\python.exe")

    assert runner.resolve_python() == str(bundled / "python.exe")


def test_explicit_python_beats_bundled(monkeypatch, tmp_path):
    _fake_bundled_python(tmp_path)
    monkeypatch.setattr(jiuri_paths, "resource", lambda *parts: tmp_path.joinpath(*parts))
    explicit = tmp_path / "custom" / "python.exe"
    explicit.parent.mkdir(parents=True)
    explicit.write_bytes(b"")
    monkeypatch.setenv("JIURI_ANALYSIS_PYTHON", str(explicit))

    assert runner.resolve_python() == str(explicit)


def test_without_bundled_falls_back_to_current(monkeypatch, tmp_path):
    monkeypatch.setattr(jiuri_paths, "resource", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.delenv("JIURI_ANALYSIS_PYTHON", raising=False)

    resolved = runner.resolve_python()
    assert resolved, "开发态必须给出一个解释器，而不是空串"


def test_bundled_source_root_needs_no_env(monkeypatch, tmp_path):
    vendor = _fake_bundled_source(tmp_path)
    monkeypatch.setattr(jiuri_paths, "resource", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.delenv("JIURI_REA_VIDEO_ROOT", raising=False)

    assert runner.default_source_root() == vendor


def test_env_source_root_beats_bundled(monkeypatch, tmp_path):
    _fake_bundled_source(tmp_path)
    monkeypatch.setattr(jiuri_paths, "resource", lambda *parts: tmp_path.joinpath(*parts))
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setenv("JIURI_REA_VIDEO_ROOT", str(outside))

    assert runner.default_source_root() == outside


def test_python_version_cuts_stdin(monkeypatch):
    """回归：能力探测用的子进程必须切断 stdin。

    冻结后的 backend 由 guardian 拉起，stdin 是 JSONL 协议管道；`capture_output=True`
    会把它继承给子进程，安装版里 `communicate()` 永远等不到 EOF，最后卡满超时，
    界面显示"分析器不可用"——而同一台机器上真分析跑得好好的。
    """
    captured = {}

    class _Out:
        returncode = 0
        stdout = b"3.12\n"

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        captured["args"] = args
        return _Out()

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    assert runner.python_version(r"C:\fake\python.exe") == (3, 12)
    assert captured["stdin"] is runner.subprocess.DEVNULL
    assert captured["timeout"] >= 60, "首次执行可能被杀毒软件拖慢，超时不能太短"


def test_python_version_timeout_reports_reason(monkeypatch):
    def boom(*args, **kwargs):
        raise runner.subprocess.TimeoutExpired(cmd="python", timeout=60)

    monkeypatch.setattr(runner.subprocess, "run", boom)

    assert runner.python_version(r"C:\fake\python.exe") is None
    assert "没有响应" in runner.last_python_error()


def test_probe_report_carries_python_error_field():
    """报告里要有解释器失败原因的位置，否则线上只能看到一句"用不了"。"""
    report = runner.probe_environment(None)
    assert "python_error" in report


def test_probe_dir_reuses_one_fixed_directory():
    """抽帧自检目录必须是固定的那一个，不能每次新建随机临时目录。

    安装版里 `/api/v1/analyses/capability` 挂死的调用栈就是
    `pick_ffmpeg → _probe_dir → _ascii_dir → mkdtemp`：在请求线程里新建随机临时目录，
    遇到临时目录不可写或被杀毒软件拦住的机器就长挂。固定目录能把这条路彻底拿掉。
    """
    first = runner._probe_dir()
    second = runner._probe_dir()

    assert first == second, "两次自检必须落在同一个目录"
    assert first.name == "jiuri_ffmpeg_probe"
    assert str(first).isascii()
    assert first.is_dir()


def test_bounded_gives_up_instead_of_hanging():
    """探测卡住时必须按上界返回 (False, 原因)，绝不能把接口拖住。"""
    import time as _time

    from jiuri.analysis import service as analysis_service

    started = _time.time()
    ok, detail = analysis_service._bounded(lambda: _time.sleep(5), 0.2, "jiuri-test-probe")
    elapsed = _time.time() - started

    assert ok is False
    assert "0 秒没有完成" in detail or "没有完成" in detail
    assert elapsed < 2.0, "上界必须真的生效（实际等了 %.1fs）" % elapsed


