from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jiuri.agent_session_api import create_agent_session_router
from jiuri.agent_session_service import AgentSessionService
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.creation_canvas_api import create_creation_canvas_router
from jiuri.creation_canvas_run_api import create_creation_canvas_run_router
from jiuri.creation_canvas_run_service import CreationCanvasRunService
from jiuri.creation_canvas_store import CreationCanvasStore
from jiuri.db import Database
from jiuri.project_space_api import create_project_space_router
from jiuri.tasks.manager import TaskManager


@pytest.fixture
def run_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BCH_STORE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("JIURI_DISABLE_UPDATE_PROBE", "1")
    db = Database(tmp_path / "canvas-run.db")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(db, settings)
    manager = TaskManager(db, settings, assets)
    ctx = SimpleNamespace(db=db, settings=settings, assets=assets, manager=manager,
                          legacy=None, session_token="canvas-run-token")
    ctx.agent_sessions = AgentSessionService(ctx)
    ctx.creation_canvases = CreationCanvasStore(db, ctx)
    ctx.app = None
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(create_agent_session_router(ctx))
    app.include_router(create_project_space_router(ctx))
    app.include_router(create_creation_canvas_router(ctx))
    app.include_router(create_creation_canvas_run_router(ctx))
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer canvas-run-token"
        yield SimpleNamespace(ctx=ctx, db=db, manager=manager, settings=settings, assets=assets, client=client,
                              tmp=tmp_path)
    manager.shutdown()
    db.close()


def _document(session_id: str, *, nodes: list[dict] | None = None, edges: list[dict] | None = None):
    nodes = nodes or [
        {"id": "asset-book", "type": "asset", "position": {"x": 10, "y": 10},
         "data": {"title": "图书素材", "description": "只读素材引用", "revision": 1, "status": "ready", "refs": ["asset_book"]}},
        {"id": "storyboard-book", "type": "storyboard", "position": {"x": 300, "y": 10},
         "data": {"title": "图书方案", "description": "当前方案", "revision": 1, "status": "ready", "refs": ["plan-revision-1", "asset_book"]}},
        {"id": "review-book", "type": "review", "position": {"x": 600, "y": 10},
         "data": {"title": "人工审核", "description": "审核执行结果", "revision": 1, "status": "pending", "refs": []}},
        {"id": "generation-book", "type": "generation", "position": {"x": 300, "y": 260},
         "data": {"title": "单次生成", "description": "模型生成", "revision": 1, "status": "pending", "refs": []}},
    ]
    edges = edges or [
        {"id": "edge-asset-plan", "source": "asset-book", "target": "storyboard-book", "type": "smoothstep"},
        {"id": "edge-plan-review", "source": "storyboard-book", "target": "review-book", "type": "smoothstep"},
        {"id": "edge-asset-generation", "source": "asset-book", "target": "generation-book", "type": "smoothstep"},
    ]
    return {"schema_version": 1, "canvas_id": "canvas-run-01", "project_id": session_id,
            "session_id": session_id, "revision": 0, "owner_scope": "single-user-local",
            "nodes": copy.deepcopy(nodes), "edges": copy.deepcopy(edges)}


def _create_session(env, *, workflow: str = "mix", assets: list[dict] | None = None):
    created = env.client.post("/api/v1/agent/sessions", json={"workspace": "agent", "output_dir": str(env.tmp / "outputs")})
    assert created.status_code == 200, created.text
    sid = created.json()["session"]["session_id"]
    source_path = env.tmp / "book-source.mp4"
    source_path.write_bytes(b"controlled test metadata source")
    env.db.execute("INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,video_codec,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)", ("asset_book", str(source_path), source_path.name, 10, 640, 360, 30, 1, "h264", "stamp"))
    env.ctx.agent_sessions._store_manifest(sid, {"files": [env.assets.get("asset_book")]})
    env.ctx.agent_sessions._creation_briefs().save(sid, {"workflow": workflow, "objective": "图书短视频",
        "target_duration_seconds": 4, "output_count": 1, "reference_asset_id": "asset_book" if workflow == "replicate" else ""},
        0, "run-brief")
    return sid


