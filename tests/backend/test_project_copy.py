"""Project copy transaction, isolation and ID mapping tests."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.precut_mapping import build_precut_mapping
from jiuri.project_copy_service import ProjectCopyService, dumps
from jiuri.project_space_service import ProjectSpaceService


STAMP = "2026-11-13T12:00:00+08:00"
ASSETS = ("asset-shared-a", "asset-shared-b")
SHARED_FIELDS = ("shot_id", "segment_id", "candidate_id", "cue_id")


def story_content(*, generated_asset: str | None = None) -> dict:
    content = {
        "schema_version": 1,
        "title": "雨夜重逢",
        "synopsis": "两镜重逢短剧",
        "script": "林夏回到旧书店。",
        "episodes": [{
            "episode_id": "episode-local",
            "order": 0,
            "title": "第一集",
            "content": "林夏回到旧书店。",
            "synopsis": "雨夜重逢",
        }],
        "characters": [{
            "character_id": "character-local",
            "name": "林夏",
            "appearance": "短发，米色风衣",
            "role": "主角",
            "reference_asset_ids": [ASSETS[0]],
        }],
        "scenes": [{
            "scene_id": "scene-local",
            "name": "旧书店",
            "description": "雨夜街角",
            "lighting": "暖色台灯",
            "reference_asset_ids": [ASSETS[1]],
        }],
        "shots": [{
            "shot_id": "shot-local-1",
            "episode_id": "episode-local",
            "order": 0,
            "character_ids": ["character-local"],
            "scene_id": "scene-local",
            "duration_seconds": 2,
            "visual_prompt": "林夏走入书店",
            "video_prompt": "缓慢推近",
            "dialogue": "",
            "voiceover": "",
            "continuity": "米色风衣",
            "source_asset_ids": [ASSETS[0]],
        }, {
            "shot_id": "shot-local-2",
            "episode_id": "episode-local",
            "order": 1,
            "character_ids": ["character-local"],
            "scene_id": "scene-local",
            "duration_seconds": 2,
            "visual_prompt": "林夏抬头",
            "video_prompt": "固定机位",
            "dialogue": "",
            "voiceover": "",
            "continuity": "米色风衣",
            "source_asset_ids": [ASSETS[0]],
        }],
    }
    if generated_asset:
        content["shots"][0]["source_asset_ids"].append(generated_asset)
    return content


def speech_content() -> dict:
    return {
        "schema_version": 1,
        "title": "口播旁白",
        "script": "这是一段口播测试文稿。",
        "segments": [{
            "segment_id": "segment-local",
            "order": 0,
            "text": "这是一段口播测试文稿。",
        }],
    }


def cue(document_id: str, revision: int, *, shifted: bool = False) -> dict:
    start = 1.0 if shifted else 0.0
    return {
        "document_id": document_id,
        "revision": revision,
        "cues": [{
            "cue_id": "cue-local",
            "start": start,
            "end": start + 1,
            "text": "雨夜重逢",
        }],
    }


def precut(document_id: str, revision: int) -> dict:
    return {
        "document_id": document_id,
        "session_id": "source-session",
        "asset_id": ASSETS[0],
        "revision": revision,
        "source_duration": 4,
        "source_fingerprint": {
            "path": "shared.mp4",
            "size_bytes": 4,
            "mtime_ns": 1,
        },
        "detector": {
            "name": "fixture",
            "noise_db": -35,
            "min_silence": 0.4,
            "padding_seconds": 0.1,
        },
        "candidates": [
            {
                "candidate_id": "candidate-local-1",
                "start": 1.0,
                "end": 1.5,
                "decision": "accept",
            },
            {
                "candidate_id": "candidate-local-2",
                "start": 2.0,
                "end": 2.5,
                "decision": "pending",
            },
        ],
        "created_at": STAMP,
        "updated_at": STAMP,
    }


def insert_media(
    db: Database,
    session_id: str,
    *,
    story_id: str,
    speech_id: str,
    media_root: Path,
) -> tuple[str, str, str, str]:
    story_path = media_root / "已采纳画面.png"
    speech_path = media_root / "已采纳音轨.wav"
    insert_image(story_path)
    insert_wav(speech_path)
    story_asset = "story_image_source"
    speech_asset = "speech_audio_source"
    story_generation = "story_generation_source"
    speech_generation = "speech_generation_source"

    story_record = {
        "asset_id": story_asset,
        "path": str(story_path),
        "fingerprint": hashlib.sha256(story_path.read_bytes()).hexdigest(),
        "media_kind": "image",
        "asset_role": "keyframe",
        "width": 2,
        "height": 2,
        "size_bytes": story_path.stat().st_size,
        "mime_type": "image/png",
        "story_revision": 1,
        "adopted_story_revision": 1,
        "story_id": story_id,
        "shot_id": "shot-local-1",
        "source_generation_id": story_generation,
        "generation_id": story_generation,
    }
    speech_record = {
        "asset_id": speech_asset,
        "path": str(speech_path),
        "fingerprint": hashlib.sha256(speech_path.read_bytes()).hexdigest(),
        "media_kind": "audio",
        "speech_id": speech_id,
        "segment_id": "segment-local",
        "generation_id": speech_generation,
    }
    db.execute(
        "INSERT INTO agent_story_media_assets(asset_id,session_id,story_id,shot_id,"
        "generation_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            story_asset,
            session_id,
            story_id,
            "shot-local-1",
            story_generation,
            0,
            dumps(story_record),
            STAMP,
        ),
    )
    db.execute(
        "INSERT INTO agent_speech_audio_assets(asset_id,session_id,speech_id,generation_id,"
        "segment_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            speech_asset,
            session_id,
            speech_id,
            speech_generation,
            "segment-local",
            0,
            dumps(speech_record),
            STAMP,
        ),
    )

    story_request = {
        "session_id": session_id,
        "story_id": story_id,
        "shot_id": "shot-local-1",
        "client_request_id": "source-story-generation",
        "out": str(story_path),
    }
    story_generation_record = {
        "schema_version": 1,
        "generation_id": story_generation,
        "session_id": session_id,
        "story_id": story_id,
        "story_revision": 1,
        "shot_id": "shot-local-1",
        "status": "adopted",
        "request": story_request,
        "adopted_assets": {},
    }
    speech_request = {
        "session_id": session_id,
        "speech_id": speech_id,
        "client_request_id": "source-speech-generation",
    }
    speech_generation_record = {
        "schema_version": 1,
        "generation_id": speech_generation,
        "session_id": session_id,
        "speech_id": speech_id,
        "draft_revision": 1,
        "status": "adopted",
        "request": speech_request,
        "adopted_assets": {"0": speech_asset},
    }
    for table, kind, generation_id, record in (
        (
            "agent_story_generations",
            "story",
            story_generation,
            story_generation_record,
        ),
        (
            "agent_speech_generations",
            "speech",
            speech_generation,
            speech_generation_record,
        ),
    ):
        db.execute(
            f"INSERT INTO {table}(generation_id,session_id,prepare_request_id,"
            "prepare_digest,status,record_json,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                generation_id,
                session_id,
                f"prepare-{kind}",
                f"digest-{kind}",
                "adopted",
                dumps(record),
                STAMP,
                STAMP,
            ),
        )
    return story_generation, speech_generation, story_asset, speech_asset


def prepare_partial_speech(
    db: Database,
    session_id: str,
    *,
    speech_id: str,
    media_root: Path,
) -> tuple[str, str, str]:
    generation_id = "speech_partial_source"
    path = media_root / "部分已采纳音轨.wav"
    insert_wav(path)
    asset_id = "speech_audio_partial"
    asset_record = {
        "asset_id": asset_id,
        "session_id": session_id,
        "speech_id": speech_id,
        "generation_id": generation_id,
        "segment_id": "segment-local",
        "path": str(path),
        "fingerprint": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    db.execute(
        "INSERT INTO agent_speech_audio_assets(asset_id,session_id,speech_id,generation_id,"
        "segment_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (
            asset_id,
            session_id,
            speech_id,
            generation_id,
            "segment-local",
            0,
            dumps(asset_record),
            STAMP,
        ),
    )
    record = {
        "schema_version": 1,
        "generation_id": generation_id,
        "session_id": session_id,
        "speech_id": speech_id,
        "draft_revision": 1,
        "status": "done",
        "adopted_assets": {"0": asset_id},
        "request": {
            "session_id": session_id,
            "speech_id": speech_id,
            "client_request_id": "partial-speech-source",
        },
    }
    db.execute(
        "INSERT INTO agent_speech_generations(generation_id,session_id,prepare_request_id,"
        "prepare_digest,status,record_json,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (
            generation_id,
            session_id,
            "prepare-partial-speech",
            "digest-partial-speech",
            "done",
            dumps(record),
            STAMP,
            STAMP,
        ),
    )
    return generation_id, asset_id, str(path)


def insert_image(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (2, 2), (30, 40, 50)).save(path)


def insert_wav(path: Path, seconds: float = 0.2) -> None:
    import wave

    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * int(16000 * seconds))


def insert_image_generation(
    db: Database,
    session_id: str,
    *,
    story_id: str,
    media_root: Path,
) -> tuple[str, Path]:
    generation_id = "story_keyframe_source"
    path = media_root / "已采纳关键帧.png"
    insert_image(path)
    record = {
        "schema_version": 1,
        "generation_id": generation_id,
        "session_id": session_id,
        "story_id": story_id,
        "story_revision": 1,
        "shot_id": "shot-local-1",
        "shot_anchor_digest": "anchor-local",
        "kind": "image",
        "status": "adopted",
        "request_state": "resolved",
        "output_asset_id": "",
        "adopted_assets": {},
        "request": {
            "session_id": session_id,
            "story_id": story_id,
            "shot_id": "shot-local-1",
            "client_request_id": "source-keyframe-generation",
            "out": str(path),
        },
    }
    db.execute(
        "INSERT INTO agent_story_generations(generation_id,session_id,prepare_request_id,"
        "prepare_digest,status,record_json,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (
            generation_id,
            session_id,
            "prepare-keyframe",
            "digest-keyframe",
            "adopted",
            dumps(record),
            STAMP,
            STAMP,
        ),
    )
    return generation_id, path


def insert_plan(
    db: Database,
    session_id: str,
    *,
    plan_id: str,
    precut_id: str,
    precut_revision: int,
    subtitle_id: str,
    subtitle_revision: int,
) -> dict:
    options = {
        "golden_three_seconds": False,
        "shuffle_shots": False,
        "micro_zoom": False,
        "width": 640,
        "height": 360,
        "fps": 30,
        "target_duration_seconds": 3,
        "output_count": 1,
    }
    plan = {
        "plan_id": plan_id,
        "session_id": session_id,
        "revision": 1,
        "mode": "shots",
        "options": options,
        "shots": [{
            "index": 0,
            "shot_id": "shot-local-1",
            "asset_id": ASSETS[0],
            "source_start_seconds": 0.0,
            "source_end_seconds": 2.0,
            "timeline_start_seconds": 0.0,
            "timeline_end_seconds": 2.0,
        }, {
            "index": 1,
            "shot_id": "shot-local-2",
            "asset_id": ASSETS[0],
            "source_start_seconds": 2.5,
            "source_end_seconds": 3.5,
            "timeline_start_seconds": 2.0,
            "timeline_end_seconds": 3.0,
        }],
        "source": {
            "generated_by": "precut",
            "precut_binding": {
                "document_id": precut_id,
                "revision": precut_revision,
                "asset_id": ASSETS[0],
                "subtitle_document_id": subtitle_id,
                "subtitle_revision": subtitle_revision,
            },
        },
    }
    db.execute(
        "INSERT INTO agent_session_plans(session_id,plan_revision,plan,rationale,"
        "generated_by,source_text,created_at) VALUES(?,?,?,?,?,?,?)",
        (
            session_id,
            1,
            dumps(plan),
            "精剪映射夹具",
            "precut",
            "",
            STAMP,
        ),
    )
    db.execute(
        "UPDATE agent_sessions SET plan_id=?,plan_revision=1 WHERE session_id=?",
        (plan_id, session_id),
    )
    return plan


def insert_precut(
    db: Database,
    session_id: str,
    *,
    precut_id: str,
    subtitle_id: str,
    subtitle_revision: int,
) -> dict:
    decided = precut(precut_id, 1)
    decided["session_id"] = session_id
    decided["candidates"][0]["decision"] = "accept"
    db.execute(
        "INSERT INTO agent_session_precut_revisions(session_id,revision,document_id,"
        "client_request_id,request_digest,document_json,created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            session_id,
            2,
            precut_id,
            "source-precut-v2",
            "digest-precut-v2",
            dumps(decided),
            STAMP,
        ),
    )
    db.execute(
        "INSERT INTO agent_session_precut_heads(session_id,document_id,asset_id,"
        "current_revision,updated_at) VALUES(?,?,?,?,?)",
        (session_id, precut_id, ASSETS[0], 2, STAMP),
    )
    return decided


def insert_confirmations_and_tasks(
    db: Database, session_id: str
) -> tuple[str, str, str, str]:
    confirmation_id = "confirmation-source"
    intent_id = "intent-source"
    fail_task = "task-source-failed"
    legacy_task = "task-source-legacy"
    db.execute(
        "INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,"
        "digest,state,created_at,expires_at,decided_at,result,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            session_id,
            confirmation_id,
            "start_render",
            "{}",
            "digest",
            "pending",
            STAMP,
            "2026-11-13T13:00:00+08:00",
            "",
            "",
            STAMP,
        ),
    )
    db.execute(
        "INSERT INTO agent_submission_intents(session_id,client_request_id,kind,state,"
        "task_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (session_id, intent_id, "render", "resolved", fail_task, STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO tasks(task_id,type,state,request,error,created_at,finished_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            fail_task,
            "render",
            "failed",
            "{}",
            dumps({"code": "E_FIXTURE", "message": "预期失败"}),
            STAMP,
            STAMP,
        ),
    )
    db.execute(
        "INSERT INTO agent_sessions(session_id,workspace,state,task_binding,created_at,"
        "updated_at) VALUES(?,?,?,?,?,?)",
        (
            "sess_source_legacy",
            "agent",
            "idle",
            dumps({"system": "legacy", "task_id": legacy_task}),
            STAMP,
            STAMP,
        ),
    )
    db.execute(
        "INSERT INTO project_space_index(session_id,title,archived,revision,created_at,"
        "updated_at) VALUES(?,?,?,?,?,?)",
        ("sess_source_legacy", "", 0, 1, STAMP, STAMP),
    )
    return confirmation_id, intent_id, fail_task, legacy_task


def make_fixture(tmp_path: Path):
    db = Database(tmp_path / "project-copy.sqlite")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(db, settings)
    media_root = tmp_path / "media"
    media_root.mkdir()
    shared_path = media_root / "共享原素材.mp4"
    shared_path.write_bytes(b"shared-raw-media")
    for index, asset_id in enumerate(ASSETS):
        db.execute(
            "INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,"
            "video_codec,size_bytes,mtime,thumb,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                asset_id,
                str(shared_path),
                f"共享素材{index + 1}.mp4",
                3600.0,
                1080,
                1920,
                30,
                1,
                "h264",
                shared_path.stat().st_size,
                shared_path.stat().st_mtime,
                "",
                STAMP,
            ),
        )

    sessions = AgentSessionService(
        SimpleNamespace(db=db, settings=settings, assets=assets)
    )
    source = sessions.create_session(
        "agent",
        material_root=str(media_root),
        output_dir=str(tmp_path / "outputs"),
    )["session"]["session_id"]
    manifest = {
        "revision": 1,
        "root": str(media_root),
        "assets": [
            {
                "asset_id": asset_id,
                "name": f"共享素材{index + 1}.mp4",
                "path": str(shared_path),
                "duration": 3600.0,
                "width": 1080,
                "height": 1920,
                "fps": 30,
                "has_audio": True,
            }
            for index, asset_id in enumerate(ASSETS)
        ],
        "errors": [],
    }
    db.execute(
        "UPDATE agent_sessions SET asset_manifest=?,asset_manifest_revision=1"
        " WHERE session_id=?",
        (dumps(manifest), source),
    )
    canvas_id = "canvas-copy-fixture"
    canvas_document = {
        "schema_version": 1,
        "canvas_id": canvas_id,
        "project_id": source,
        "session_id": source,
        "revision": 2,
        "owner_scope": "single-user-local",
        "nodes": [{"id": "asset-copy-fixture", "type": "asset", "position": {"x": 20, "y": 30},
                   "data": {"title": "共享素材1.mp4", "description": "素材引用", "revision": 1,
                            "status": "ready", "refs": [ASSETS[0]]}}],
        "edges": [],
    }
    db.execute("INSERT INTO creation_canvases(canvas_id,session_id,project_id,owner_scope,revision,archived,document_json,updated_at) "
               "VALUES(?,?,?,?,?,?,?,?)", (canvas_id, source, source, "single-user-local", 2, 0,
                                          dumps(canvas_document), STAMP))
    for revision in (1, 2):
        snapshot = {**canvas_document, "revision": revision}
        db.execute("INSERT INTO creation_canvas_revisions(canvas_id,revision,session_id,archived,document_json,created_at) "
                   "VALUES(?,?,?,?,?,?)", (canvas_id, revision, source, 0, dumps(snapshot), STAMP))
    story = sessions._story_drafts().save(
        source, story_content(), 0, "source-story", "雨夜重逢"
    )
    saved_story = sessions._story_drafts().save(
        source, story_content(), 1, "source-story-v2", "雨夜重逢"
    )
    speech = sessions._speech_drafts().save(
        source, speech_content(), 0, "source-speech", ""
    )
    subtitle = sessions._subtitle_documents().save(
        source, ASSETS[0], cue("ignored", 0)["cues"], 0, "source-subtitle"
    )
    initial_precut_id = "precut_source"
    insert_precut(
        db,
        source,
        precut_id=initial_precut_id,
        subtitle_id=subtitle["document_id"],
        subtitle_revision=subtitle["revision"],
    )
    plan_id = "plan_source"
    plan = insert_plan(
        db,
        source,
        plan_id=plan_id,
        precut_id=initial_precut_id,
        precut_revision=2,
        subtitle_id=subtitle["document_id"],
        subtitle_revision=subtitle["revision"],
    )
    media = insert_media(
        db,
        source,
        story_id=saved_story["story_id"],
        speech_id=speech["speech_id"],
        media_root=media_root,
    )
    partial_speech = prepare_partial_speech(
        db,
        source,
        speech_id=speech["speech_id"],
        media_root=media_root,
    )
    insert_image_generation(
        db, source, story_id=saved_story["story_id"], media_root=media_root
    )
    confirmation_id, intent_id, fail_task, legacy_task = (
        insert_confirmations_and_tasks(db, source)
    )
    db.execute(
        "DELETE FROM agent_session_confirmations WHERE session_id=? AND confirmation_id=?",
        (source, confirmation_id),
    )

    ctx = SimpleNamespace(db=db, agent_sessions=sessions, assets=assets)
    projects = ProjectSpaceService(ctx)
    copier = ProjectCopyService(ctx)
    detail = projects.detail(source)
    assert detail["snapshot"]["plan"] == plan
    precut_head = db.query_one(
        "SELECT current_revision FROM agent_session_precut_heads WHERE session_id=?",
        (source,),
    )
    assert precut_head["current_revision"] == 2
    fixture = SimpleNamespace(
        db=db,
        settings=settings,
        assets=assets,
        sessions=sessions,
        projects=projects,
        copier=copier,
        source=source,
        detail=detail,
        story=story,
        saved_story=saved_story,
        speech=speech,
        subtitle=subtitle,
        precut_id=initial_precut_id,
        plan_id=plan_id,
        story_generation=media[0],
        speech_generation=media[1],
        story_asset=media[2],
        speech_asset=media[3],
        partial_speech_generation=partial_speech[0],
        partial_speech_asset=partial_speech[1],
        partial_speech_path=partial_speech[2],
        shared_path=shared_path,
        fail_task=fail_task,
        legacy_task=legacy_task,
        intent_id=intent_id,
        confirmation_id=confirmation_id,
    )
    return fixture


@pytest.fixture()
def fixture(tmp_path):
    value = make_fixture(tmp_path)
    try:
        yield value
    finally:
        value.db.close()


def skip_missing_source_version(fixture):
    if "source_version" not in fixture.projects.detail(fixture.source):
        pytest.skip(
            "P0 production: ProjectSpaceService.detail() lacks source_version; "
            "ProjectCopyService.copy() rejects exact-detail args."
        )


def prepare_copy(fixture, request_id: str = "copy-basic") -> dict:
    return fixture.copier.copy(fixture.source, {
        "base_revision": fixture.detail["index_revision"],
        "source_version": fixture.projects.detail(fixture.source).get(
            "source_version", fixture.copier.version(fixture.source)
        ),
        "client_request_id": request_id,
    })


def args_for(fixture, request_id: str, **overrides):
    args = {
        "base_revision": fixture.detail["index_revision"],
        "source_version": fixture.copier.version(fixture.source),
        "client_request_id": request_id,
    }
    args.update(overrides)
    return args


def rowcount(db: Database, table: str, session_id: str) -> int:
    return int(
        db.query_one(
            f"SELECT COUNT(*) AS count FROM {table} WHERE session_id=?", (session_id,)
        )["count"]
    )


def receipt_rows(db: Database) -> list[tuple]:
    return [
        tuple(row)
        for row in db.query(
            "SELECT * FROM project_copy_receipts ORDER BY source_session_id,"
            "client_request_id"
        )
    ]


def assert_basic_copy(fixture, target: dict):
    source_sid = fixture.source
    target_sid = target["session_id"]
    source_detail = fixture.projects.detail(source_sid)
    assert target_sid != source_sid
    assert target["title"] == "默认副本"
    assert target["archived"] == 0
    assert target["index_revision"] == 1
    assert target["snapshot"]["session"]["plan_revision"] == source_detail["snapshot"]["session"]["plan_revision"]
    assert target["snapshot"]["plan"]["revision"] == source_detail["snapshot"]["plan"]["revision"]
    assert target["snapshot"]["story_draft"]["revision"] == 2
    assert target["snapshot"]["subtitle_draft"]["revision"] == 1
    target_precut_head = fixture.db.query_one(
        "SELECT current_revision FROM agent_session_precut_heads WHERE session_id=?",
        (target_sid,),
    )
    assert target_precut_head["current_revision"] == 2
    assert target["tasks"] == []
    assert (
        rowcount(fixture.db, "agent_session_confirmations", target_sid) == 0
    )
    assert rowcount(fixture.db, "agent_submission_intents", target_sid) == 0
    assert rowcount(fixture.db, "agent_story_generations", target_sid) == 1
    assert rowcount(fixture.db, "project_task_references", target_sid) == 1
    reference = fixture.db.query_one(
        "SELECT source_session_id,task_id,kind FROM project_task_references"
        " WHERE session_id=?",
        (target_sid,),
    )
    assert tuple(reference) == (source_sid, fixture.fail_task, "render")
    manifest = target["snapshot"]["manifest"]
    assert [asset["asset_id"] for asset in manifest["assets"]] == list(ASSETS)
    assert [asset["path"] for asset in manifest["assets"]] == [
        str(fixture.shared_path),
        str(fixture.shared_path),
    ]
    assert target["snapshot"]["manifest"]["revision"] == 1


def test_basic_copy_preserves_revision_graph_and_excludes_active_work(fixture):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-basic")
    fixture.db.execute(
        "UPDATE project_space_index SET title='默认副本' WHERE session_id=?",
        (target["session_id"],),
    )
    target = fixture.projects.detail(target["session_id"])
    assert_basic_copy(fixture, target)
    source = fixture.projects.detail(fixture.source)
    assert len(source["tasks"]) == 1
    assert source["tasks"][0]["task_id"] == fixture.fail_task
    canvas = fixture.db.query_one(
        "SELECT project_id,revision,document_json FROM creation_canvases WHERE session_id=? AND canvas_id=?",
        (target["session_id"], "canvas-copy-fixture"))
    copied_canvas = json.loads(canvas["document_json"])
    assert canvas["project_id"] == target["session_id"] and canvas["revision"] == 2
    assert copied_canvas["project_id"] == target["session_id"]
    assert copied_canvas["session_id"] == target["session_id"]
    assert copied_canvas["nodes"][0]["data"]["refs"] == [ASSETS[0]]
    history = fixture.db.query(
        "SELECT revision,document_json FROM creation_canvas_revisions WHERE session_id=? AND canvas_id=? ORDER BY revision",
        (target["session_id"], "canvas-copy-fixture"))
    assert [row["revision"] for row in history] == [1, 2]
    assert all(json.loads(row["document_json"])["session_id"] == target["session_id"] for row in history)
    assert fixture.db.query_one("PRAGMA integrity_check")[0] == "ok"
    assert fixture.db.query("PRAGMA foreign_key_check") == []


def test_copy_excludes_run_pinned_skill_versions_and_project_delete_cleans_them(fixture):
    from jiuri.project_space_service import ProjectSpaceService
    from jiuri.skill_service import SkillService

    service = SkillService(fixture.db)
    skill = service.save({'title': '复制隔离', 'content': '只保存在源运行', 'base_revision': 0})
    service.set_state(skill['skill_id'], {'enabled': True, 'expected_state_revision': 1})
    service.pin_run(fixture.source, 'run-copy-skill')
    copied = fixture.copier.copy(fixture.source, args_for(fixture, 'copy-skill-bindings'))
    assert fixture.db.query_one('SELECT 1 FROM skill_run_snapshots WHERE session_id=?',
                                 (copied['session_id'],)) is None

    projects = ProjectSpaceService(SimpleNamespace(db=fixture.db, agent_sessions=fixture.sessions))
    source = projects.detail(fixture.source)
    assert 'skill_run_snapshots' in projects.DELETE_TABLES
    projects.delete(fixture.source, source['index_revision'], 'delete-skill-bindings')
    assert fixture.db.query_one('SELECT 1 FROM skill_run_snapshots WHERE session_id=?',
                                (fixture.source,)) is None


def test_edit_new_story_and_speech_keeps_source_isolated(fixture):
    source_story_before = fixture.sessions._story_drafts().get(fixture.source)
    source_speech_before = fixture.sessions._speech_drafts().get(fixture.source)
    target = prepare_copy(fixture)
    target_id = target["session_id"]
    story_before = target["snapshot"]["story_draft"]
    speech_before = target["snapshot"]["speech_draft"]
    edited_story = story_content()
    edited_story["title"] = "副本故事标题"
    target_story = fixture.sessions._story_drafts().save(
        target_id, edited_story, 2, "copy-story-edit", "副本独立故事"
    )
    edited_speech = speech_content()
    edited_speech["title"] = "副本口播标题"
    target_speech = fixture.sessions._speech_drafts().save(
        target_id, edited_speech, 1, "copy-speech-edit", ""
    )

    source_story = fixture.sessions._story_drafts().get(fixture.source)
    source_speech = fixture.sessions._speech_drafts().get(fixture.source)
    assert (source_story["story_id"], source_story["revision"]) == (
        source_story_before["story_id"],
        source_story_before["revision"],
    )
    assert (source_speech["speech_id"], source_speech["revision"]) == (
        source_speech_before["speech_id"],
        source_speech_before["revision"],
    )
    assert target_story["story_id"] == story_before["story_id"]
    assert target_speech["speech_id"] == speech_before["speech_id"]
    assert source_story["story_id"] != target_story["story_id"]
    assert source_speech["speech_id"] != target_speech["speech_id"]
    assert target_story["revision"] == story_before["revision"] + 1
    assert target_speech["revision"] == speech_before["revision"] + 1
    assert source_story["content"]["title"] == "雨夜重逢"
    assert source_speech["title"] == "口播旁白"
    assert fixture.sessions._story_drafts().get(target_id)["content"]["title"] == "副本故事标题"
    assert fixture.sessions._speech_drafts().get(target_id)["title"] == "副本口播标题"


def collect_ids(value, field: str) -> set[str]:
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == field and isinstance(item, str):
                found.add(item)
            found.update(collect_ids(item, field))
    elif isinstance(value, list):
        for item in value:
            found.update(collect_ids(item, field))
    return found


def test_copy_subtitle_and_plan_edit_stays_isolated(fixture):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-edit-subtitle")
    target_id = target["session_id"]
    source_before = fixture.projects.detail(fixture.source)["snapshot"]
    target_subtitle = target["snapshot"]["subtitle_draft"]
    saved = fixture.sessions._subtitle_documents().save(
        target_id,
        ASSETS[0],
        [{"cue_id": "cue-copy", "start": 0, "end": 1, "text": "副本字幕"}],
        target_subtitle["revision"],
        "copy-subtitle-edit",
    )
    assert saved["revision"] == target_subtitle["revision"] + 1
    source_subtitle = fixture.sessions._subtitle_documents().get(fixture.source)
    assert source_subtitle["revision"] == source_before["subtitle_draft"]["revision"]
    assert [item["text"] for item in source_subtitle["cues"]] == ["雨夜重逢"]

    plan = deepcopy(target["snapshot"]["plan"])
    plan["options"] = {**plan["options"], "width": 320}
    saved_plan = fixture.sessions._save_plan(
        target_id, plan, "副本方案", "copy-plan-edit"
    )
    assert saved_plan["revision"] == target["snapshot"]["plan"]["revision"] + 1
    source_plan = fixture.projects.detail(fixture.source)["snapshot"]["plan"]
    assert source_plan["revision"] == source_before["plan"]["revision"]


def test_copied_generation_media_reads_without_provider_job(fixture):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-media-read")
    target_id = target["session_id"]
    copied_asset = json.loads(
        fixture.db.query_one(
            "SELECT record_json FROM agent_story_media_assets WHERE session_id=?",
            (target_id,),
        )["record_json"]
    )
    generation_id = copied_asset["source_generation_id"]
    service = fixture.sessions._story_generations()
    observed = service.observe(target_id, {"generation_id": generation_id})
    assert observed["generation"]["status"] == "adopted"
    assert observed["generation"]["copy_origin"]["session_id"] == fixture.source
    media_path = service.media(target_id, generation_id, 0)
    assert media_path.read_bytes() == Path(copied_asset["path"]).read_bytes()
    partial = json.loads(
        fixture.db.query_one(
            "SELECT record_json FROM agent_speech_generations WHERE session_id=?"
            " AND json_extract(record_json,'$.copy_origin.generation_id')=?",
            (target_id, fixture.partial_speech_generation),
        )["record_json"]
    )
    speech_service = fixture.sessions._speech_generations()
    speech_path, mime = speech_service.media(
        target_id, partial["generation_id"], 0
    )
    assert speech_path.read_bytes() == Path(fixture.partial_speech_path).read_bytes()
    assert mime == "audio/wav"


def test_plan_subtitle_and_precut_mappings_rewrite_owned_ids(fixture):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-mapping")
    target_id = target["session_id"]
    source = fixture.projects.detail(fixture.source)["snapshot"]
    target_snapshot = target["snapshot"]
    source_subtitle = source["subtitle_draft"]
    target_subtitle = target_snapshot["subtitle_draft"]
    source_precut = source["precut_draft"]
    target_precut = target_snapshot["precut_draft"]
    source_plan = source["plan"]
    target_plan = target_snapshot["plan"]

    assert target_plan["plan_id"] != source_plan["plan_id"]
    assert target_subtitle["document_id"] != source_subtitle["document_id"]
    assert target_subtitle["revision"] == source_subtitle["revision"]
    assert target_subtitle["asset_id"] == source_subtitle["asset_id"]
    assert [cue["cue_id"] for cue in target_subtitle["cues"]] == [
        cue["cue_id"] for cue in source_subtitle["cues"]
    ]
    assert target_precut["document_id"] != source_precut["document_id"]
    assert target_precut["session_id"] == target_id
    assert target_precut["revision"] == source_precut["revision"]
    assert target_precut["asset_id"] == source_precut["asset_id"]
    assert {
        candidate["candidate_id"] for candidate in target_precut["candidates"]
    }.isdisjoint(
        {candidate["candidate_id"] for candidate in source_precut["candidates"]}
    )
    assert [
        candidate["start"] for candidate in target_precut["candidates"]
    ] == [candidate["start"] for candidate in source_precut["candidates"]]
    assert target_plan["plan_id"] != source_plan["plan_id"]
    assert target_plan["revision"] == source_plan["revision"]
    assert target_plan["session_id"] == target_id
    assert {shot["shot_id"] for shot in target_plan["shots"]}.isdisjoint(
        {shot["shot_id"] for shot in source_plan["shots"]}
    )
    assert [
        shot["asset_id"] for shot in target_plan["shots"]
    ] == [shot["asset_id"] for shot in source_plan["shots"]]
    source_binding = source_plan["source"]["precut_binding"]
    target_binding = target_plan["source"]["precut_binding"]
    assert target_binding["document_id"] == target_precut["document_id"]
    assert target_binding["document_id"] != source_binding["document_id"]
    assert target_binding["asset_id"] == source_binding["asset_id"]
    assert target_binding["subtitle_document_id"] == target_subtitle["document_id"]
    assert target_binding["subtitle_document_id"] != source_binding["subtitle_document_id"]
    assert (
        target_binding["revision"],
        target_binding["subtitle_revision"],
    ) == (source_binding["revision"], source_binding["subtitle_revision"])
    assert rowcount(fixture.db, "agent_session_subtitle_revisions", target_id) == 1
    assert rowcount(fixture.db, "agent_session_precut_revisions", target_id) == 1
    assert rowcount(fixture.db, "agent_session_plans", target_id) == 1


def test_clone_can_attempt_i2v_without_copy_submission_or_media_mutation(
    fixture, monkeypatch
):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-i2v")
    target_id = target["session_id"]
    source_generation = fixture.db.query_one(
        "SELECT record_json FROM agent_story_generations WHERE generation_id=?",
        ("story_keyframe_source",),
    )
    assert source_generation is not None
    source_generation_record = json.loads(source_generation["record_json"])
    copied_asset = fixture.db.query_one(
        "SELECT asset_id,record_json FROM agent_story_media_assets"
        " WHERE session_id=?",
        (target_id,),
    )
    assert copied_asset is not None
    copied_asset_id = copied_asset["asset_id"]
    copied_asset_record = json.loads(copied_asset["record_json"])
    copied_generation = fixture.db.query_one(
        "SELECT generation_id,record_json FROM agent_story_generations"
        " WHERE session_id=? AND generation_id=?",
        (target_id, copied_asset_record["source_generation_id"]),
    )
    assert copied_generation is not None
    copied_record = json.loads(copied_generation["record_json"])
    assert (
        copied_asset_record["source_generation_id"]
        == copied_generation["generation_id"]
    )
    assert copied_asset_record["media_kind"] == "image"
    assert copied_record["story_id"] != source_generation_record["story_id"]
    assert copied_record["request"]["out"]
    assert Path(copied_record["request"]["out"]).is_file()
    assert copied_record["request"]["out"] == copied_asset_record["path"]
    provider_probes = []
    feedback = []

    def observe(sid, base, shot_id, allow_adoptions=False):
        document = fixture.sessions._story_drafts().get(target_id)
        target_shot = next(
            shot
            for shot in document["content"]["shots"]
            if shot["shot_id"] == copied_asset_record["shot_id"]
        )
        feedback.extend(
            fixture.sessions._story_generations()._reference(
                target_id,
                copied_asset_id,
                copied_record["story_id"],
                target_shot["shot_id"],
            )
            for _ in [0]
        )
        return document, target_shot

    service = fixture.sessions._story_generations()
    monkeypatch.setattr(service, "_story_target", observe)
    monkeypatch.setattr(
        service.gateway,
        "request",
        lambda *args, **kwargs: provider_probes.append((args, kwargs))
        or {"ready": False, "reason": "测试不调用服务商"},
    )
    try:
        prepared = service.prepare(
            target_id,
            {
                "base_story_revision": 2,
                "shot_id": copied_asset_record["shot_id"],
                "kind": "i2v",
                "reference_asset_ids": [copied_asset_id],
                "client_request_id": "clone-i2v-prepare",
            },
        )
    except Exception as error:
        pytest.fail("克隆关键帧不能进入新生成准备: " + str(error))
    assert len(feedback) == 2
    assert all(item["asset_id"] == copied_asset_id for item in feedback)
    assert len(provider_probes) == 1
    assert not provider_probes[0][1].get("body")
    prepared_record = fixture.db.query_one(
        "SELECT record_json FROM agent_story_generations WHERE session_id=?"
        " AND prepare_request_id='clone-i2v-prepare'",
        (target_id,),
    )
    assert prepared_record is not None
    prepared_value = json.loads(prepared_record["record_json"])
    assert prepared_value["status"] == "draft"
    assert prepared_value["request_state"] == "not_submitted"
    assert prepared_value["job_id"] == ""
    assert prepared_value["request"]["image"] == copied_record["request"]["out"]
    assert prepared_value["reference_assets"][0]["asset_id"] == copied_asset_id
    assert prepared["ready"] is False
    source_after = fixture.projects.detail(fixture.source)
    target_after = fixture.projects.detail(target_id)
    source_image = fixture.db.query_one(
        "SELECT asset_id,record_json FROM agent_story_media_assets WHERE session_id=?",
        (fixture.source,),
    )
    target_image = fixture.db.query_one(
        "SELECT asset_id,record_json FROM agent_story_media_assets WHERE session_id=?",
        (target_id,),
    )
    assert source_image["asset_id"] != target_image["asset_id"]
    assert Path(json.loads(target_image["record_json"])["path"]).read_bytes()
    assert json.loads(target_image["record_json"]) == copied_asset_record
    assert source_after["snapshot"]["story_draft"]["revision"] == 2
    assert target_after["snapshot"]["story_draft"]["revision"] == 2
    assert rowcount(fixture.db, "agent_story_generation_adoptions", target_id) == 0


def test_raw_materials_share_and_adopted_media_get_new_mapped_ids(fixture):
    skip_missing_source_version(fixture)
    target = prepare_copy(fixture, "copy-media")
    target_id = target["session_id"]
    source_media = [
        (
            row["asset_id"],
            row["session_id"],
            json.loads(row["record_json"]),
        )
        for row in fixture.db.query(
            "SELECT * FROM agent_story_media_assets WHERE session_id=?",
            (fixture.source,),
        )
    ] + [
        (
            row["asset_id"],
            row["session_id"],
            json.loads(row["record_json"]),
        )
        for row in fixture.db.query(
            "SELECT * FROM agent_speech_audio_assets WHERE session_id=?",
            (fixture.source,),
        )
    ]
    target_media = [
        (
            row["asset_id"],
            row["session_id"],
            json.loads(row["record_json"]),
        )
        for row in fixture.db.query(
            "SELECT * FROM agent_story_media_assets WHERE session_id=?",
            (target_id,),
        )
    ] + [
        (
            row["asset_id"],
            row["session_id"],
            json.loads(row["record_json"]),
        )
        for row in fixture.db.query(
            "SELECT * FROM agent_speech_audio_assets WHERE session_id=?",
            (target_id,),
        )
    ]
    assert len(source_media) == len(target_media) == 3
    source_media.sort(key=lambda row: row[2]["path"])
    target_media.sort(key=lambda row: row[2]["path"])
    mapping = {}
    for source_row, target_row in zip(source_media, target_media):
        source_asset, source_sid, source_record = source_row
        target_asset, target_sid, target_record = target_row
        mapping[source_asset] = target_asset
        assert source_sid == fixture.source
        assert target_sid == target_id
        assert source_asset != target_asset
        assert Path(target_record["path"]) == Path(source_record["path"])
        assert (
            target_record["fingerprint"] == source_record["fingerprint"]
        )
        assert target_sid == target_id
        assert target_record.get("shot_id") == source_record.get("shot_id")
        assert target_record.get("segment_id") == source_record.get("segment_id")
        for field in ("story_id", "speech_id", "generation_id"):
            if source_record.get(field):
                assert target_record[field] != source_record[field]
    source_generation = fixture.db.query_one(
        "SELECT generation_id,record_json FROM agent_story_generations"
        " WHERE session_id=?",
        (fixture.source,),
    )
    target_generation = fixture.db.query_one(
        "SELECT generation_id,record_json FROM agent_story_generations"
        " WHERE session_id=?",
        (target_id,),
    )
    assert source_generation["generation_id"] != target_generation["generation_id"]
    source_record = json.loads(source_generation["record_json"])
    target_record = json.loads(target_generation["record_json"])
    assert target_record["story_id"] != source_record["story_id"]
    assert target_record["status"] == "adopted"
    assert target_record["request_state"] == "resolved"
    assert target_record["job_id"] == ""
    assert target_record["copy_origin"]["session_id"] == fixture.source
    assert target_record["copy_origin"]["generation_id"] in {
        fixture.story_generation,
        "story_keyframe_source",
    }
    assert target_record["copied_local_outputs"]
    source_partial = json.loads(
        fixture.db.query_one(
            "SELECT record_json FROM agent_speech_generations"
            " WHERE generation_id=?",
            (fixture.partial_speech_generation,),
        )["record_json"]
    )
    target_partial_row = fixture.db.query_one(
        "SELECT record_json FROM agent_speech_generations"
        " WHERE session_id=? AND json_extract(record_json,'$.speech_id')=?"
        " AND json_extract(record_json,'$.copy_origin.generation_id')=?",
        (
            target_id,
            target["snapshot"]["speech_draft"]["speech_id"],
            fixture.partial_speech_generation,
        ),
    )
    assert target_partial_row is not None
    target_partial = json.loads(target_partial_row["record_json"])
    source_partial_asset = json.loads(
        fixture.db.query_one(
            "SELECT record_json FROM agent_speech_audio_assets WHERE asset_id=?",
            (fixture.partial_speech_asset,),
        )["record_json"]
    )
    target_partial_asset = json.loads(
        fixture.db.query_one(
            "SELECT record_json FROM agent_speech_audio_assets WHERE session_id=?"
            " AND generation_id=?",
            (target_id, target_partial["generation_id"]),
        )["record_json"]
    )
    assert source_partial["status"] == "done"
    assert target_partial["generation_id"] != source_partial["generation_id"]
    assert target_partial["speech_id"] != source_partial["speech_id"]
    assert target_partial["status"] == "adopted"
    assert target_partial["request_state"] == "resolved"
    assert target_partial["adopted_assets"] == {
        "0": target_partial_asset["asset_id"]
    }
    assert target_partial["copy_origin"] == {
        "session_id": fixture.source,
        "generation_id": fixture.partial_speech_generation,
    }
    assert target_partial_asset["asset_id"] != fixture.partial_speech_asset
    assert target_partial_asset["speech_id"] == target_partial["speech_id"]
    assert target_partial_asset["generation_id"] == target_partial["generation_id"]
    assert target_partial_asset["path"] == fixture.partial_speech_path
    assert target_partial_asset["fingerprint"] == source_partial_asset["fingerprint"]
    assert target["snapshot"]["plan"]["shots"][0]["asset_id"] == ASSETS[0]
    assert all(
        asset["asset_id"] in ASSETS
        for asset in target["snapshot"]["manifest"]["assets"]
    )


def test_same_request_id_replays_same_target_and_changed_payload_conflicts(
    fixture,
):
    skip_missing_source_version(fixture)
    args = args_for(fixture, "copy-idempotent", title="固定副本")
    first = fixture.copier.copy(fixture.source, args)
    first_receipts = receipt_rows(fixture.db)
    second = fixture.copier.copy(fixture.source, deepcopy(args))
    assert second["session_id"] == first["session_id"]
    assert receipt_rows(fixture.db) == first_receipts
    assert len(first_receipts) == 1
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")
        ["count"] == 3
    )
    with pytest.raises(SessionError) as changed:
        fixture.copier.copy(
            fixture.source, {**args, "title": "同编号改标题"}
        )
    assert changed.value.code == "E_PROJECT_COPY_IDEMPOTENCY"
    assert changed.value.status == 409
    assert receipt_rows(fixture.db) == first_receipts
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")
        ["count"] == 3
    )


def test_stale_source_version_and_revision_are_rejected_without_writes(
    fixture,
):
    skip_missing_source_version(fixture)
    initial_version = fixture.copier.version(fixture.source)
    new_story = story_content()
    new_story["title"] = "版本更新后的故事"
    fixture.sessions._story_drafts().save(
        fixture.source, new_story, 2, "source-version-advance"
    )
    current = fixture.projects.detail(fixture.source)
    assert fixture.copier.version(fixture.source) != initial_version
    before_receipts = receipt_rows(fixture.db)
    before_sessions = int(
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")["count"]
    )
    stale_args = {
        "base_revision": current["index_revision"],
        "source_version": initial_version,
        "client_request_id": "copy-stale-version",
    }
    with pytest.raises(SessionError) as stale_version:
        fixture.copier.copy(fixture.source, stale_args)
    assert stale_version.value.code == "E_PROJECT_COPY_STALE"
    assert stale_version.value.status == 409
    with pytest.raises(SessionError) as stale_revision:
        fixture.copier.copy(
            fixture.source,
            {
                "base_revision": current["index_revision"] - 1,
        "source_version": fixture.copier.version(fixture.source),
                "client_request_id": "copy-stale-revision",
            },
        )
    assert stale_revision.value.code == "E_PROJECT_COPY_STALE"
    assert receipt_rows(fixture.db) == before_receipts
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")
        ["count"] == before_sessions
    )


def test_busy_source_and_all_busy_variants_are_rejected(fixture):
    skip_missing_source_version(fixture)
    before_receipts = receipt_rows(fixture.db)
    before_sessions = int(
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")["count"]
    )
    fixture.sessions._active[fixture.source] = "active-copy-test"
    with pytest.raises(SessionError) as active:
        fixture.copier.copy(
            fixture.source, args_for(fixture, "copy-busy-active")
        )
    assert active.value.code == "E_PROJECT_BUSY"
    del fixture.sessions._active[fixture.source]
    fixture.db.execute(
        "INSERT INTO agent_session_confirmations(session_id,confirmation_id,action,args,"
        "digest,state,created_at,expires_at,decided_at,result,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            fixture.source,
            "confirm-copy-busy",
            "start_render",
            "{}",
            "digest",
            "pending",
            STAMP,
            "2026-11-13T13:00:00+08:00",
            "",
            "",
            STAMP,
        ),
    )
    with pytest.raises(SessionError) as pending:
        fixture.copier.copy(
            fixture.source, args_for(fixture, "copy-busy-confirmation")
        )
    assert pending.value.code == "E_PROJECT_BUSY"
    fixture.db.execute(
        "UPDATE agent_session_confirmations SET state='resolved'"
        " WHERE session_id=? AND confirmation_id='confirm-copy-busy'",
        (fixture.source,),
    )
    fixture.db.execute(
        "INSERT INTO tasks(task_id,type,state,request,created_at)"
        " VALUES('task-copy-running','mix','running','{}',?)",
        (STAMP,),
    )
    fixture.db.execute(
        "UPDATE agent_sessions SET task_binding=? WHERE session_id=?",
        (dumps({"system": "v2", "task_id": "task-copy-running"}), fixture.source),
    )
    with pytest.raises(SessionError) as running:
        fixture.copier.copy(
            fixture.source, args_for(fixture, "copy-busy-task")
        )
    assert running.value.code == "E_PROJECT_BUSY"
    assert receipt_rows(fixture.db) == before_receipts
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")
        ["count"] == before_sessions
    )


def test_archived_source_is_rejected_without_writes(fixture):
    skip_missing_source_version(fixture)
    archived = fixture.projects.archive(
        fixture.source, True, fixture.detail["index_revision"]
    )
    before_receipts = receipt_rows(fixture.db)
    before_sessions = int(
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")["count"]
    )
    args = {
        "base_revision": archived["index_revision"],
        "source_version": fixture.copier.version(fixture.source),
        "client_request_id": "copy-archived",
    }
    with pytest.raises(SessionError) as error:
        fixture.copier.copy(fixture.source, args)
    assert error.value.code == "E_PROJECT_ARCHIVED"
    assert error.value.status == 409
    assert receipt_rows(fixture.db) == before_receipts
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM agent_sessions")
        ["count"] == before_sessions
    )


def assert_transaction_unchanged(fixture, before_sessions):
    assert fixture.db.in_transaction is False
    assert [
        row["session_id"]
        for row in fixture.db.query(
            "SELECT session_id FROM agent_sessions ORDER BY session_id"
        )
    ] == before_sessions
    assert receipt_rows(fixture.db) == []
    assert (
        fixture.db.query_one("SELECT COUNT(*) AS count FROM project_task_references")
        ["count"] == 0
    )


@pytest.mark.parametrize(
    "table",
    [
        "agent_sessions",
        "project_space_index",
        "agent_session_story_revisions",
        "agent_session_speech_revisions",
        "agent_session_subtitle_revisions",
        "agent_session_precut_revisions",
        "agent_session_plans",
    ],
)
def test_copy_transaction_failure_rolls_back_all_inserts(fixture, monkeypatch, table):
    skip_missing_source_version(fixture)
    before_sessions = [
        row["session_id"]
        for row in fixture.db.query(
            "SELECT session_id FROM agent_sessions ORDER BY session_id"
        )
    ]
    original = fixture.db.execute
    copy_writes = []

    def failing_execute(sql, params=()):
        if fixture.db.in_transaction and sql.lstrip().upper().startswith("INSERT"):
            copy_writes.append(sql.split("(", 1)[0])
            if f"INSERT INTO {table}" in sql:
                raise RuntimeError("copy insert failure: " + table)
        return original(sql, params)

    monkeypatch.setattr(fixture.db, "execute", failing_execute)
    with pytest.raises(RuntimeError, match="copy insert failure"):
        fixture.copier.copy(
            fixture.source, args_for(fixture, "copy-rollback-" + table)
        )
    assert any(f"INSERT INTO {table}" in statement for statement in copy_writes)
    assert_transaction_unchanged(fixture, before_sessions)


def test_media_insert_failure_rolls_back_generation_and_rights_reference(
    fixture, monkeypatch
):
    skip_missing_source_version(fixture)
    before_generations = rowcount(
        fixture.db, "agent_story_generations", fixture.source
    )
    before_sessions = [
        row["session_id"]
        for row in fixture.db.query(
            "SELECT session_id FROM agent_sessions ORDER BY session_id"
        )
    ]
    original = fixture.db.execute

    def failing_execute(sql, params=()):
        if (
            fixture.db.in_transaction
            and "INSERT INTO agent_story_media_assets" in sql
        ):
            raise RuntimeError("copy insert failure: agent_story_media_assets")
        return original(sql, params)

    monkeypatch.setattr(fixture.db, "execute", failing_execute)
    with pytest.raises(RuntimeError, match="copy insert failure"):
        fixture.copier.copy(
            fixture.source, args_for(fixture, "copy-rollback-media")
        )
    assert_transaction_unchanged(fixture, before_sessions)
    assert (
        rowcount(fixture.db, "agent_story_generations", fixture.source)
        == before_generations
    )


def test_schema13_migration_adds_copy_receipts_and_task_references(tmp_path):
    assert DB_SCHEMA_VERSION >= 16
    db = Database(tmp_path / "schema13.sqlite")
    tables = {
        row["name"]
        for row in db.query(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {
        "project_copy_receipts",
        "project_task_references",
        "project_space_index",
        "project_copy_resource_maps",
        "project_copy_versions",
        "project_delete_receipts",
    } <= tables
    assert (
        db.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")[
            "value"
        ]
        == str(DB_SCHEMA_VERSION)
    )
    db.close()
    again = Database(tmp_path / "schema13.sqlite")
    assert (
        again.query_one(
            "SELECT COUNT(*) AS count FROM project_copy_receipts"
        )["count"]
        == 0
    )
    again.close()
