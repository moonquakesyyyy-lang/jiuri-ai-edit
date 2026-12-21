"""精剪方案使用真实会话、素材、版本文档与 SQLite 事务。"""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.engine.ffmpeg import find_tools
from jiuri.precut_document import PrecutDocumentService
from jiuri.precut_mapping import PrecutMappingError
from jiuri.precut_plan import prepare_precut_plan, preview_precut_mapping
from jiuri.subtitle_document import SubtitleDocumentService
import jiuri.precut_document as document_module
from tests.backend.test_precut_integration import precut_live


@pytest.fixture(scope="module")
def plan_media(tmp_path_factory):
    root = tmp_path_factory.mktemp("精剪方案 素材")
    source = root / "source.mp4"
    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        pytest.skip("测试环境缺少 ffmpeg/ffprobe")
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=320x256:r=10:d=6", "-f", "lavfi", "-i",
                    "aevalsrc=if(between(t\\,2\\,3)\\,0\\,0.2*sin(2*PI*440*t)):s=48000:d=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(source)], check=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return source


@pytest.fixture
def env(tmp_path, plan_media, monkeypatch):
    source = tmp_path / "source.mp4"
    shutil.copy2(plan_media, source)
    db = Database(tmp_path / "plan.sqlite")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(db, settings)
    asset = assets.import_paths([str(source)])["assets"][0]
    ss = AgentSessionService(SimpleNamespace(db=db, settings=settings, assets=assets))
    sid = ss.create_session("agent")["session"]["session_id"]
    ss._store_manifest(sid, {"files": [asset]})
    monkeypatch.setattr(document_module, "_detect_silence", lambda *args, **kwargs: [{"start": 2, "end": 3}])
    documents = ss._precut_documents()
    doc = documents.detect(sid, asset["asset_id"], -35, .3, 0, 0, "detect")
    doc = documents.decide(sid, doc["revision"], [{"candidate_id": "silence_0001", "decision": "accept"}], "accept")
    result = SimpleNamespace(db=db, ss=ss, sid=sid, asset=asset, source=source,
                             documents=documents, doc=doc, subtitles=ss._subtitle_documents())
    try:
        yield result
        assert db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 0
    finally:
        db.close()


def args(env, **patch):
    values = {"base_revision": env.doc["revision"], "subtitle_revision": 0,
              "base_plan_revision": 0, "client_request_id": "plan-first"}
    values.update(patch)
    return values


def preview(env, revision=None, subtitle_revision=0):
    return preview_precut_mapping(env.ss, env.sid,
                                  {"revision": revision or env.doc["revision"],
                                   "subtitle_revision": subtitle_revision})


def cross_subtitle(env):
    return env.subtitles.save(env.sid, env.asset["asset_id"],
                             [{"cue_id": "cross", "start": 1, "end": 4, "text": "阅读让孩子看到世界"},
                              {"cue_id": "last", "start": 4, "end": 5, "text": "一起读一页"}],
                             0, "subtitle-first")


def reviewed(preview_result):
    return [{key: item[key] for key in ("cue_id", "start", "end", "text")}
            for item in preview_result["subtitle_review"]["cues"]]


def test_preview_read_only_and_plan_complement_then_undo_restores_full_range(env):
    before = env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_events")["n"]
    mapping = preview(env)
    assert mapping["cut_ranges"] == [{"candidate_id": "silence_0001", "start": 2, "end": 3}]
    assert [(item["source_start_seconds"], item["source_end_seconds"]) for item in mapping["keep_ranges"]] == [(0, 2), (3, 6)]
    assert env.ss.current_plan(env.sid) is None
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_events")["n"] == before
    saved = prepare_precut_plan(env.ss, env.sid, args(env))
    assert saved["ready"] and saved["validation"]["ok"]
    assert saved["plan"]["source"]["precut_binding"]["keep_ranges"] == mapping["keep_ranges"]
    assert saved["plan"]["options"]["target_duration_seconds"] == 5
    undone = env.documents.decide(env.sid, env.doc["revision"],
                                 [{"candidate_id": "silence_0001", "decision": "pending"}], "undo")
    second = prepare_precut_plan(env.ss, env.sid, args(env, base_revision=undone["revision"],
                                base_plan_revision=1, replace_existing_plan=True,
                                client_request_id="after-undo"))
    assert second["plan"]["revision"] == 2
    assert len(second["plan"]["shots"]) == 1
    assert second["precut_binding"]["cut_ranges"] == []
    assert second["precut_binding"]["keep_ranges"][0]["source_end_seconds"] == 6


