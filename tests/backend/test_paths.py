# -*- coding: utf-8 -*-
"""路径与落盘位置：中文/空格、用户可写目录、日志与配置。"""
from __future__ import annotations

from pathlib import Path

from jiuri import paths
from tests.backend.conftest import mix_request


def test_chinese_space_output_path_is_preserved(api, imported, tmp_path):
    out_dir = tmp_path / "我的 输出 目录" / "第二层 子目录"
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], out_dir,
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    snap = api.wait(task["task_id"], timeout=120)
    assert snap["state"] == "succeeded", snap.get("error")
    out = Path(snap["result"]["output_files"][0])
    assert out.is_file()
    assert "我的 输出 目录" in str(out)
    assert out.name.endswith(".mp4")
    assert out.parent == out_dir


def test_user_data_lives_outside_install_dir(api, tmp_path, monkeypatch):
    data_dir = Path(paths.user_data_dir()).resolve()
    assert str(data_dir).startswith(str(tmp_path.resolve())), "测试数据目录必须隔离"
    api.put("/api/v1/settings", {"output_dir": str(tmp_path / "输出")})
    assert (data_dir / "config.json").is_file()
    assert (data_dir / "tasks.db").is_file()
    assert (data_dir / "logs").is_dir()


def test_task_log_file_written(api, imported, tmp_path):
    body = mix_request([imported["视频 一.mp4"]["asset_id"]], tmp_path / "log",
                       target_duration_seconds=2)
    _s, task, _h = api.create(body)
    api.wait(task["task_id"], timeout=120)
    log = Path(paths.logs_dir()) / f"{task['task_id']}.log"
    assert log.is_file()
    text = log.read_text(encoding="utf-8")
    assert "[ffmpeg]" in text
    assert "生成成功" in text or "片段" in text


def test_default_output_dir_is_user_writable():
    default = paths.default_output_dir()
    assert default.is_absolute()
    assert "九日AI剪辑输出" in str(default)
