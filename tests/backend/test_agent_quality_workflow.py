"""Agent 使用真实画质证据完成选片、编辑、预览与出片。"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from agent_harness import new_session, tool, wait_run
from jiuri.engine.asset_quality import ANALYZER_VERSION
from jiuri.engine.ffmpeg import FFmpegRunner
from tests.backend.conftest import make_clip


def test_agent_quality_is_scoped_cached_and_refreshed(service, api, tmp_path):
    source = make_clip(tmp_path / "素材" / "清晰.mp4", 2, "320x180", audio=False)
    other = make_clip(tmp_path / "另一个目录" / "片段.mp4", 2, "320x180", audio=False)
    foreign = api.import_assets([str(other)])["assets"][0]["asset_id"]
    sid = new_session(api, material_root=str(source.parent))
    assert api.get(f"/api/v1/agent/sessions/{sid}")[1]["active_run_id"] == ""
    status, scan, _ = tool(api, sid, "inspect_materials")
    assert status == 200, scan
    aid = scan["result"]["assets"][0]["asset_id"]
    status, denied, _ = tool(api, sid, "assess_material_quality", {"asset_ids": [foreign]})
    assert status == 422 and denied["detail"]["code"] == "E_QUALITY_ASSETS"
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    status, measured, _ = tool(api, sid, "assess_material_quality")
    assert status == 200, measured
    quality = measured["result"]["items"][0]
    assert quality["analyzer_version"] == ANALYZER_VERSION
    assert quality["cached"] is False and quality["brightness_analysis_available"] is True
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    cached = api.post("/api/v1/assets/quality", {"asset_ids": [aid]})[1]
    assert cached["analyzer_version"] == ANALYZER_VERSION
    assert cached["items"][0]["cached"] is True
    svc = service.ctx.agent_sessions
    context = svc._model_context(sid, "挑选清晰素材", "run_test")[1]
    assert context["materials"][0]["quality"]["sample_count"] > 0
    assert "path" not in context["materials"][0]
    with source.open("ab") as stream:
        stream.write(b"version-change")
    assert "quality" not in svc._model_context(sid, "继续", "run_test")[1]["materials"][0]
    assert api.post("/api/v1/assets/quality", {"asset_ids": [aid]})[1]["items"][0]["cached"] is False


def test_agent_model_uses_quality_then_edits_previews_and_exports(service, api, tmp_path, monkeypatch):
    folder = tmp_path / "素材 目录"
    sharp = make_clip(folder / "主体画面.mp4", 3, "320x180", pattern="testsrc2", audio=False)
    runner = FFmpegRunner()
    dark = folder / "黑场.mp4"
    runner.run(["-f", "lavfi", "-i", "color=c=black:size=320x180:rate=30",
                "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dark)])
    hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (sharp, dark)}
    sid = new_session(api, material_root=str(folder), output_dir=str(tmp_path / "导出"))
    svc = service.ctx.agent_sessions
    contexts = []

    class Gateway:
        def agent_status(self):
            return {"ready": True, "configured": True}

        def request(self, path, method="POST", body=None, **kwargs):
            assert path == "/api/ai/chat", path
            state = json.loads(body["system"].split("当前会话真实状态：", 1)[1])
            contexts.append(state)
            if len(contexts) == 1:
                reply = {"tool_calls": [{"tool": "assess_material_quality", "args": {}}]}
            elif len(contexts) == 2:
                measured = state["tool_feedback"][0]["result"]["items"]
                selected = min(measured, key=lambda item: item["black_frame_ratio"])
                reply = {"tool_calls": [{"tool": "propose_plan", "args": {
                    "mode": "shots", "options": {"target_duration_seconds": 2,
                                                  "width": 320, "height": 256, "fps": 15},
                    "shots": [{"asset_id": selected["asset_id"], "source_start_seconds": 0,
                               "source_end_seconds": 2}], "rationale": "根据抽样黑帧检测选择主体画面"}}]}
            else:
                reply = {"reply": "画质已检查，方案已生成。"}
            return {"reply": json.dumps(reply, ensure_ascii=False)}

    monkeypatch.setattr(svc, "_intent_gateway", lambda: Gateway())
    status, posted, _ = api.post(f"/api/v1/agent/sessions/{sid}/messages",
                                {"text": "选清晰的素材，避开黑场，生成2秒方案"})
    assert status == 200, posted
    events = wait_run(api, sid, run_id=posted["run_id"])
    assert not any(event["type"] == "run_failed" for event in events), events
    checked = [e["payload"] for e in events if e["type"] == "tool_result"
               and e["payload"].get("tool") == "assess_material_quality"]
    assert checked and checked[0]["ok"] is True
    assert len(contexts) == 3
    plan = svc.current_plan(sid)
    assert plan["shots"][0]["asset_name"] == sharp.name, plan
    assert plan["generated_by"] == "model"
    status, changed, _ = tool(api, sid, "edit_shots", {"base_plan_revision": plan["revision"],
        "operations": [{"op": "retime", "shot_index": 0,
                        "source_start_seconds": 0.5, "source_end_seconds": 2.5}]})
    assert status == 200, changed
    assert changed["result"]["plan"]["revision"] == plan["revision"] + 1
    status, preview, _ = tool(api, sid, "render_preview", {"seconds": 1, "explicit": True})
    assert status == 200, preview
    preview_task = api.wait(preview["result"]["task_id"])
    assert preview_task["state"] == "succeeded", preview_task
    status, pending, _ = tool(api, sid, "start_render")
    assert status == 200, pending
    confirmation = pending["result"]["confirmation"]
    status, approved, _ = api.post(
        f"/api/v1/agent/sessions/{sid}/confirmations/{confirmation['confirmation_id']}",
        {"decision": "approve", "digest": confirmation["digest"]})
    assert status == 200, approved
    result = api.wait(approved["result"]["task_id"])
    assert result["state"] == "succeeded", result
    paths = result["result"]["output_files"]
    assert paths and abs(runner.probe(paths[0]).duration - 2) < 0.3
    subprocess.run([runner.ffmpeg, "-v", "error", "-i", paths[0], "-f", "null", "-"],
                   check=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert tool(api, sid, "open_result")[1]["result"]["files"][0]["exists"] is True
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == value
               for p, value in hashes.items())
