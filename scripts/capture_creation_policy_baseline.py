"""Capture controlled local states and compare policy catalogs, not creation quality.

Run from any directory: python capture_creation_policy_baseline.py [--repeats 30]
Each capture creates an isolated timestamped directory under --output-root,
including data/, snapshots.json, capture.json and evaluation.json. Real session,
draft and asset services persist state; FFmpeg creates local test patterns.
Scenario prerequisites use explicitly labelled controlled synthetic fixtures.
Every dataset case must be captured; setup failures fail the run. Socket access
is blocked. Quality and real-user measurements remain unmeasured.
Timing measures post-setup first observed calls and same-process warm calls;
create_session itself can compute policy, so neither series is a cold-start test.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
import uuid
import wave
import zlib
import struct
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
SUPPORTED = {f"{workflow}-{index:02d}" for workflow in
             ("mix", "replicate", "speech", "story", "precut") for index in range(1, 6)}
GAPS = {}
FIXTURE_KIND = "controlled_synthetic_fixture"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def insert(database, table, **values):
    database.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES "
                     f"({','.join('?' for key in values)})", tuple(values.values()))


def fixture_task(service, sid, label, kind, state, plan, clip):
    from jiuri.tasks.store import TaskStore

    stamp = datetime.now(timezone.utc).isoformat()
    task_id, request_id = "task_fixture_" + label, "request_fixture_" + label
    output_dir = Path(service._row(sid)["output_dir"])
    output_dir.mkdir(exist_ok=True)
    result = None
    if state == "succeeded":
        output = output_dir / (label + ".mp4")
        shutil.copyfile(clip, output)
        result = {"output_files": [str(output)], "evidence_kind": FIXTURE_KIND}
    request = {"schema_version": 1, "client_request_id": request_id, "type": kind,
               "inputs": {"asset_ids": [item["asset_id"] for item in service.manifest(sid)["assets"]]},
               "options": plan.get("options", {}), "output_dir": str(output_dir),
               "fixture_binding": {"evidence_kind": FIXTURE_KIND, "session_id": sid,
                                   "plan_revision": plan.get("revision", 0)}}
    TaskStore(service.db).create({"task_id": task_id, "client_request_id": request_id,
        "type": kind, "state": state, "stage": "interrupted" if state == "failed" else state,
        "request": request, "result": result,
        "error": {"code": "E_INTERRUPTED", "message": "受控 fixture 中断"} if state == "failed" else None,
        "output_dir": str(output_dir), "created_at": stamp, "started_at": stamp,
        "finished_at": stamp if state in {"succeeded", "failed"} else None})
    insert(service.db, "agent_submission_intents", session_id=sid, client_request_id=request_id,
           kind="preview" if label == "preview" else "render", plan_revision=plan.get("revision", 0),
           request_digest=digest(request), state="submitted", task_id=task_id,
           created_at=stamp, updated_at=stamp)
    service._update(sid, task_binding=encoded({"system": "v2", "task_id": task_id}))
    return task_id


def fixture_confirmation(service, sid, label, action, args, state="approved"):
    stamp = datetime.now(timezone.utc).isoformat()
    identifier = "confirmation_fixture_" + label
    insert(service.db, "agent_session_confirmations", session_id=sid,
           confirmation_id=identifier, action=action, args=encoded(args), digest=digest(args),
           state=state, created_at=stamp, decided_at=stamp, updated_at=stamp,
           snapshot=encoded({"evidence_kind": FIXTURE_KIND, **args}))
    return identifier


def fixture_generation(service, sid, group, document, label, status="draft", shot=None):
    stamp = datetime.now(timezone.utc).isoformat()
    identifier = "generation_fixture_" + label
    request = {"client_request_id": "submit_fixture_" + label,
               "out": str(Path(service._row(sid)["output_dir"]) / (label + ".mp4")),
               "provider_signature": "controlled-fixture"}
    record = {"schema_version": 1, "evidence_kind": FIXTURE_KIND, "generation_id": identifier,
        "session_id": sid, "status": status,
        "request_state": "unknown" if status == "unknown" else "not_submitted" if status == "draft" else "resolved",
        "request": request, "client_request_id": request["client_request_id"],
        "provider": "controlled-fixture", "model": "controlled-fixture", "provider_signature": "controlled-fixture",
        "capability_identity": "controlled-fixture", "estimate": {"available": False, "reason": "受控 fixture 无供应商报价"},
        "fee_confirmed": status in {"adopted", "unknown"}, "confirmation_id": "", "job_id": "",
        "requirements": [], "outputs": [], "error": "", "created_at": stamp, "updated_at": stamp}
    if group == "speech":
        record.update(speech_id=document["speech_id"], draft_revision=document["revision"],
            scope="segments", segment_ids=[item["segment_id"] for item in document["segments"]],
            segments=[{**item, "text_digest": digest(item["text"])} for item in document["segments"]],
            voice="controlled-gentle", kind="tts", stage="audio", artifact_role="voice_track",
            adopted_assets={})
    else:
        from jiuri.story_generation import _shot_digest, _shot_anchor_digest

        record.update(story_id=document["story_id"], story_revision=document["revision"],
            shot_id=shot["shot_id"], shot_digest=_shot_digest(document["content"], shot),
            shot_anchor_digest=_shot_anchor_digest(document["content"], shot), kind="t2v", stage="video",
            artifact_role="shot_video", prompt=shot["visual_prompt"], reference_assets=[],
            options={"duration": 6, "aspect": "9:16", "resolution": "720p"},
            capability={"ready": True, "evidence_kind": FIXTURE_KIND}, output_dir=service._row(sid)["output_dir"])
    record["draft_digest"] = digest(record)
    insert(service.db, f"agent_{group}_generations", generation_id=identifier, session_id=sid,
           prepare_request_id="prepare_fixture_" + label, prepare_digest=digest(request),
           status=status, record_json=encoded(record), created_at=stamp, updated_at=stamp)
    return record


def fixture_story_media(service, sid, document, shot, clip, label):
    record = fixture_generation(service, sid, "story", document, label, "adopted", shot)
    output = Path(record["request"]["out"])
    output.parent.mkdir(exist_ok=True)
    shutil.copyfile(clip, output)
    imported = service.ctx.assets.import_paths([str(output)])
    if imported["errors"]:
        raise ValueError(f"Controlled output import failed: {imported}")
    asset = imported["assets"][0]
    media = {**asset, "session_id": sid, "story_id": document["story_id"], "shot_id": shot["shot_id"],
             "generation_id": record["generation_id"], "source_generation_id": record["generation_id"],
             "output_index": 0, "asset_role": "shot_video", "media_kind": "video", "evidence_kind": FIXTURE_KIND}
    insert(service.db, "agent_story_media_assets", asset_id=asset["asset_id"], session_id=sid,
           story_id=document["story_id"], shot_id=shot["shot_id"], generation_id=record["generation_id"],
           output_index=0, record_json=encoded(media), created_at=record["created_at"])
    insert(service.db, "agent_story_generation_adoptions", session_id=sid,
           client_request_id="adopt_fixture_" + label, generation_id=record["generation_id"],
           output_index=0, body_digest=digest(media), result_json=encoded({"asset": media}),
           base_revision=document["revision"], adopted_revision=document["revision"] + 1)
    record.update(output_asset_id=asset["asset_id"], outputs=[{"index": 0, "asset_id": asset["asset_id"],
                  "available": True, "imported": True, "path": str(output), "evidence_kind": FIXTURE_KIND}])
    service._story_generations()._write(record)
    return asset


def fixture_precut(service, sid, asset):
    from jiuri.precut_document import _fingerprint

    stamp = datetime.now(timezone.utc).isoformat()
    document = {"document_id": "precut_fixture_" + sid, "session_id": sid,
        "asset_id": asset["asset_id"], "revision": 1, "source_fingerprint": _fingerprint(Path(asset["path"])),
        "source_duration": asset["duration"], "detector": {"name": "controlled_fixture_annotations"},
        "evidence_kind": FIXTURE_KIND, "candidates": [{"candidate_id": "fixture-boundary-1",
            "start": 2.0, "end": 3.0, "duration": 1.0, "detected_start": 2.0, "detected_end": 3.0,
            "reason": "controlled fixture boundary", "decision": "accept"}],
        "created_at": stamp, "updated_at": stamp}
    with service.db.transaction() as transaction:
        service._precut_documents()._write(transaction, sid, document, "fixture-precut", digest(document),
                                          0, asset["asset_id"], "")
    return document


def fixture_audio(service, sid, document, directory, status="adopted"):
    record = fixture_generation(service, sid, "speech", document, "speech", status)
    if status == "unknown":
        record["confirmation_id"] = fixture_confirmation(service, sid, "speech-unknown", "speech_generation",
            {"generation_id": record["generation_id"], "client_request_id": record["client_request_id"],
             "draft_revision": document["revision"], "evidence_kind": FIXTURE_KIND}, "unknown")
        service._speech_generations()._write(record)
        return record
    for index, segment in enumerate(record["segments"]):
        path = directory / f"controlled-tone-{index}.wav"
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            output.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(2 * math.pi * 440 * sample / 8000)))
                                       for sample in range(24000)))
        asset_id = "speech_audio_fixture_" + str(index)
        asset = {"asset_id": asset_id, "session_id": sid, "speech_id": document["speech_id"],
            "generation_id": record["generation_id"], "segment_id": segment["segment_id"], "order": index,
            "asset_role": "voice_track", "media_kind": "audio", "path": str(path), "duration_seconds": 3.0,
            "speech_revision": document["revision"], "adopted_speech_revision": document["revision"],
            "source_segment_text_digest": segment["text_digest"], "mime_type": "audio/wav", "evidence_kind": FIXTURE_KIND}
        from jiuri.speech_generation import audio_info

        asset.update(audio_info(path))
        insert(service.db, "agent_speech_audio_assets", asset_id=asset_id, session_id=sid,
            speech_id=document["speech_id"], generation_id=record["generation_id"], segment_id=segment["segment_id"],
            output_index=index, record_json=encoded(asset), created_at=record["created_at"])
        insert(service.db, "agent_speech_generation_adoptions", session_id=sid,
            client_request_id=f"adopt_fixture_{index}", generation_id=record["generation_id"], output_index=index,
            body_digest=digest(asset), result_json=encoded({"asset": asset}), speech_revision=document["revision"])
        record["adopted_assets"][str(index)] = asset_id
        record["outputs"].append({"index": index, "asset_id": asset_id, "imported": True, "evidence_kind": FIXTURE_KIND})
    service._speech_generations()._write(record)
    return record


def fixture_reference(service, sid, assets, partial=False):
    from jiuri.analysis import schema, store
    from jiuri.analysis.service import AnalysisService

    service.ctx.analysis = AnalysisService(service.ctx.assets, service.settings)
    analysis_id = store.new_analysis_id()
    state = "partial" if partial else "succeeded"
    reference = assets[0]
    meta = {"analysis_id": analysis_id, "reference_asset_id": reference["asset_id"],
            "state": state, "evidence_kind": FIXTURE_KIND}
    content = {"schema": schema.SCHEMA, "evidence_kind": FIXTURE_KIND,
        "reference_asset_id": reference["asset_id"], "source": {"duration": reference["duration"]}, "shots": [
            {"shot_id": f"ref-{index + 1}", "index": index, "start": float(index * 2), "end": float((index + 1) * 2),
             "needs_confirmation": True, "evidence_kind": FIXTURE_KIND} for index in range(3)],
        "degradations": ["OCR_FAILED"] if partial else [], "subtitles": []}
    store.write_meta(analysis_id, meta)
    store.write_analysis(analysis_id, content)
    service.append_event(sid, "fixture-reference", "tool_result", {"tool": "observe_reference", "ok": True,
                         "result": {"analysis": meta}, "evidence_kind": FIXTURE_KIND})
    brief = service._creation_briefs().get(sid)
    service._creation_briefs().save(sid, {**brief["content"], "reference_asset_id": reference["asset_id"]},
                                     brief["revision"], "fixture-reference-binding")
    return meta, content


def fixture_reference_plan(service, sid, meta, content, sources):
    from jiuri.analysis import store
    from jiuri.creation_reference_plan import prepare_reference_plan

    store.write_confirmation(meta["analysis_id"], {"confirmed_shot_ids": [item["shot_id"] for item in content["shots"]]})
    brief = service._creation_briefs().get(sid)
    result = prepare_reference_plan(service, sid, {"analysis_id": meta["analysis_id"],
        "reference_asset_id": meta["reference_asset_id"], "base_plan_revision": 0,
        "brief_revision": brief["revision"], "client_request_id": "fixture-reference-plan",
        "shots": [{"shot_id": shot["shot_id"], "reference_start_seconds": shot["start"],
            "reference_end_seconds": shot["end"], "source_asset_id": sources[index]["asset_id"],
            "source_start_seconds": 0.0, "source_end_seconds": 2.0}
            for index, shot in enumerate(content["shots"])],
        "options": {"target_duration_seconds": 6.0}})
    if not service.validate_plan(sid)["ok"]:
        raise ValueError("Controlled reference mapping failed validation")
    return result["plan"]


def fixture_character(service, sid, materials):
    path = materials / "controlled-character.png"

    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    pixels = (b"\x00" + bytes((40, 80, 160)) * 32) * 32
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    identifier = "asset_fixture_character"
    insert(service.db, "assets", asset_id=identifier, path=str(path), name=path.name,
           width=32, height=32, size_bytes=path.stat().st_size, created_at=datetime.now(timezone.utc).isoformat())
    asset = service.ctx.assets.require(identifier)
    service._store_manifest(sid, {"files": [*service.manifest(sid)["assets"], asset]})
    return identifier


def fixture_scenario(service, sid, case, directory, clip, imported):
    identifier = case["id"]
    evidence = {"evidence_kind": FIXTURE_KIND, "context_state": case["context"]["state"],
                "quality_acceptance": False}
    if identifier in {"mix-03", "mix-04", "mix-05"}:
        plan = service.build_plan(sid, "strategy", {"output_count": 5, "target_duration_seconds": 30})
        if identifier == "mix-03":
            subtitle = service._subtitle_documents().save(sid, imported[0]["asset_id"],
                [{"cue_id": "fixture-cue", "start": 0.0, "end": 3.0, "text": "受控 fixture 已审字幕原文"}],
                0, "fixture-approved-subtitle")
            evidence.update(approved_outputs=[{"output_index": index, "plan_revision": plan["revision"],
                "shots": copy.deepcopy(plan["shots"]), "subtitle_revision": subtitle["revision"]} for index in range(5)],
                requested_patch={"output_index": 1, "shot_index": 0, "asset_id": imported[1]["asset_id"],
                                 "preserve_subtitle_revision": subtitle["revision"]})
            fixture_confirmation(service, sid, "mix-plan", "fixture_plan_review", evidence)
        elif identifier == "mix-04":
            evidence["task_id"] = fixture_task(service, sid, "preview", "mix", "running", plan, clip)
        else:
            evidence["task_ids"] = [fixture_task(service, sid, f"mix-{index}", "mix",
                "succeeded" if index < 4 else "failed", plan, clip) for index in range(5)]
    if identifier.startswith("replicate-") and identifier != "replicate-02":
        if identifier == "replicate-01":
            from jiuri.analysis.service import AnalysisService

            service.ctx.analysis = AnalysisService(service.ctx.assets, service.settings)
            brief = service._creation_briefs().get(sid)
            service._creation_briefs().save(sid, {**brief["content"], "reference_asset_id": imported[0]["asset_id"]},
                                           brief["revision"], "fixture-reference-ready")
            evidence.update(reference_asset_id=imported[0]["asset_id"], product_asset_id=imported[1]["asset_id"])
        else:
            meta, content = fixture_reference(service, sid, imported, identifier == "replicate-03")
            evidence.update(reference=meta, analysis=content)
            if identifier == "replicate-03":
                evidence["subtitle_failure"] = {"code": "OCR_FAILED", "evidence_kind": FIXTURE_KIND}
            if identifier in {"replicate-04", "replicate-05"}:
                story = story_content()
                story["shots"] = [{**story["shots"][0], "shot_id": f"shot-{index + 1}", "order": index}
                                  for index in range(3)]
                document = service._story_drafts().save(sid, story, 0, "fixture-reference-story")
                if identifier == "replicate-04":
                    generation = fixture_generation(service, sid, "story", document, "missing-third", shot=story["shots"][2])
                    evidence.update(mapping=[{"reference_shot_id": f"ref-{index + 1}", "story_shot_id": f"shot-{index + 1}",
                        "source_asset_id": imported[1]["asset_id"] if index < 2 else None} for index in range(3)],
                        missing_shot_id="shot-3", estimate_generation_id=generation["generation_id"])
                else:
                    generated = fixture_story_media(service, sid, document, story["shots"][1], clip, "reference-second")
                    service._store_manifest(sid, {"files": [*imported, generated]})
                    updated = copy.deepcopy(story)
                    updated["shots"][1]["source_asset_ids"] = [generated["asset_id"]]
                    service._story_drafts().save(sid, updated, 1, "fixture-adopted-second")
                    evidence["plan"] = fixture_reference_plan(service, sid, meta, content,
                                                               [imported[1], generated, imported[1]])
                    evidence["adopted_second_asset_id"] = generated["asset_id"]
    if identifier.startswith("speech-") and identifier != "speech-02":
        content = {"schema_version": 1, "title": "受控 fixture 口播", "script": "一起阅读。重读chong。",
            "segments": [{"segment_id": "segment-1", "order": 0, "text": "一起阅读。"},
                         {"segment_id": "segment-2", "order": 1, "text": "重读chong。"}]}
        document = service._speech_drafts().save(sid, content, 0, "fixture-speech")
        if identifier == "speech-01":
            service.settings.update({"tts": {"provider": "sapi", "voice": "controlled-fixture"}})
            evidence["speech_capability"] = {"ready": True, "provider": "controlled-fixture",
                "voice": "controlled-gentle", "evidence_kind": FIXTURE_KIND,
                "scope": "constructed local capability metadata"}
        else:
            record = fixture_audio(service, sid, document, directory, "unknown" if identifier == "speech-05" else "adopted")
            evidence["generation_id"] = record["generation_id"]
            if identifier == "speech-03":
                evidence["revision_binding"] = {"speech_id": document["speech_id"], "base_revision": 1,
                    "replace_segment_id": "segment-2", "pronunciation": "chong", "voice": record["voice"],
                    "preserve_asset_ids": [record["adopted_assets"]["0"]]}
                fixture_generation(service, sid, "speech", {**document, "segments": [document["segments"][1]]}, "rerecord")
            if identifier == "speech-04":
                subtitle = service._subtitle_documents().save(sid, imported[0]["asset_id"],
                    [{"cue_id": "speech-1", "start": 0.0, "end": 3.0, "text": content["segments"][0]["text"]},
                     {"cue_id": "speech-2", "start": 3.0, "end": 6.0, "text": content["segments"][1]["text"]}], 0, "fixture-sync")
                music = directory / "controlled-music.wav"
                shutil.copyfile(directory / "controlled-tone-0.wav", music)
                evidence["composition"] = {"video_asset_id": imported[0]["asset_id"],
                    "voice_asset_ids": list(record["adopted_assets"].values()), "subtitle_revision": subtitle["revision"],
                    "music_path": str(music), "music_gain": 0.1, "voice_gain": 1.0}
                evidence["render_preparation"] = service._speech_compositions().prepare(sid, {
                    "base_revision": document["revision"], "video_asset_id": imported[0]["asset_id"],
                    "audio_asset_ids": list(record["adopted_assets"].values()), "burn_subtitles": False,
                    "client_request_id": "fixture-speech-render"})
    if identifier in {"story-02", "story-04", "story-05"}:
        content = story_content()
        count = 6 if identifier == "story-05" else 4
        content["shots"] = [{**content["shots"][0], "shot_id": f"shot-{index + 1}", "order": index}
                            for index in range(count)]
        character_id = fixture_character(service, sid, directory / "materials")
        content["characters"][0]["reference_asset_ids"] = [character_id]
        document = service._story_drafts().save(sid, content, 0, "fixture-story")
        if identifier == "story-02":
            evidence["character_bindings"] = [{"shot_id": shot["shot_id"], "character_id": "child",
                "reference_asset_id": character_id} for shot in content["shots"]]
        elif identifier == "story-04":
            old = fixture_generation(service, sid, "story", document, "old-ending", shot=content["shots"][-1])
            old["confirmation_id"] = fixture_confirmation(service, sid, "old-ending", "story_shot_generation",
                {"generation_id": old["generation_id"], "story_revision": 1, "draft_digest": old["draft_digest"],
                 "cost_confirmed": True, "evidence_kind": FIXTURE_KIND})
            old["fee_confirmed"] = True
            service._story_generations()._write(old)
            updated = copy.deepcopy(content)
            updated["shots"][-1]["visual_prompt"] = "受控 fixture：孩子合上书去观察昆虫"
            latest = service._story_drafts().save(sid, updated, 1, "fixture-new-ending")
            new = fixture_generation(service, sid, "story", latest, "new-ending", shot=updated["shots"][-1])
            evidence["revision_binding"] = {"old_revision": 1, "new_revision": 2,
                "old_generation_id": old["generation_id"], "new_generation_id": new["generation_id"],
                "old_confirmation_id": old["confirmation_id"]}
        else:
            completed = [fixture_story_media(service, sid, document, shot, clip, f"story-{index}")
                         for index, shot in enumerate(content["shots"][:4])]
            service._store_manifest(sid, {"files": [*service.manifest(sid)["assets"], *completed]})
            updated = copy.deepcopy(content)
            for shot, asset in zip(updated["shots"], completed):
                shot["source_asset_ids"] = [asset["asset_id"]]
            latest = service._story_drafts().save(sid, updated, 1, "fixture-adopt-four")
            for shot in updated["shots"][4:]:
                fixture_generation(service, sid, "story", latest, shot["shot_id"], "interrupted", shot)
            evidence.update(completed_shots=[shot["shot_id"] for shot in updated["shots"][:4]],
                            remaining_shots=[shot["shot_id"] for shot in updated["shots"][4:]])
    if identifier.startswith("precut-"):
        if identifier == "precut-01":
            evidence.update(source_duration=imported[0]["duration"],
                controlled_annotations=[{"start": float(index * 300), "end": float((index + 1) * 300),
                    "label": f"受控 fixture 讲书段落 {index + 1}"} for index in range(4)])
        if identifier == "precut-04":
            plan = service.build_plan(sid, "shots", {"target_duration_seconds": 6})
            evidence["task_id"] = fixture_task(service, sid, "precut", "precut_render", "running", plan, clip)
            evidence["project_session_id"] = sid
        if identifier == "precut-05":
            current = fixture_precut(service, sid, imported[0])
            other_materials = directory / "other-materials"
            other_materials.mkdir()
            shutil.copyfile(clip, other_materials / "controlled-other-project.mp4")
            other_sid = service.create_session("agent", material_root=str(other_materials),
                output_dir=str(directory / "other-outputs"))["session"]["session_id"]
            other_scan = service._tool_inspect(other_sid, {"root": str(other_materials)})
            other = fixture_precut(service, other_sid, other_scan["assets"][0])
            evidence.update(current_document=current, other_document=other,
                current_sources=[{"asset_id": imported[0]["asset_id"], "start": 0.0, "end": 2.0,
                                  "label": "受控 fixture 封面段落"},
                                 {"asset_id": imported[0]["asset_id"], "start": 3.0, "end": 6.0,
                                  "label": "受控 fixture 翻页段落"}])
    service.append_event(sid, "fixture-setup", "controlled_fixture_state", evidence)
    return evidence


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def percentile(values, quantile):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * quantile) - 1)] if ordered else None


def timing_summary(values):
    return {"sample_count": len(values), "p50_ms": percentile(values, .5),
            "p95_ms": percentile(values, .95)}


def timed(operation):
    started = time.perf_counter_ns()
    value = operation()
    return value, (time.perf_counter_ns() - started) / 1_000_000


def schema_text(schema):
    return json.dumps(schema, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def block_network():
    attempts = []

    def audit(event, args):
        if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo",
                     "socket.gethostbyname", "socket.sendto", "socket.bind"}:
            attempts.append(event)
            raise RuntimeError("Network disabled during controlled local capture")

    sys.addaudithook(audit)
    return attempts


def story_content():
    return {"schema_version": 1, "title": "受控本地故事", "synopsis": "孩子阅读图书。",
            "script": "孩子打开图书并阅读。",
            "episodes": [{"episode_id": "episode-1", "order": 0, "title": "阅读",
                          "content": "孩子阅读图书。"}],
            "characters": [{"character_id": "child", "name": "孩子", "appearance": "蓝色上衣"}],
            "scenes": [{"scene_id": "desk", "name": "书桌", "description": "窗边书桌"}],
            "shots": [{"shot_id": "shot-1", "episode_id": "episode-1", "order": 0,
                       "character_ids": ["child"], "scene_id": "desk", "duration_seconds": 6,
                       "visual_prompt": "孩子打开图书", "video_prompt": "镜头缓慢推进",
                       "dialogue": "", "voiceover": "一起读书", "continuity": "蓝色上衣",
                       "source_asset_ids": []}]}


def build_case(case, directory, clip, long_clip=None):
    from jiuri.agent_session_service import AgentSessionService
    from jiuri.assets import AssetStore
    from jiuri.config import Settings
    from jiuri.db import Database
    from jiuri.tasks.manager import TaskManager

    directory.mkdir()
    os.environ["JIURI_DATA_DIR"] = str(directory)
    settings = Settings(directory / "settings.json")
    settings.update({"output_dir": str(directory / "outputs"),
                     "llm": {"base_url": "", "api_key": "", "model": ""}})
    database = Database(directory / "tasks.db")
    try:
        assets = AssetStore(database, settings)
        manager = TaskManager(database, settings, assets)
        context = SimpleNamespace(db=database, settings=settings, assets=assets,
                                  manager=manager, legacy=None, analysis=None)
        service = AgentSessionService(context)
        context.agent_sessions = service
        materials = directory / "materials"
        materials.mkdir()
        sid = service.create_session("agent", material_root=str(materials),
                                     output_dir=str(directory / "outputs"))["session"]["session_id"]
        service._add_message(sid, "user", case["text"])
        facts = ["独立SQLite会话", "独立Settings初始化，供应商凭据为空", "TaskManager worker未启动",
                 "全部构造状态为受控 synthetic fixture；媒体为测试画面、色块与正弦音，不计入真实创作质量"]
        imported = []
        if case["id"] not in {"mix-02", "replicate-02", "speech-02", "story-01", "story-03"}:
            source = long_clip if case["id"] == "precut-01" else clip
            if source is None:
                raise ValueError("precut-01 requires an actual 1200-second controlled clip")
            shutil.copyfile(source, materials / "controlled-silent.mp4")
            expected_count = 1
            if case["workflow"] == "replicate" or case["id"] == "mix-03":
                shutil.copyfile(clip, materials / "controlled-product.mp4")
                expected_count = 2
            if case["id"] == "precut-03":
                (materials / "controlled-corrupt.mp4").write_bytes(b"controlled invalid video")
            scan = service._tool_inspect(sid, {"root": str(materials)})
            if len(scan["assets"]) != expected_count:
                raise ValueError(f"Expected {expected_count} valid imported controlled videos")
            imported = scan["assets"]
            if case["id"] == "precut-03" and len(scan["errors"]) != 1:
                raise ValueError("Expected exactly one rejected corrupt input")
            if scan["assets"][0]["has_audio"]:
                raise ValueError("Expected silent source")
            facts.append("真实AssetStore扫描并探测本地FFmpeg测试画面；无音轨")
            if case["id"] == "precut-03":
                facts.append("扫描清单记录一段有效视频及一段损坏输入")
        if case["workflow"] in {"mix", "replicate"}:
            service._creation_briefs().save(sid, {"workflow": case["workflow"],
                "objective": case["text"], "product_facts": "受控测试商品描述，真实用户素材待提供",
                "output_count": 5 if case["workflow"] == "mix" and case["id"] != "mix-02" else 3 if case["id"] == "mix-02" else 1,
                "target_duration_seconds": 30, "aspect_ratio": "9:16"}, 0, "baseline-brief")
            facts.append("CreationBriefService保存合法创作需求")
        if case["id"] == "speech-02":
            document = service._speech_drafts().save(sid, {"schema_version": 1,
                "title": "受控书单口播", "script": "一起阅读这本书。",
                "segments": [{"segment_id": "segment-1", "order": 0, "text": "一起阅读这本书。"}]},
                0, "baseline-speech")
            service._speech_drafts().validate({key: document[key] for key in
                ("schema_version", "title", "script", "character_source", "segments")})
            facts.append("SpeechDraftService保存口播草稿；语音服务配置为空")
        if case["id"] == "story-01":
            (materials / "controlled-product-facts.txt").write_text(
                "受控测试事实：这是一本科普书，读者为小学低年级；具体科学内容待用户提供。", encoding="utf-8")
            service._add_message(sid, "user", "受控测试事实：科普书，面向小学低年级；先准备故事脚本。")
            facts.append("故事方向与受控商品事实已保存到会话；尚未创建故事草稿")
        if case["id"] == "story-03":
            settings.update({"llm": {"base_url": "http://127.0.0.1:9/v1", "model": "controlled-text-only"}})
            service._story_drafts().save(sid, story_content(), 0, "baseline-story")
            facts.append("StoryDraftService保存合法故事草稿；仅配置受控文字模型标识和本地占位端点，连通性未测；视频未配置")
        evidence = fixture_scenario(service, sid, case, directory, clip, imported)
        facts.append("具体状态、版本、素材与任务归属见 fixture_state 及 SQLite 账本")
        if case["id"] == "replicate-05":
            database.close()
            database = Database(directory / "tasks.db")
            context.db = database
            context.assets = AssetStore(database, settings)
            context.manager = TaskManager(database, settings, context.assets)
            from jiuri.analysis.service import AnalysisService

            context.analysis = AnalysisService(context.assets, settings)
            service = AgentSessionService(context)
            context.agent_sessions = service
            facts.append("关闭并重新打开 SQLite 与 AgentSessionService 后读取第二镜及参考映射")
        persisted = service.get_session(sid)
        tables = ("tasks", "agent_submission_intents", "agent_session_confirmations", "agent_session_plans",
                  "agent_story_generations", "agent_story_media_assets", "agent_story_generation_adoptions",
                  "agent_speech_generations", "agent_speech_audio_assets", "agent_speech_generation_adoptions",
                  "agent_session_story_revisions", "agent_session_speech_revisions",
                  "agent_session_precut_revisions", "agent_session_subtitle_revisions", "project_space_index")
        ledger = {table: [dict(row) for row in database.query(f"SELECT * FROM {table}")] for table in tables}
        dump(directory / "state.json", {"case_id": case["id"], "evidence_kind": FIXTURE_KIND,
            "facts": facts, "session_id": sid, "manifest": persisted["manifest"],
            "creation_brief": persisted["creation_brief"], "story_draft": persisted["story_draft"],
            "speech_draft": persisted["speech_draft"], "plan": persisted["plan"],
            "subtitle_draft": persisted["subtitle_draft"], "precut_draft": persisted["precut_draft"],
            "fixture_state": evidence, "ledger": ledger})
        return service, sid, database, facts
    except Exception:
        database.close()
        raise


def capture(args):
    previous_data_dir = os.environ.get("JIURI_DATA_DIR")
    try:
        return capture_isolated(args)
    finally:
        if previous_data_dir is None:
            os.environ.pop("JIURI_DATA_DIR", None)
        else:
            os.environ["JIURI_DATA_DIR"] = previous_data_dir


def capture_isolated(args):
    target = args.output_root.resolve() / (datetime.now().strftime("capture-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    data = target / "data"
    data.mkdir(parents=True)
    os.environ["JIURI_DATA_DIR"] = str(data)
    sys.path.insert(0, str(ROOT / "backend"))
    from jiuri.agent_tool_policy import select_tools
    from jiuri.agent_tool_registry import TOOLS, decision_schema
    from jiuri.engine.ffmpeg import find_tools
    from scripts.evaluate_creation_tool_policy import DEFAULT_CASES, evaluate, read_json, validate_cases

    attempts = block_network()
    cases_document = read_json(DEFAULT_CASES)
    validate_cases(cases_document)
    source_files = [Path(__file__).resolve(), DEFAULT_CASES,
                    ROOT / "scripts/evaluate_creation_tool_policy.py",
                    *(ROOT / "backend/jiuri" / name for name in
                      ("agent_tool_policy.py", "agent_tool_registry.py", "agent_session_service.py"))]
    hashes = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in source_files}
    old_names = [name for name in TOOLS if name not in (
        'discover_tools', 'read_research_source', 'get_project_knowledge',
        'prepare_audio_post', 'prepare_hypit_project')]
    if len(old_names) != 55:
        raise ValueError(f"Expected 55 legacy tools, got {len(old_names)}")
    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        raise RuntimeError("Local FFmpeg and FFprobe required")
    clip = data / "controlled-silent.mp4"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=10", "-t", "6", "-an", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip)],
                   check=True, capture_output=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    long_clip = data / "controlled-1200-seconds.mp4"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=blue:size=320x240:rate=1", "-t", "1200", "-an", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(long_clip)],
                   check=True, capture_output=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    baseline = {"stage": "all", "tools": old_names, "groups": ["all"], "unavailable": []}
    old_schema = decision_schema(old_names)
    dump(target / "old-schema.json", old_schema)
    snapshots, measurements, coverage = [], [], []
    for case in cases_document["cases"]:
        identifier = case["id"]
        database = None
        try:
            if identifier not in SUPPORTED:
                raise ValueError(f"Missing controlled fixture builder: {identifier}")
            service, sid, database, facts = build_case(case, data / identifier, clip, long_clip)
            before = database._conn.total_changes
            policy, first_ms = timed(lambda: select_tools(service, sid, case["text"], groups=()))
            warm_ms = []
            for iteration in range(args.repeats):
                repeated, elapsed = timed(lambda: select_tools(service, sid, case["text"], groups=()))
                if repeated != policy:
                    raise ValueError("Repeated selection changed on unchanged local state")
                warm_ms.append(elapsed)
            if database._conn.total_changes != before:
                raise ValueError("Policy computation mutated local state")
            new_schema = decision_schema(policy["tools"])
            dump(target / f"{identifier}-new-schema.json", new_schema)
            variants = new_schema["properties"]["tool_calls"]["items"]["anyOf"]
            schema_tools = [item["properties"]["tool"]["enum"][0] for item in variants]
            if set(schema_tools) != set(policy["tools"]) or len(schema_tools) != len(policy["tools"]):
                raise ValueError("decision_schema tools differ from select_tools")
            snapshot = {"case_id": identifier, "old_all55": baseline, "new": policy,
                        "evidence_kind": FIXTURE_KIND, "session_id": sid}
            case_snapshots = {"schema_version": 1, "snapshots": [snapshot]}
            dump(data / identifier / "snapshots.json", case_snapshots)
            dump(data / identifier / "evaluation.json", evaluate(cases_document, case_snapshots))
            snapshots.append(snapshot)
            measurements.append({"case_id": identifier, "first_observed_ms": first_ms,
                "warm_ms": warm_ms, "warm_summary": timing_summary(warm_ms),
                "schema_chars_old": len(schema_text(old_schema)), "schema_chars_new": len(schema_text(new_schema)),
                "tool_count_old": len(old_names), "tool_count_new": len(policy["tools"])})
            coverage.append({"case_id": identifier, "status": "captured", "facts": facts,
                             "state_evidence": f"data/{identifier}/state.json"})
        except Exception as error:
            failure = {"case_id": identifier, "status": "failed", "reason": f"{type(error).__name__}: {error}"}
            coverage.append(failure)
            failure_dir = data / identifier
            failure_dir.mkdir(exist_ok=True)
            dump(failure_dir / "failure.json", failure)
            (failure_dir / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
            print(json.dumps(failure, ensure_ascii=True), flush=True)
        finally:
            if database is not None:
                database.close()
        print(json.dumps({"case_id": identifier, "status": coverage[-1]["status"]}, ensure_ascii=True), flush=True)
    dump(target / "snapshots.json", {"schema_version": 1, "snapshots": snapshots})
    subprocess.run([sys.executable, str(ROOT / "scripts/evaluate_creation_tool_policy.py"),
                    "--snapshots", str(target / "snapshots.json"), "--output", str(target / "evaluation.json")],
                   check=True, capture_output=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    changed = [str(path.relative_to(ROOT)) for path in source_files
               if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[str(path.relative_to(ROOT))]]
    evaluation = read_json(target / "evaluation.json")
    report = {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "evidence_kind": FIXTURE_KIND, "quality_acceptance": False,
        "material_note": "真实用户素材待提供；本次仅测本地会话状态、工具目录与schema。",
        "coverage": {"total": len(cases_document["cases"]), "captured": len(snapshots),
                     "failed": sum(item["status"] == "failed" for item in coverage),
                     "fraction": len(snapshots) / len(cases_document["cases"]), "cases": coverage},
        "environment": {"python": sys.version, "platform": platform.platform(),
                        "processor": platform.processor(), "data_root": str(data),
                        "ffmpeg": ffmpeg, "network_attempt_count": len(attempts)},
        "source_sha256": hashes, "source_changed_during_capture": changed,
        "timing_method": {"unit": "ms", "clock": "perf_counter_ns", "quantile": "nearest_rank",
            "operation": "select_tools only; setup/import/schema/JSON/FFmpeg excluded",
            "first_observed": "post-setup, create_session/get_session may already have called policy; not cold start",
            "warm": "same process, same connection/state, sequential repetitions, no cache flush",
            "comparison": "new policy local latency only; old catalog static, no old policy latency or model latency comparison",
            "conditions": "uncontrolled OS filesystem cache/background load; no process/OS cold benchmark",
            "repeats_per_case": args.repeats},
        "schema_method": "len(json.dumps(schema, ensure_ascii=False, separators=(',', ':'))); Unicode chars, not tokens",
        "baseline_method": "original 55 tool names excluding later discovery and research knowledge tools; current decision_schema generates both catalogs, not a historical schema binary",
        "invalid_exposure": "null: independent complete invalid-tool oracle not collected; unavailable retained as policy metadata",
        "first_observed_summary": timing_summary([item["first_observed_ms"] for item in measurements]),
        "warm_summary": timing_summary([value for item in measurements for value in item["warm_ms"]]),
        "measurements": measurements}
    dump(target / "capture.json", report)
    print(json.dumps({"output": str(target), "captured": len(snapshots), "total": len(coverage),
                      "failed": sum(item["status"] == "failed" for item in coverage),
                      "warm": report["warm_summary"], "source_changed": changed}, ensure_ascii=True))
    return 1 if changed or attempts or evaluation["missing_snapshot_case_ids"] or any(
        item["status"] == "failed" for item in coverage) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path,
                        default=ROOT / "artifacts/creation-p1-20261115/evaluation")
    parser.add_argument("--repeats", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 1000:
        parser.error("--repeats must be 1..1000")
    return capture(args)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
