import json

import pytest

from jiuri.project_space_service import ProjectSpaceService
from jiuri.output_derivation import derive_output_plan, prepare_output_derivation
from test_creation_flow_safety import creation
from test_output_derivation import seed, payload
from test_project_space import make_service, set_manifest
from test_speech_generation import speech, prepare as prepare_speech
from test_story_generation import story_video, _prepare_image


STAMP = "2026-11-18T10:00:00"


def insert_task(db, task_id, files, state="succeeded"):
    db.execute(
        "INSERT INTO tasks(task_id,client_request_id,type,state,request,result,output_dir,"
        "created_at,stage,message,seq) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (task_id, "", "mix", state, json.dumps({"type": "mix"}), json.dumps(
            {"output_files": [{"path": path} for path in files]}, ensure_ascii=False),
         "/tmp", STAMP, "", "", 0),
    )


def link_task(db, session_id, task_id, kind="render", revision=0, request_id=None):
    db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,plan_revision,"
        "state,task_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (session_id, request_id or "req-" + task_id, kind, revision, "resolved", task_id, STAMP, STAMP),
    )


def insert_generation(db, table, generation_id, session_id, record):
    db.execute(
        "INSERT INTO %s(generation_id,session_id,prepare_request_id,prepare_digest,status,"
        "record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)" % table,
        (generation_id, session_id, "prepare-" + generation_id, "digest", record["status"],
         json.dumps(record, ensure_ascii=False), STAMP, STAMP),
    )


