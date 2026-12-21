import hashlib
import json
from pathlib import Path

import pytest

from agent_harness import new_session, tool
from jiuri.agent_tool_policy import discover_group, select_tools
from jiuri.agent_tool_registry import CAP_READ, TOOLS, decision_schema
from jiuri.engine.ffmpeg import EngineError, FFmpegRunner
from tests.backend.conftest import make_clip


@pytest.fixture
def video_session(service, api, tmp_path):
    source = make_clip(tmp_path / "视频理解 素材" / "测试.mp4", 2, "320x256", audio=False)
    asset = api.import_assets([str(source)])["assets"][0]
    sid = new_session(api, material_root=str(source.parent))
    sessions = service.ctx.agent_sessions
    sessions._store_manifest(sid, {"files": [asset]})
    return sessions, sid, asset, source


def ledger(sessions, sid):
    tables = ("tasks", "agent_submission_intents", "agent_session_confirmations", "agent_session_plans")
    return {table: [dict(row) for row in sessions.db.query(f"SELECT * FROM {table}")]
            for table in tables} | {"manifest": sessions.manifest(sid)}


def test_inspect_video_real_frames_reuse_cache_and_preserve_state(video_session, api, monkeypatch):
    sessions, sid, asset, source = video_session
    before = ledger(sessions, sid)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    def unexpected(*args, **kwargs):
        pytest.fail("视频理解不应调用生成、分析或任务提交服务")

    monkeypatch.setattr(sessions.ctx.manager, "create", unexpected)
    monkeypatch.setattr(sessions.ctx.analysis, "submit", unexpected, raising=False)
    status, body, _ = tool(api, sid, "inspect_video", {"asset_id": asset["asset_id"], "frame_times": [0.5, 0.5, 1]})
    assert status == 200 and body["ok"], body
    result = body["result"]
    assert result["state"] == "succeeded"
    assert result["asset"]["duration"] == asset["duration"]
    assert result["asset"]["width"] == 320
    assert result["shots"][0]["start"] == 0
    assert result["shots"][-1]["end"] == asset["duration"]
    assert [frame["seconds"] for frame in result["frames"]] == [0.5, 1]
    assert "path" not in json.dumps(result)
    assert result["method"] == "interval" and result["note"]
    for frame in result["frames"]:
        status, image, _ = api.get(frame["preview_url"], token="")
        assert status == 200 and image.startswith(b"\xff\xd8")
        assert api.get(frame["preview_url"].split("?")[0], token="")[0] == 401
        status, cached, _ = api.post(f"/api/v1/assets/{asset['asset_id']}/frame", {"seconds": frame["seconds"]})
        assert status == 200
        assert cached["preview_url"].split("?")[0] == frame["preview_url"].split("?")[0]
        assert Path(cached["path"]).read_bytes() == image
    assert ledger(sessions, sid) == before
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash


def test_scope_is_checked_before_global_asset_access(video_session, api, monkeypatch):
    sessions, sid, asset, _ = video_session
    other = new_session(api)

    def unexpected(*args):
        pytest.fail("跨会话请求不得读取全局素材或执行FFmpeg")

    monkeypatch.setattr(sessions.ctx.assets, "require", unexpected)
    for asset_id in (asset["asset_id"], "asset_missing"):
        result = sessions.call_tool(other, "inspect_video", {"asset_id": asset_id})
        assert not result["ok"] and result["result"]["code"] == "E_ASSET_SCOPE"


@pytest.mark.parametrize("args", [
    {"asset_id": 4}, {"asset_id": " "},
    {"max_shots": 0}, {"max_shots": 13}, {"max_shots": True}, {"max_shots": 1.5},
    {"frame_times": None}, {"frame_times": "0.5"}, {"frame_times": [0] * 13},
    {"frame_times": [-1]}, {"frame_times": [2]}, {"frame_times": [1.9999]},
    {"frame_times": [True]}, {"frame_times": ["0.5"]},
    {"frame_times": [float("nan")]}, {"frame_times": [float("inf")]},
])
def test_invalid_arguments_do_not_run_ffmpeg(video_session, monkeypatch, args):
    sessions, sid, asset, _ = video_session

    def unexpected(*args, **kwargs):
        pytest.fail("非法参数不得执行FFmpeg")

    monkeypatch.setattr(FFmpegRunner, "capture", unexpected)
    monkeypatch.setattr(FFmpegRunner, "run", unexpected)
    result = sessions.call_tool(sid, "inspect_video", {"asset_id": asset["asset_id"], **args})
    assert not result["ok"] and result["result"]["code"] == "E_TOOL_ARGS"


def test_default_frames_and_shot_limit(video_session, monkeypatch):
    from jiuri.engine import shots

    sessions, sid, asset, _ = video_session
    monkeypatch.setattr(shots, "detect_cut_times", lambda *args: [0.5])
    monkeypatch.setattr(shots, "detect_shots", lambda *args: {
        "method": "scene", "shots": [{"start": 0, "end": 1}, {"start": 1, "end": 2}]})
    result = sessions.call_tool(sid, "inspect_video", {"asset_id": asset["asset_id"], "max_shots": 1})["result"]
    assert result["shots"] == [{"start": 0, "end": 1}]
    assert result["total_shots"] == 2 and result["shots_truncated"]
    assert [frame["seconds"] for frame in result["frames"]] == [0.5]


def test_frame_failure_preserves_timeline_and_explains_partial_result(video_session, monkeypatch):
    sessions, sid, asset, _ = video_session

    def fail(*args, **kwargs):
        raise EngineError("E_FFMPEG_FAILED", "抽帧失败")

    monkeypatch.setattr(FFmpegRunner, "run", fail)
    body = sessions.call_tool(sid, "inspect_video", {"asset_id": asset["asset_id"], "frame_times": [0.75]})
    assert body["ok"] and body["result"]["state"] == "partial"
    assert body["result"]["shots"] and not body["result"]["frames"]
    assert body["result"]["frame_errors"] == [{"seconds": 0.75, "code": "E_FFMPEG_FAILED", "message": "抽帧失败"}]


def test_missing_source_is_explained(video_session):
    sessions, sid, asset, source = video_session
    source.unlink()
    result = sessions.call_tool(sid, "inspect_video", {"asset_id": asset["asset_id"]})
    assert not result["ok"] and result["result"]["code"] == "E_ASSET_MISSING"
    assert result["result"]["message"]


def test_registry_schema_and_policy(video_session, api):
    sessions, sid, _, _ = video_session
    assert TOOLS["inspect_video"]["capability"] == CAP_READ
    assert TOOLS["inspect_video"]["read_only"]
    assert not TOOLS["inspect_video"]["requires_confirmation"]
    assert "inspect_video" in discover_group("materials")
    assert "inspect_video" in select_tools(sessions, sid, "看视频时间线")["tools"]
    empty = new_session(api)
    assert "inspect_video" not in select_tools(sessions, empty, "抽帧")["tools"]
    variants = decision_schema(["inspect_video"])["properties"]["tool_calls"]["items"]["anyOf"]
    schema = variants[0]["properties"]["args"]
    assert "asset_id" in schema["required"]
    assert schema["properties"]["frame_times"]["maxItems"] == 12
    assert TOOLS["analyze_reference"]["args"] == {
        "reference_asset_id": {"type": "string", "required": True, "desc": "用户指定参考片的素材ID"}}
