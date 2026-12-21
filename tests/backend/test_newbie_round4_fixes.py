# -*- coding: utf-8 -*-
"""第 3 轮验收遗留问题（第 4 轮修复）回归。

* M3：直连服务商拉模型列表必须带 User-Agent，否则 initapi 这类中转站 403。
* 渲染进度在源头节流：ffmpeg 每个 tick 不再各发一条同文事件。
* 条数解析两个函数共用一份正则，行为不变。
* 数据库关闭后，出片结果监视线程静默退出，不再往已关闭的库里写。
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri import legacy_ai
from jiuri.agent_session_service import _parse_count, _parse_verb_count
from jiuri.engine import mix


# ---------------------------------------------------------------- M3：User-Agent
class _Resp:
    def __init__(self, body: dict):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_models_probe_sends_user_agent(monkeypatch):
    seen: dict = {}

    def fake_urlopen(request, timeout=0):
        seen["ua"] = request.get_header("User-agent")
        seen["auth"] = request.get_header("Authorization")
        return _Resp({"data": [{"id": "deepseek-v4-flash"}, {"id": "deepseek-v4-pro"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    router = legacy_ai.create_ai_router(SimpleNamespace(legacy=None))
    probe = next(r.endpoint for r in router.routes if r.path.endswith("/ai/models/probe"))
    out = probe({"base_url": "https://api.initapi.ai/v1/", "api_key": "sk-test"})
    assert out == {"models": ["deepseek-v4-flash", "deepseek-v4-pro"], "error": None}
    assert seen["ua"] and "Python-urllib" not in seen["ua"]
    assert seen["auth"] == "Bearer sk-test"


# ---------------------------------------------------------------- 条数解析
@pytest.mark.parametrize("text,count", [
    ("复刻一条，再混剪出 2 条", 2),
    ("做两条竖屏", 2),
    ("2 条 20 秒的视频", 2),
    ("把第二条的配音换成男声", None),
    ("混剪出 30 条", None),      # 动词后的数超限：不退回到裸数字
])
def test_parse_count_shares_verb_regex(text, count):
    assert _parse_count(text) == count


def test_parse_verb_count_only_after_verb():
    assert _parse_verb_count("2 条 20 秒的视频") is None
    assert _parse_verb_count("混剪出 2 条") == 2


# ---------------------------------------------------------------- 渲染进度节流
def test_render_progress_throttled_at_source(monkeypatch, tmp_path: Path):
    def fake_render_segment(ctx, src, out, start, duration, *a, on_progress=None, **k):
        for i in range(500):               # 模拟 ffmpeg 一段 500 个 tick
            on_progress(i / 500)
        out.write_bytes(b"x" * 2048)
        return out

    monkeypatch.setattr(mix, "render_segment", fake_render_segment)
    monkeypatch.setattr(mix, "concat_segments", lambda *a, **k: None)
    info = SimpleNamespace(duration=6.0, width=720, height=1280, fps=30.0, size_bytes=4096)
    ctx = SimpleNamespace(
        check_cancel=lambda: None, log=lambda *_: None,
        assets=SimpleNamespace(require=lambda _id: {"name": "a.mp4", "path": "a.mp4", "has_audio": False}),
        runner=SimpleNamespace(verify_video=lambda *a, **k: info),
    )
    events: list[tuple[float, str]] = []
    plan = [{"asset_id": "a", "start": 0.0, "duration": 3.0}] * 2
    mix.render_plan(ctx, plan, {"width": 720, "height": 1280, "fps": 30}, tmp_path,
                    tmp_path / "out.mp4", on_progress=lambda f, m: events.append((f, m)))
    rendering = [e for e in events if "渲染中" in e[1]]
    # 2 段 × 500 tick = 1000 次回调；按 2% 节流后只剩几十条
    assert 0 < len(rendering) <= 60
    fractions = [f for f, _ in rendering]
    assert fractions == sorted(fractions)
    assert events[-1][0] == 1.0


# ---------------------------------------------------------------- 关库后不再写
def test_watch_loop_exits_quietly_after_db_closed():
    from jiuri.agent_session_service import AgentSessionService

    calls: list[str] = []
    service = AgentSessionService.__new__(AgentSessionService)
    import threading
    service._lock = threading.RLock()
    service._watching = {"T1": "S1"}
    service.db = SimpleNamespace(closed=True)
    service.ctx = SimpleNamespace(manager=SimpleNamespace(
        snapshot=lambda _t: calls.append("snapshot") or {"state": "succeeded"}))
    service._report_task_result = lambda *a: calls.append("report")
    service._watch_loop("S1", "T1", "render")
    assert calls == []
    assert service.watching_tasks("S1") == []


def test_db_close_marks_closed(tmp_path: Path):
    from jiuri.db import Database

    db = Database(tmp_path / "t.db")
    assert db.closed is False
    db.close()
    assert db.closed is True