def _save_canvas(env, sid: str, doc: dict | None = None):
    doc = doc or _document(sid)
    response = env.client.put(f"/api/v1/projects/{sid}/canvases/{doc['canvas_id']}", json={
        "project_id": sid, "owner_scope": "single-user-local", "expected_revision": 0, "document": doc})
    assert response.status_code == 200, response.text
    return response.json()


def _seed_plan(env, sid: str, *, workflow: str = "mix", plan_source: dict | None = None):
    sessions = env.ctx.agent_sessions
    data = sessions._row(sid)
    brief = sessions._creation_briefs().get(sid)
    plan = {"mode": "strategy" if workflow == "mix" else "shots", "options": {
        "width": 320, "height": 576, "fps": 30, "target_duration_seconds": 4, "output_count": 1,
        "golden_three_seconds": False, "shuffle_shots": False, "micro_zoom": False},
        "shots": [{"index": 0, "asset_id": "asset_book", "asset_name": "book-source.mp4",
            "source_start_seconds": 0, "source_end_seconds": 4, "timeline_start_seconds": 0,
            "timeline_end_seconds": 4, "zoom": False, "fade_in": 0}],
        "source": {"creation_brief_binding": {"brief_id": brief["brief_id"], "revision": brief["revision"]},
                   **(plan_source or {})}}
    return sessions._save_plan(sid, plan, "fixture", "manual")


def _advance_to_preview(env, sid: str):
    from jiuri.creation_flow import CreationFlowService
    flow_service = CreationFlowService(env.ctx.agent_sessions)
    flow = flow_service.snapshot(sid)
    result = flow_service.continue_flow(sid, flow["source_version"], "canvas-test-plan")
    return result["flow"]


def _prepare_url(sid: str, canvas_id: str = "canvas-run-01"):
    return f"/api/v1/projects/{sid}/canvases/{canvas_id}/runs/prepare"


def _projection_url(sid: str, canvas_id: str = "canvas-run-01"):
    return f"/api/v1/projects/{sid}/canvases/{canvas_id}/runs"


def _prepare_body(sid: str, *, action="workflow.mix", node="storyboard-book", request_id="canvas-request-01", params=None):
    return {"project_id": sid, "canvas_revision": 1, "node_id": node, "action_kind": action,
            "params": params or {}, "client_request_id": request_id}