def test_cross_cut_requires_review_preserves_source_subtitle_and_uses_edited_text(env):
    original = cross_subtitle(env)
    mapping = preview(env, subtitle_revision=1)
    assert mapping["subtitle_review"]["review_required"]
    blocked = prepare_precut_plan(env.ss, env.sid, args(env, subtitle_revision=1))
    assert blocked["ready"] is False and blocked["requirements"][0]["code"] == "SUBTITLE_REVIEW_REQUIRED"
    assert env.ss.current_plan(env.sid) is None
    edits = reviewed(mapping)
    edits[0]["text"], edits[1]["text"] = "阅读让孩子", "看到世界"
    prepared = prepare_precut_plan(env.ss, env.sid, args(env, subtitle_revision=1,
                                   client_request_id="plan-reviewed", confirm_subtitle_review=True,
                                   reviewed_cues=edits))
    assert prepared["ready"]
    assert prepared["precut_binding"]["subtitle_cues"] == edits
    assert prepared["precut_binding"]["subtitle_revision"] == 1
    assert prepared["precut_binding"]["subtitle_review_confirmed"] is True
    assert env.subtitles.get(env.sid) == original
    assert env.subtitles.get(env.sid, 1) == original


def test_mixed_review_rejects_edit_to_complete_unchanged_cue(env):
    cross_subtitle(env)
    mapping = preview(env, subtitle_revision=1)
    assert mapping["subtitle_review"]["review_required"] is True
    complete = [cue for cue in mapping["subtitle_review"]["cues"] if not cue["needs_review"]]
    crossing = [cue for cue in mapping["subtitle_review"]["cues"] if cue["needs_review"]]
    assert len(complete) == 1 and len(crossing) == 2
    edited = reviewed(mapping)
    edited[-1]["text"] = "完整字幕被改写"
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, subtitle_revision=1,
                            client_request_id="mixed-complete-edit",
                            confirm_subtitle_review=True, reviewed_cues=edited))
    assert error.value.code == "E_PRECUT_SUBTITLE_MAPPING"
    assert env.ss.current_plan(env.sid) is None


@pytest.mark.parametrize("mutation", ["id", "start", "end", "remove", "add"])
def test_review_signature_rejects_modified_ids_times_or_count(env, mutation):
    cross_subtitle(env)
    edits = reviewed(preview(env, subtitle_revision=1))
    if mutation == "id":
        edits[0]["cue_id"] = "new-id"
    elif mutation == "start":
        edits[0]["start"] += .1
    elif mutation == "end":
        edits[-1]["end"] -= .1
    elif mutation == "remove":
        edits.pop()
    else:
        edits.append({"cue_id": "new", "start": 4.1, "end": 4.2, "text": "新增"})
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, subtitle_revision=1,
                            confirm_subtitle_review=True, reviewed_cues=edits))
    assert error.value.code == "E_PRECUT_SUBTITLE_MAPPING"
    assert env.ss.current_plan(env.sid) is None