def test_lineage_reports_assets_plan_generations_tasks_and_outputs(tmp_path):
    projects, sessions, db = make_service(tmp_path / "lineage.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    set_manifest(db, sid, ["素材甲.mp4", "素材乙.mp4"])
    sessions._save_plan(sid, {
        "mode": "shots",
        "shots": [{"index": 0}, {"index": 1}],
        "source": {"output_derivation": {
            "parent_task_id": "task-parent",
            "output_index": 1,
            "summary": {"output_path": "/tmp/父成片.mp4", "shots": 3, "duration": 12.5},
        }},
    }, "来源链测试方案", "manual")
    insert_generation(db, "agent_story_generations", "sg_1", sid, {
        "generation_id": "sg_1", "status": "adopted", "stage": "keyframe", "kind": "image",
        "model": "image-model", "provider": "relay", "shot_id": "shot-1", "story_revision": 2,
        "output_asset_id": "story_image_1", "created_at": STAMP,
        "outputs": [{"index": 0, "name": "关键帧 1.png", "available": True,
                     "asset_id": "story_image_1"}],
    })
    insert_generation(db, "agent_speech_generations", "pg_1", sid, {
        "generation_id": "pg_1", "status": "done", "model": "speech-2.8", "provider": "crun",
        "draft_revision": 4, "segment_ids": ["segment-1", "segment-2"],
        "created_at": STAMP,
        "outputs": [{"index": 0, "name": "第一段.mp3", "available": True, "asset_id": ""},
                    {"index": 1, "name": "第二段.mp3", "available": False, "asset_id": ""}],
    })
    insert_task(db, "task-parent", ["/tmp/父成片.mp4"])
    db.execute("INSERT INTO project_task_references VALUES(?,?,?,?,?)", (sid, sid, "task-parent", "render", STAMP))
    insert_task(db, "task-child", ["/tmp/成片A.mp4"])
    link_task(db, sid, "task-child", revision=1)

    detail = projects.detail(sid)
    lineage = detail["lineage"]

    assert lineage["has_data"] is True
    assert [item["name"] for item in lineage["assets"]] == ["素材甲.mp4", "素材乙.mp4"]
    assert lineage["plan"]["revision"] == 1
    assert lineage["plan"]["shot_count"] == 2
    assert lineage["plan"]["derivation"] == {
        "parent_task_id": "task-parent", "output_index": 1, "name": "父成片.mp4",
        "shot_count": 3, "duration": 12.5,
    }
    generations = {item["generation_id"]: item for item in lineage["generations"]}
    assert generations["sg_1"]["adopted"] is True
    assert generations["sg_1"]["shot_id"] == "shot-1"
    assert generations["sg_1"]["story_revision"] == 2
    assert generations["sg_1"]["outputs"][0]["asset_id"] == "story_image_1"
    assert generations["pg_1"]["family"] == "speech"
    assert generations["pg_1"]["segment_count"] == 2
    assert generations["pg_1"]["speech_revision"] == 4
    tasks = {item["task_id"]: item for item in lineage["tasks"]}
    assert tasks["task-child"]["kind"] == "render"
    assert tasks["task-child"]["output_count"] == 1
    assert tasks["task-child"]["plan_revision"] == 1
    assert tasks["task-parent"]["linked"] == "derivation_parent"
    assert tasks["task-parent"]["state"] == "succeeded"
    assert lineage["outputs"] == [{
        "task_id": "task-child", "kind": "render", "index": 0, "name": "成片A.mp4",
        "exists": False, "state": "succeeded",
    }]
    db.close()


def test_lineage_is_empty_without_source_data(tmp_path):
    projects, sessions, db = make_service(tmp_path / "empty.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]

    detail = projects.detail(sid)

    assert detail["lineage"] == {"has_data": False, "assets": [], "plan": None,
                                 "generations": [], "tasks": [], "outputs": [], "edges": []}
    db.close()


def test_lineage_is_read_only_and_absent_from_project_list(tmp_path):
    projects, sessions, db = make_service(tmp_path / "read-only.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    insert_generation(db, "agent_story_generations", "sg_ro", sid, {
        "generation_id": "sg_ro", "status": "queued", "stage": "video", "kind": "t2v",
        "model": "video-model", "shot_id": "shot-1", "story_revision": 1,
        "outputs": [], "created_at": STAMP,
    })
    before = list(db._conn.iterdump())

    detail = projects.detail(sid)
    listing = projects.list()

    after = list(db._conn.iterdump())
    assert detail["lineage"]["generations"][0]["status"] == "queued"
    assert after == before
    assert "lineage" not in listing["projects"][0]
    db.close()


def test_speech_lineage_reads_record_created_by_prepare(speech, api):
    sessions, sid, gateway = speech
    draft = prepare_speech(speech)
    record = sessions._speech_generations()._get(sid, draft["generation_id"])
    assert record["draft_revision"] == 1
    assert record["segment_ids"] == ["seg-a", "seg-z"]
    assert "speech_revision" not in record
    projects = ProjectSpaceService(sessions.ctx)
    generation = projects.detail(sid)["lineage"]["generations"][0]
    assert generation["speech_revision"] == record["draft_revision"]
    assert generation["segment_count"] == 2
    assert generation["segment_ids"] == record["segment_ids"]
    assert generation["model"] == "fixture-speech"
    record.pop("segments")
    sessions.db.execute("UPDATE agent_speech_generations SET record_json=? WHERE generation_id=?",
                        (json.dumps(record), draft["generation_id"]))
    assert projects.detail(sid)["lineage"]["generations"][0] == generation
    status, detail, _ = api.get(f"/api/v1/projects/{sid}")
    assert status == 200
    assert detail["lineage"]["generations"][0] == generation
    sessions.db.execute("UPDATE agent_speech_generations SET record_json='[]' WHERE generation_id=?",
                        (draft["generation_id"],))
    status, detail, _ = api.get(f"/api/v1/projects/{sid}")
    assert status == 200
    assert detail["lineage"]["generations"][0]["speech_revision"] is None
    assert detail["source_version"] == ""
    assert detail["lineage"]["warnings"]
    assert gateway.requests == []


def test_story_lineage_reads_record_created_by_prepare(story_video):
    draft = _prepare_image(story_video)
    sessions, sid = story_video["sessions"], story_video["sid"]
    generation = ProjectSpaceService(sessions.ctx).detail(sid)["lineage"]["generations"][0]
    assert generation["generation_id"] == draft["generation_id"]
    assert generation["story_revision"] == draft["story_revision"] == 1
    assert generation["shot_id"] == "shot-1"
    assert generation["kind"] == "keyframe"
    assert generation["model"] == "fixture-image"
    assert generation["outputs"] == []
    assert story_video["gateway"].submissions == []


def test_derivation_reads_actual_service_summary_and_reference_scope(creation):
    seed(creation)
    sessions, sid = creation.sessions, creation.sid
    prepared = prepare_output_derivation(sessions, sid, "parent-task", 1)
    derive_output_plan(sessions, sid, payload(prepared))
    lineage = ProjectSpaceService(sessions.ctx).detail(sid)["lineage"]
    summary = prepared["summary"]
    derivation = lineage["plan"]["derivation"]
    assert derivation["parent_task_id"] == summary["parent_task_id"]
    assert derivation["output_index"] == summary["output_index"]
    assert derivation["name"] == "batch-output.mp4"
    assert derivation["shot_count"] == summary["shots"]
    assert derivation["duration"] == summary["duration"]
    assert lineage["tasks"][0]["linked"] == "derivation_parent"
    assert lineage["tasks"][0]["plan_revision"] is None


@pytest.mark.parametrize("association", ["other_session", "legacy", "none"])
@pytest.mark.parametrize("historical", [False, True])
def test_unowned_parent_never_reads_task_details(tmp_path, monkeypatch, association, historical):
    projects, sessions, db = make_service(tmp_path / "scope.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    other = sessions.create_session("agent")["session"]["session_id"]
    insert_task(db, "private-task", ["/private/secret.mp4"], state="private-state")
    if association == "other_session":
        link_task(db, other, "private-task")
        db.execute("INSERT INTO project_task_references VALUES(?,?,?,?,?)",
                   (other, other, "private-task", "render", STAMP))
    if association == "legacy":
        db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                   (json.dumps({"task_id": "private-task", "system": "legacy"}), sid))
    sessions._save_plan(sid, {"mode": "shots", "shots": [], "source": {
        "output_derivation": {"parent_task_id": "private-task", "output_index": 0,
                              "summary": {"output_path": "/private/secret.mp4"}}}}, "", "manual")
    if historical:
        insert_task(db, "child", [])
        link_task(db, sid, "child", revision=1)
        sessions._save_plan(sid, {"mode": "shots", "shots": []}, "", "manual")
    original_query_one = db.query_one

    def guarded_query(sql, params=()):
        if "FROM tasks" in sql and "private-task" in params:
            raise AssertionError("unowned parent must not query task details")
        return original_query_one(sql, params)

    monkeypatch.setattr(db, "query_one", guarded_query)
    lineage = projects.detail(sid)["lineage"]
    assert lineage["plan"]["derivation"] is None
    assert not any(item["relation"] == "derived_from" for item in lineage["edges"])
    assert "private-state" not in json.dumps(lineage)
    assert "secret.mp4" not in json.dumps(lineage)
    if historical:
        child = next(item for item in lineage["tasks"] if item["task_id"] == "child")
        assert child["plan_revision"] == 1
        assert child["plan"]["derivation"] is None
    db.close()


@pytest.mark.parametrize("association", ["intent", "event", "binding", "reference"])
def test_owned_parent_associations_allow_status_projection(tmp_path, association):
    projects, sessions, db = make_service(tmp_path / "owned.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    insert_task(db, "parent", [])
    if association == "intent":
        link_task(db, sid, "parent")
    elif association == "event":
        sessions.append_event(sid, "", "execution_result", {"task_id": "parent", "state": "succeeded"})
    elif association == "binding":
        db.execute("UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
                   (json.dumps({"task_id": "parent", "system": "v2"}), sid))
    else:
        db.execute("INSERT INTO project_task_references VALUES(?,?,?,?,?)", (sid, sid, "parent", "render", STAMP))
    sessions._save_plan(sid, {"mode": "shots", "shots": [], "source": {"output_derivation": {
        "parent_task_id": "parent", "output_index": 0}}}, "", "manual")
    lineage = projects.detail(sid)["lineage"]
    assert lineage["plan"]["derivation"]["output_index"] == 0
    assert lineage["plan"]["derivation"]["shot_count"] is None
    assert lineage["tasks"][0]["state"] == "succeeded"
    db.close()


def test_each_task_uses_its_intent_revision_and_historical_source(tmp_path):
    projects, sessions, db = make_service(tmp_path / "revisions.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    set_manifest(db, sid, ["素材甲.mp4", "素材乙.mp4"])
    first = sessions._save_plan(sid, {"mode": "shots", "shots": [{"asset_id": "asset-1"}]}, "", "manual")
    first["source"]["generated_by"] = "stale-source-label"
    db.execute("UPDATE agent_session_plans SET plan=? WHERE session_id=? AND plan_revision=1",
               (json.dumps(first), sid))
    sessions._save_plan(sid, {"mode": "shots", "shots": [{"asset_id": "asset-2"}]}, "", "llm")
    for task_id, revision in (("old", 1), ("new", 2), ("no-plan", 0), ("lost-plan", 7)):
        insert_task(db, task_id, [f"/tmp/{task_id}.mp4"])
        link_task(db, sid, task_id, revision=revision)
    insert_task(db, "event-only", [])
    sessions.append_event(sid, "", "execution_result", {"task_id": "event-only", "plan_revision": 2})
    sessions.append_event(sid, "", "execution_result", {"task_id": "old", "plan_revision": 2})
    lineage = projects.detail(sid)["lineage"]
    tasks = {item["task_id"]: item for item in lineage["tasks"]}
    assert tasks["old"]["plan_revision"] == 1
    assert tasks["old"]["plan"]["asset_ids"] == ["asset-1"]
    assert tasks["old"]["plan"]["generated_by"] == "manual"
    assert tasks["new"]["plan_revision"] == 2
    assert tasks["new"]["plan"]["asset_ids"] == ["asset-2"]
    assert tasks["no-plan"]["plan_revision"] == 0
    assert tasks["no-plan"]["plan"] is None
    assert tasks["event-only"]["plan_revision"] is None
    assert tasks["lost-plan"]["plan_revision"] == 7
    assert tasks["lost-plan"]["plan"] is None
    edges = {(item["from"], item["to"], item["relation"]) for item in lineage["edges"]}
    assert ("asset:asset-1", "plan:1", "plan_input") in edges
    assert ("plan:1", "task:old", "submitted_plan") in edges
    assert ("plan:2", "task:old", "submitted_plan") not in edges
    assert ("task:old", "output:old:0", "task_output") in edges
    link_task(db, sid, "old", revision=2, request_id="conflicting-intent")
    tasks = {item["task_id"]: item for item in projects.detail(sid)["lineage"]["tasks"]}
    assert tasks["old"]["plan_revision"] is None
    assert tasks["old"]["plan"] is None
    db.close()


@pytest.mark.parametrize("raw", ["{broken", "null", "[]", "42", '"text"', '{"outputs":true}',
    '{"outputs":[null,{"index":null},{"index":true},{"index":"bad"}],"segments":7}',
    '{"generation_id":"wrong","status":"running","draft_revision":false,"segment_ids":{},"outputs":{}}'])
def test_malformed_generation_records_do_not_break_detail(tmp_path, raw):
    projects, sessions, db = make_service(tmp_path / "malformed.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    for table, generation_id in (("agent_story_generations", "story-bad"), ("agent_speech_generations", "speech-bad")):
        insert_generation(db, table, generation_id, sid, {"status": "draft"})
        db.execute(f"UPDATE {table} SET record_json=? WHERE generation_id=?", (raw, generation_id))
    before = list(db._conn.iterdump())
    detail = projects.detail(sid)
    assert [item["generation_id"] for item in detail["lineage"]["generations"]] == ["story-bad", "speech-bad"]
    assert all(item["status"] == "draft" and item["outputs"] == [] for item in detail["lineage"]["generations"])
    assert list(db._conn.iterdump()) == before
    json.dumps(detail, allow_nan=False)
    db.close()


def test_malformed_sources_and_resources_are_readable(tmp_path):
    projects, sessions, db = make_service(tmp_path / "malformed-sources.sqlite")
    sid = sessions.create_session("agent")["session"]["session_id"]
    sessions._save_plan(sid, {"mode": "shots", "shots": [], "source": {}}, "", "manual")
    db.execute("UPDATE agent_session_plans SET plan=? WHERE session_id=?", (json.dumps({
        "revision": "bad", "shots": 1, "generated_by": {}, "source": {"output_derivation": {
            "parent_task_id": ["bad"], "output_index": {}, "summary": []}}}), sid))
    db.execute("INSERT INTO agent_story_media_assets VALUES(?,?,?,?,?,?,?,?)",
               ("image-1", sid, "story-1", "shot-1", "sg-1", 0, "[]", STAMP))
    insert_task(db, "bad-task", [])
    link_task(db, sid, "bad-task", revision=1)
    db.execute("UPDATE tasks SET result=?,error=? WHERE task_id=?", ('{"output_files":true}', '[]', "bad-task"))
    detail = projects.detail(sid)
    assert detail["lineage"]["plan"]["revision"] is None
    assert detail["lineage"]["plan"]["derivation"] is None
    assert detail["lineage"]["tasks"][0]["output_count"] == 0
    assert detail["resources"][0]["source_generation_id"] == "sg-1"
    assert detail["resources"][0]["name"] == "image-1"
    db.close()


@pytest.mark.parametrize("value", [None, True, "bad", [], {}, -1, float("nan"), float("inf")])
def test_invalid_derivation_numbers_remain_unknown(value):
    plan = {"revision": value, "source": {"output_derivation": {
        "parent_task_id": "parent", "output_index": value, "summary": {"shots": value, "duration": value}}}}
    assert ProjectSpaceService._plan_lineage(plan, {"parent"})["derivation"] is None
    plan["source"]["output_derivation"]["output_index"] = 0
    projected = ProjectSpaceService._plan_lineage(plan, {"parent"})
    assert projected["revision"] is None
    assert projected["derivation"]["shot_count"] is None
    assert projected["derivation"]["duration"] is None
    json.dumps(projected, allow_nan=False)