def test_prepare_persists_immutable_snapshot_and_returns_exact_contract(run_env, monkeypatch):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    response = env.client.post(_prepare_url(sid), json=_prepare_body(sid))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["backend_kind"] == "task" and result["requires_confirmation"] is True
    assert result["snapshot_id"].startswith("canvas_") and result["ready"] is True
    row = env.db.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?",
                           (sid, result["snapshot_id"]))
    snapshot = json.loads(row["snapshot_json"])
    assert snapshot["schema_version"] == 1
    assert snapshot["node_id"] == "storyboard-book" and snapshot["canvas_revision"] == 1
    assert snapshot["snapshot_digest"] == __import__("hashlib").sha256(__import__("json").dumps(
        {key: value for key, value in snapshot.items() if key != "snapshot_digest"}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    before = row["snapshot_json"]
    projection = env.client.get(_projection_url(sid), params={"project_id": sid})
    assert projection.status_code == 200, projection.text
    assert projection.json()["nodes"][1]["runtime_state"] == "pending_confirmation"
    assert env.db.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE session_id=? AND run_id=?",
                            (sid, result["snapshot_id"]))["snapshot_json"] == before
    assert not env.db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='creation_canvas_run'" )


def test_prepare_replay_is_stable_and_rejects_same_key_changed_params(run_env, monkeypatch):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    body = _prepare_body(sid, request_id="canvas-request-02")
    first = env.client.post(_prepare_url(sid), json=body)
    replay = env.client.post(_prepare_url(sid), json=body)
    changed = env.client.post(_prepare_url(sid), json={**body, "params": {"width": 720}})
    assert first.status_code == replay.status_code == 200
    assert first.json()["snapshot_id"] == replay.json()["snapshot_id"]
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "E_CANVAS_RUN_CONFLICT"
    assert env.db.query_one("SELECT COUNT(*) AS n FROM skill_run_snapshots WHERE session_id=?", (sid,))["n"] == 1


def test_prepare_detects_upstream_stale_and_does_not_mutate_canvas_document(run_env, monkeypatch):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    saved = _save_canvas(env, sid)
    monkeypatch.setattr(env.ctx.agent_sessions, "call_tool", lambda *args, **kwargs: {
        "ok": True, "result": {"requires_confirmation": True,
            "confirmation": {"confirmation_id": "confirm-stale", "digest": "b" * 64}}})
    document = copy.deepcopy(saved)
    document["nodes"][0]["data"]["revision"] += 1
    document["revision"] = 1
    edited = env.client.put(f"/api/v1/projects/{sid}/canvases/canvas-run-01", json={
        "project_id": sid, "owner_scope": "single-user-local", "expected_revision": 1, "document": document})
    assert edited.status_code == 200, edited.text
    response = env.client.post(_prepare_url(sid), json=_prepare_body(sid, request_id="canvas-stale"))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "E_CANVAS_REVISION_CONFLICT"
    snapshot = env.client.get(f"/api/v1/projects/{sid}/canvases/canvas-run-01?project_id={sid}")
    assert snapshot.status_code == 200 and snapshot.json()["revision"] == 2
    projection = env.client.get(_projection_url(sid), params={"project_id": sid}).json()
    assert projection["canvas_revision"] == 2


def test_execute_requires_confirmation_then_replays_existing_task_without_new_submit(run_env, monkeypatch):
    env = run_env
    sid = _create_session(env)
    plan = _seed_plan(env, sid)
    _save_canvas(env, sid)
    request_id = "canvas-request-execute"
    run_id = "canvas_" + hashlib.sha256(f"{sid}\0canvas-run-01\0storyboard-book\0{request_id}".encode()).hexdigest()[:48]
    env.db.execute("INSERT INTO agent_session_confirmations(session_id,confirmation_id,run_id,action,args,digest,state,created_at,expires_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?)", (sid, "confirm-execute", run_id, "start_render", "{}", "c" * 64,
                    "pending", "stamp", "2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(env.ctx.agent_sessions, "call_tool", lambda *args, **kwargs: {
        "ok": True, "result": {"requires_confirmation": True,
            "confirmation": {"confirmation_id": "confirm-execute", "digest": "c" * 64}}})
    body = _prepare_body(sid, request_id=request_id)
    prepared = env.client.post(_prepare_url(sid), json=body)
    assert prepared.status_code == 200, prepared.text
    snapshot_id = prepared.json()["snapshot_id"]
    url = f"/api/v1/projects/{sid}/canvases/canvas-run-01/runs/execute"
    missing = env.client.post(url, json={"project_id": sid, "snapshot_id": snapshot_id,
        "client_request_id": request_id, "confirmed": False, "confirmation_id": "confirm-execute"})
    assert missing.status_code == 409
    original_confirm = env.ctx.agent_sessions.confirm
    submissions = []
    task_id = "task_canvas_fixture"
    def confirm(*args, **kwargs):
        submissions.append(1)
        backend_request_id = "agsess-" + request_id
        env.manager.store.create({"task_id": task_id, "client_request_id": backend_request_id,
            "type": "mix", "state": "queued", "stage": "queued", "request": {"client_request_id": backend_request_id,
            "type": "mix", "options": {}, "inputs": {}, "output_dir": str(env.tmp / "outputs")},
            "result": None, "error": None, "created_at": "stamp"})
        env.db.execute("UPDATE agent_session_confirmations SET state='approved',client_request_id=? "
                       "WHERE session_id=? AND confirmation_id=?",
                       (backend_request_id, sid, "confirm-execute"))
        env.db.execute("INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,confirmation_id,request_digest,state,task_id,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)", (sid, backend_request_id, "render", plan["revision"],
            "confirm-execute", "digest", "submitted", task_id, "stamp", "stamp"))
        return {"ok": True, "state": "approved", "confirmation_id": "confirm-execute", "result": {"task_id": task_id}}
    monkeypatch.setattr(env.ctx.agent_sessions, "confirm", confirm)
    request = {"project_id": sid, "snapshot_id": snapshot_id, "client_request_id": request_id,
               "confirmed": True, "confirmation_id": "confirm-execute", "digest": "c" * 64}
    executed = env.client.post(url, json=request)
    assert executed.status_code == 200
    assert executed.json()["ref_id"] == task_id
    assert len(submissions) == 1
    assert env.db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE client_request_id=?", ("agsess-" + request_id,))["n"] == 1


@pytest.mark.parametrize("workflow,action", [("mix", "workflow.mix"), ("replicate", "workflow.replicate")])
def test_workflow_actions_map_to_task_manager_and_require_their_real_plan(run_env, monkeypatch, workflow, action):
    env = run_env
    sid = _create_session(env, workflow=workflow)
    if workflow == "replicate":
        from types import SimpleNamespace
        from jiuri import analysis as analysis_package
        from jiuri.creation_reference_plan import CreationReferencePlanService
        analysis_id = "ana_123456789abc"
        analysis = {"schema": "jiuri.reference_analysis.v1", "source": {"duration": 10},
                    "shots": [{"shot_id": "shot-fixture", "start": 0, "end": 4}]}
        snapshot = {"analysis_id": analysis_id, "reference_asset_id": "asset_book", "state": "succeeded",
                    "analysis": analysis}
        confirmation = {"confirmed_shot_ids": ["shot-fixture"], "adopted_shots": [
            {"shot_id": "shot-fixture", "reference_start_seconds": 0, "reference_end_seconds": 4}]}
        env.ctx.analysis = SimpleNamespace(snapshot=lambda *_args, **_kwargs: copy.deepcopy(snapshot))
        monkeypatch.setattr(analysis_package.store, "read_confirmation", lambda _analysis_id: copy.deepcopy(confirmation))
        env.ctx.agent_sessions.append_event(sid, "", "tool_result", {"tool": "analyze_reference", "ok": True,
            "result": {"analysis": {"analysis_id": analysis_id, "reference_asset_id": "asset_book"}}})
        body = {"analysis_id": analysis_id, "reference_asset_id": "asset_book",
            "shots": [{"shot_id": "shot-fixture", "reference_start_seconds": 0, "reference_end_seconds": 4,
                "source_asset_id": "asset_book", "source_start_seconds": 0, "source_end_seconds": 4}],
            "options": {"golden_three_seconds": False, "shuffle_shots": False, "micro_zoom": False,
                "width": 320, "height": 576, "fps": 30, "target_duration_seconds": 4, "output_count": 1},
            "base_plan_revision": 0, "brief_revision": 1, "client_request_id": "reference-plan-fixture",
            "replace_existing_plan": False}
        CreationReferencePlanService(env.ctx.agent_sessions).prepare(sid, body)
    else:
        _seed_plan(env, sid, workflow=workflow)
    _save_canvas(env, sid)
    response = env.client.post(_prepare_url(sid), json=_prepare_body(sid, action=action,
        request_id=action.replace(".", "-")))
    assert response.status_code == 200, response.text
    row = env.db.query_one("SELECT snapshot_json FROM skill_run_snapshots WHERE run_id=?", (response.json()["snapshot_id"],))
    snapshot = json.loads(row["snapshot_json"])
    assert snapshot["backend_kind"] == "task"
    assert snapshot["input_snapshot"]["workflow"] == workflow
    assert response.json()["requires_confirmation"] is True


def test_precut_requires_real_pre_cut_binding_and_maps_to_existing_task_executor(run_env):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    response = env.client.post(_prepare_url(sid), json=_prepare_body(sid, action="workflow.precut",
        request_id="canvas-precut"))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "E_PRECUT_NOT_FOUND"
    assert env.db.query_one("SELECT COUNT(*) AS n FROM skill_run_snapshots WHERE session_id=?", (sid,))["n"] == 0


def test_unsupported_cancel_and_task_cancel_replay(run_env, monkeypatch):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    service = CreationCanvasRunService(env.ctx)
    request_id = "canvas-cancel"
    record = {"schema_version": 1, "snapshot_id": "canvas_" + "1" * 48,
        "run_id": "canvas_" + "1" * 48, "session_id": sid, "project_id": sid,
        "canvas_id": "canvas-run-01", "node_id": "storyboard-book", "canvas_revision": 1,
        "node_revision": 1, "action_kind": "workflow.mix", "backend_kind": "task", "ref_id": "",
        "client_request_id": request_id, "params": {}, "upstream_digest": "a" * 64,
        "input_snapshot": {"plan_revision": 1}, "runtime_state": "pending_confirmation",
        "confirmation_id": "", "task_id": "", "analysis_id": "", "generation_job_id": "",
        "error": None, "outputs": [], "cost_summary": {"amount": 0, "currency": "CNY", "source": "local", "status": "known"},
        "created_at": "stamp", "updated_at": "stamp"}
    record["snapshot_digest"] = __import__("hashlib").sha256(json.dumps(record, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    env.db.execute("INSERT INTO skill_run_snapshots(session_id,run_id,snapshot_json,created_at) VALUES(?,?,?,?)",
        (sid, record["run_id"], json.dumps(record), "stamp"))
    with pytest.raises(Exception) as unsupported:
        service.cancel(sid, "canvas-run-01", record["run_id"])
    assert getattr(unsupported.value, "code", "") == "E_CANVAS_CANCEL_UNSUPPORTED"
    task_id = "task-cancel-fixture"
    env.manager.store.create({"task_id": task_id, "client_request_id": "backend-cancel", "type": "mix",
        "state": "queued", "stage": "queued", "request": {"client_request_id": "backend-cancel"},
        "result": None, "error": None, "created_at": "stamp"})
    monkeypatch.setattr(service, "_live", lambda _: {"ref_id": task_id})
    cancelled = service.cancel(sid, "canvas-run-01", record["run_id"])
    assert cancelled["accepted"] is True and cancelled["runtime_state"] == "cancelled"


@pytest.mark.parametrize("state", ["unknown", "interrupted"])
def test_recover_preserves_unknown_or_interrupted_task_without_resubmit(run_env, monkeypatch, state):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    service = CreationCanvasRunService(env.ctx)
    record = {"schema_version": 1, "snapshot_id": "canvas_" + ("2" if state == "unknown" else "3") * 48,
        "run_id": "canvas_" + ("2" if state == "unknown" else "3") * 48, "session_id": sid,
        "project_id": sid, "canvas_id": "canvas-run-01", "node_id": "storyboard-book", "canvas_revision": 1,
        "node_revision": 1, "action_kind": "workflow.mix", "backend_kind": "task", "ref_id": "task-recover",
        "client_request_id": "canvas-recover-" + state, "params": {}, "upstream_digest": "a" * 64,
        "input_snapshot": {"plan_revision": 1}, "runtime_state": state, "confirmation_id": "",
        "task_id": "task-recover", "analysis_id": "", "generation_job_id": "", "error": None,
        "outputs": [], "cost_summary": {"amount": 0, "currency": "CNY", "source": "local", "status": "known"},
        "created_at": "stamp", "updated_at": "stamp"}
    record["snapshot_digest"] = hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    env.db.execute("INSERT INTO skill_run_snapshots(session_id,run_id,snapshot_json,created_at) VALUES(?,?,?,?)",
        (sid, record["run_id"], json.dumps(record), "stamp"))
    monkeypatch.setattr(service, "_live", lambda _: {"runtime_state": state, "ref_id": "task-recover",
        "error": {"code": "E_INTERRUPTED"} if state == "interrupted" else None, "outputs": [], "updated_at": "stamp"})
    recovered = service.recover(sid, "canvas-run-01", record["run_id"])
    assert recovered["runtime_state"] == state
    assert recovered["ref_id"] == "task-recover"


@pytest.mark.parametrize("action,use", [("gen.image", "image"), ("gen.video_t2v", "video_t2v"),
    ("gen.video_i2v", "video_i2v"), ("gen.video_r2v", "video_r2v")])
def test_generation_actions_require_confirmed_model_and_project_output_scope(run_env, action, use):
    env = run_env
    sid = _create_session(env)
    _seed_plan(env, sid)
    _save_canvas(env, sid)
    params = {"use": use, "provider_id": "missing", "model_id": "missing", "prompt": "book",
              "output": str(env.tmp / "outputs" / ("result.png" if use == "image" else "result.mp4")),
              }
    if use == "image":
        params.update(size="1024x1024", count=1)
    else:
        params.update(duration=4, aspect="9:16", resolution="720p")
        if use != "video_t2v":
            params["reference_asset_id"] = "missing-keyframe"
    response = env.client.post(_prepare_url(sid), json=_prepare_body(sid, action=action,
        node="generation-book", request_id="generation-" + use, params=params))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] in {
        "E_CANVAS_MODEL", "E_CANVAS_GENERATION_REFERENCE"}
    assert env.db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 0