def test_non_crossing_subtitle_edits_require_source_document_revision(env):
    env.subtitles.save(env.sid, env.asset["asset_id"],
                       [{"cue_id": "simple", "start": .1, "end": 1, "text": "原文"}], 0, "subtitle")
    mapping = preview(env, subtitle_revision=1)
    assert mapping["subtitle_review"]["review_required"] is False
    edits = reviewed(mapping)
    edits[0]["text"] = "新文"
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, subtitle_revision=1, reviewed_cues=edits))
    assert error.value.code == "E_PRECUT_SUBTITLE_MAPPING"


def test_existing_plan_explicit_replace_boolean_and_cas(env):
    first = prepare_precut_plan(env.ss, env.sid, args(env))
    blocked = prepare_precut_plan(env.ss, env.sid, args(env, base_plan_revision=1, client_request_id="replace"))
    assert not blocked["ready"] and blocked["requirements"][0]["code"] == "PLAN_REPLACE_CONFIRMATION"
    assert env.ss.current_plan(env.sid) == first["plan"]
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, base_plan_revision=1,
                            replace_existing_plan="true", client_request_id="bad-bool"))
    assert error.value.code == "E_PRECUT_REPLACE"
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, replace_existing_plan=True,
                            client_request_id="stale-plan"))
    assert error.value.code == "E_REVISION_CONFLICT"
    assert env.ss.current_plan(env.sid) == first["plan"]


def test_idempotency_replays_original_result_before_current_context_checks(env):
    request = args(env)
    first = prepare_precut_plan(env.ss, env.sid, request)
    env.documents.decide(env.sid, env.doc["revision"], [], "advance-document")
    env.db.execute("DELETE FROM assets WHERE asset_id=?", (env.asset["asset_id"],))
    assert prepare_precut_plan(env.ss, env.sid, deepcopy(request)) == first
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, {**request, "replace_existing_plan": True})
    assert error.value.code == "E_PRECUT_IDEMPOTENCY"
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_plans")["n"] == 1


def test_blocked_review_replays_original_result_after_context_change(env):
    cross_subtitle(env)
    request = args(env, subtitle_revision=1)
    blocked = prepare_precut_plan(env.ss, env.sid, request)
    assert blocked["ready"] is False
    env.documents.decide(env.sid, env.doc["revision"], [], "advance-after-blocked")
    env.db.execute("DELETE FROM assets WHERE asset_id=?", (env.asset["asset_id"],))
    assert prepare_precut_plan(env.ss, env.sid, deepcopy(request)) == blocked
    assert env.ss.current_plan(env.sid) is None
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_plans")["n"] == 0
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_idempotency")["n"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows path case compatibility")
def test_windows_fingerprint_path_case_normalized(env):
    row = env.db.query_one("SELECT document_json FROM agent_session_precut_revisions "
                           "WHERE session_id=? AND revision=?", (env.sid, env.doc["revision"]))
    document = json.loads(row["document_json"])
    document["source_fingerprint"]["path"] = document["source_fingerprint"]["path"].swapcase()
    env.db.execute("UPDATE agent_session_precut_revisions SET document_json=? "
                   "WHERE session_id=? AND revision=?",
                   (json.dumps(document), env.sid, env.doc["revision"]))
    assert preview(env)["duration_seconds"] == 5
    assert prepare_precut_plan(env.ss, env.sid, args(env))["ready"] is True


def test_fingerprint_change_rejects_preview_and_prepare(env):
    with env.source.open("ab") as stream:
        stream.write(b"changed")
    for invoke in (lambda: preview(env), lambda: prepare_precut_plan(env.ss, env.sid, args(env))):
        with pytest.raises(SessionError) as error:
            invoke()
        assert error.value.code == "E_PRECUT_INPUT_CHANGED"
    assert env.ss.current_plan(env.sid) is None


def test_candidate_and_subtitle_revision_conflicts(env):
    env.documents.decide(env.sid, env.doc["revision"], [], "advance")
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env))
    assert error.value.code == "E_PRECUT_REVISION_CONFLICT"
    current = env.documents.get(env.sid)
    cross_subtitle(env)
    with pytest.raises(SessionError) as error:
        prepare_precut_plan(env.ss, env.sid, args(env, base_revision=current["revision"]))
    assert error.value.code == "E_PRECUT_SUBTITLE_CONFLICT"


def test_preview_rejects_subtitle_from_other_asset(env):
    second_source = env.source.with_name("other.mp4")
    shutil.copy2(env.source, second_source)
    second = env.ss.ctx.assets.import_paths([str(second_source)])["assets"][0]
    env.ss._store_manifest(env.sid, {"files": [env.asset, second]})
    env.subtitles.save(env.sid, second["asset_id"],
                       [{"cue_id": "other", "start": 0, "end": 1, "text": "另一素材"}], 0, "other")
    with pytest.raises(PrecutMappingError) as error:
        preview(env, subtitle_revision=1)
    assert error.value.code == "E_PRECUT_ASSET"


def test_plan_event_failure_rolls_back_plan_head_idempotency_and_event(env, monkeypatch):
    original = env.ss.append_event

    def fail(*values, **kwargs):
        result = original(*values, **kwargs)
        if values[2] == "plan_proposed":
            raise RuntimeError("event failed")
        return result

    before = env.ss.events(env.sid)
    monkeypatch.setattr(env.ss, "append_event", fail)
    with pytest.raises(RuntimeError, match="event failed"):
        prepare_precut_plan(env.ss, env.sid, args(env))
    assert env.ss.current_plan(env.sid) is None
    assert env.ss._row(env.sid)["plan_revision"] == 0
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_plans")["n"] == 0
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_idempotency")["n"] == 0
    assert env.ss.events(env.sid) == before


def test_real_detector_to_dispatch_prepare_freezes_precut_request(env, monkeypatch):
    from jiuri.remix_audio_api import _detect_silence
    monkeypatch.setattr(document_module, "_detect_silence", _detect_silence)
    current = env.documents.detect(env.sid, env.asset["asset_id"], -35, .3, .1,
                                   env.doc["revision"], "real-detect")
    assert len(current["candidates"]) == 1
    current = env.documents.decide(env.sid, current["revision"],
                                   [{"candidate_id": current["candidates"][0]["candidate_id"], "decision": "accept"}], "real-accept")
    prepared = env.ss._dispatch(env.sid, "prepare_precut_plan", args(env, base_revision=current["revision"]), "run")
    assert prepared["ready"]
    request = env.ss._task_request(env.ss._row(env.sid), prepared["plan"], "render")
    assert request["type"] == "precut_render"
    assert request["precut"]["source_fingerprint"] == current["source_fingerprint"]
    assert request["precut"]["binding"]["revision"] == current["revision"]
    binding = prepared["plan"]["source"]["precut_binding"]
    assert request["precut"]["binding"] == {key: binding[key] for key in
        ("document_id", "revision", "asset_id", "source_duration")}
    assert [(shot["source_start_seconds"], shot["source_end_seconds"],
             shot["reference_start_seconds"], shot["reference_end_seconds"])
            for shot in request["inputs"]["shot_mapping"]] == [
        (keep["source_start_seconds"], keep["source_end_seconds"],
         keep["timeline_start_seconds"], keep["timeline_end_seconds"])
        for keep in binding["keep_ranges"]]
    frozen = deepcopy(request)
    binding["source_fingerprint"]["size_bytes"] += 1
    binding["revision"] += 1
    prepared["plan"]["shots"][0]["source_end_seconds"] += .1
    assert request == frozen


def test_public_task_post_requires_precut_confirmation_before_validation(precut_live):
    api = precut_live.api
    before = api.get("/api/v1/tasks")[1]["tasks"]
    status, body, _ = api.post("/api/v1/tasks", {"type": "precut_render"})
    assert status == 409
    assert body["detail"]["code"] == "E_PRECUT_CONFIRMATION_REQUIRED"
    assert api.get("/api/v1/tasks")[1]["tasks"] == before
