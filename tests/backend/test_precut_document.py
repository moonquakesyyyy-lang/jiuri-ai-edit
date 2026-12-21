"""真实 SQLite 与 FFmpeg 静音候选文档验收。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.engine.ffmpeg import FFmpegRunner, find_tools
from jiuri.precut_document import PrecutDocumentError, PrecutDocumentService
import jiuri.precut_document as documents


@pytest.fixture(scope="module")
def silence_clip(tmp_path_factory):
    root = tmp_path_factory.mktemp("静音候选 素材")
    path = root / "真人精剪 静音测试.mp4"
    ffmpeg, ffprobe = find_tools()
    if not ffmpeg or not ffprobe:
        pytest.skip("测试环境缺少 ffmpeg/ffprobe")
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x90:r=10:d=6", "-f", "lavfi", "-i",
                    "aevalsrc=if(between(t\\,1\\,2)+between(t\\,4\\,6)\\,0\\,0.2*sin(2*PI*440*t)):s=48000:d=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return path


@pytest.fixture
def env(tmp_path, silence_clip):
    db = Database(tmp_path / "precut.sqlite")
    settings = Settings(tmp_path / "settings.json")
    assets = AssetStore(db, settings)
    imported = assets.import_paths([str(silence_clip)])["assets"]
    assert len(imported) == 1
    ss = AgentSessionService(SimpleNamespace(db=db, settings=settings, assets=assets))
    sid = ss.create_session("agent")["session"]["session_id"]
    ss._store_manifest(sid, {"files": imported})
    state = SimpleNamespace(db=db, ss=ss, sid=sid, assets=assets, asset=imported[0],
                            service=PrecutDocumentService(ss))
    try:
        yield state
        assert db.query_one("SELECT COUNT(*) AS n FROM tasks")["n"] == 0
        assert db.query_one("SELECT COUNT(*) AS n FROM agent_session_plans")["n"] == 0
    finally:
        db.close()


def detect(env, **kwargs):
    params = dict(sid=env.sid, asset_id=env.asset["asset_id"], noise_db=-35,
                  min_silence=0.3, padding_seconds=0.1, base_revision=0,
                  client_request_id="detect-first", run_id="precut-run")
    params.update(kwargs)
    return env.service.detect(**params)


def stub_detect(monkeypatch, spans=None):
    calls = []
    values = spans if spans is not None else [{"start": 1.0, "end": 2.0}, {"start": 4.0, "end": 6.0}]

    def run(runner, path, noise, minimum, timeout):
        calls.append((runner, path, noise, minimum, timeout))
        return values

    monkeypatch.setattr(documents, "_detect_silence", run)
    return calls


def test_real_ffmpeg_detects_internal_and_tail_silence_preserves_source(env):
    path = Path(env.asset["path"])
    original = hashlib.sha256(path.read_bytes()).hexdigest()
    assert env.service.get(env.sid) is None
    result = detect(env)
    assert len(result["candidates"]) == 2
    middle, tail = result["candidates"]
    assert middle["detected_start"] == pytest.approx(1, abs=0.04)
    assert middle["detected_end"] == pytest.approx(2, abs=0.04)
    assert tail["detected_start"] == pytest.approx(4, abs=0.04)
    assert tail["detected_end"] == pytest.approx(6, abs=0.04)
    assert tail["end"] == pytest.approx(5.9, abs=0.04)
    assert all(candidate["decision"] == "pending" for candidate in result["candidates"])
    assert result["source_duration"] == env.asset["duration"]
    assert result["source_fingerprint"] == {"path": str(path.resolve()), "size_bytes": path.stat().st_size,
                                            "mtime_ns": path.stat().st_mtime_ns}
    assert env.service.get(env.sid) == result
    assert PrecutDocumentService(AgentSessionService(env.ss.ctx)).get(env.sid) == result
    event = [item for item in env.ss.events(env.sid) if item["type"] == "precut_draft_updated"]
    assert len(event) == 1 and event[0]["payload"]["candidate_count"] == 2
    assert hashlib.sha256(path.read_bytes()).hexdigest() == original


def test_accept_reject_pending_undo_and_immutable_replay(env, monkeypatch):
    calls = stub_detect(monkeypatch)
    first = detect(env)
    ids = [item["candidate_id"] for item in first["candidates"]]
    decisions = [{"candidate_id": ids[0], "decision": "accept"},
                 {"candidate_id": ids[1], "decision": "reject"}]
    second = env.service.decide(env.sid, 1, decisions, "decide-1")
    assert [item["decision"] for item in second["candidates"]] == ["accept", "reject"]
    third = env.service.decide(env.sid, 2, [{"candidate_id": ids[0], "decision": "pending"}], "undo")
    assert [item["decision"] for item in third["candidates"]] == ["pending", "reject"]
    assert env.service.get(env.sid, 1) == first
    assert env.service.get(env.sid, 2) == second
    assert env.service.decide(env.sid, 1, decisions, "decide-1") == second
    assert detect(env) == first
    assert len(calls) == 1
    assert env.service.get(env.sid) == third
    with pytest.raises(PrecutDocumentError, match="同一请求") as error:
        detect(env, padding_seconds=0.2)
    assert error.value.code == "E_PRECUT_IDEMPOTENCY"


def test_redetect_new_version_resets_decisions_and_keeps_document_id(env, monkeypatch):
    calls = stub_detect(monkeypatch)
    first = detect(env)
    env.service.decide(env.sid, 1, [{"candidate_id": "silence_0001", "decision": "accept"}], "accept")
    third = detect(env, base_revision=2, client_request_id="redetect")
    assert len(calls) == 2
    assert third["revision"] == 3 and third["document_id"] == first["document_id"]
    assert all(item["decision"] == "pending" for item in third["candidates"])


def test_padding_raw_boundaries_stable_merge_sort_clip_and_small_filter(env, monkeypatch):
    stub_detect(monkeypatch, [{"start": 4, "end": 7}, {"start": 1.6, "end": 3},
                             {"start": 1, "end": 2}, {"start": -0.02, "end": 0.2}])
    result = detect(env, padding_seconds=0.1)
    assert [(item["detected_start"], item["detected_end"]) for item in result["candidates"]] == [(1, 3), (4, 7)]
    assert [(item["start"], item["end"]) for item in result["candidates"]] == [(1.1, 2.9), (4.1, 6)]


def test_empty_detector_result_saved_as_empty_document(env, monkeypatch):
    stub_detect(monkeypatch, [])
    assert detect(env)["candidates"] == []


@pytest.mark.parametrize("field,value", [("padding_seconds", -0.01), ("padding_seconds", 0.501),
                                         ("padding_seconds", True), ("noise_db", float("nan")),
                                         ("noise_db", "-35"), ("min_silence", 0),
                                         ("base_revision", True), ("client_request_id", "a b")])
def test_parameter_validation(env, monkeypatch, field, value):
    calls = stub_detect(monkeypatch)
    with pytest.raises(PrecutDocumentError):
        detect(env, **{field: value})
    assert calls == [] and env.service.get(env.sid) is None


@pytest.mark.parametrize("changes,code", [({"duration": 901}, "E_PRECUT_DURATION"),
                                          ({"duration": 0}, "E_PRECUT_DURATION"),
                                          ({"has_audio": 0}, "E_PRECUT_MEDIA"),
                                          ({"width": 0}, "E_PRECUT_MEDIA")])
def test_media_limits_before_cpu(env, monkeypatch, changes, code):
    calls = stub_detect(monkeypatch)
    for key, value in changes.items():
        env.db.execute(f"UPDATE assets SET {key}=? WHERE asset_id=?", (value, env.asset["asset_id"]))
    with pytest.raises(PrecutDocumentError) as error:
        detect(env)
    assert error.value.code == code and not calls


def test_out_of_scope_and_bound_asset_rejected(env, monkeypatch):
    stub_detect(monkeypatch)
    first = detect(env)
    other = env.ss.create_session("agent")["session"]["session_id"]
    with pytest.raises(PrecutDocumentError) as error:
        detect(env, sid=other)
    assert error.value.code == "E_PRECUT_ASSET_SCOPE"
    with pytest.raises(PrecutDocumentError) as error:
        detect(env, asset_id="other-asset", base_revision=1, client_request_id="switch")
    assert error.value.code == "E_PRECUT_ASSET_LOCKED"
    assert env.service.get(env.sid) == first


@pytest.mark.parametrize("decisions", [[{"candidate_id": "unknown", "decision": "accept"}],
                                       [{"candidate_id": "silence_0001", "decision": "yes"}],
                                       [{"candidate_id": "silence_0001", "decision": []}],
                                       [{"candidate_id": "silence_0001", "decision": "accept"}] * 2])
def test_decision_validation_and_no_media_calls(env, monkeypatch, decisions):
    calls = stub_detect(monkeypatch)
    first = detect(env)
    with pytest.raises(PrecutDocumentError):
        env.service.decide(env.sid, 1, decisions, "invalid")
    assert env.service.get(env.sid) == first and len(calls) == 1


def test_event_failure_rolls_back_head_revision_and_event(env, monkeypatch):
    stub_detect(monkeypatch)
    original = env.ss.append_event

    def fail(sid, run_id, event_type, payload):
        original(sid, run_id, event_type, payload)
        raise RuntimeError("event failed")

    monkeypatch.setattr(env.ss, "append_event", fail)
    with pytest.raises(RuntimeError, match="event failed"):
        detect(env)
    assert env.service.get(env.sid) is None
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_precut_revisions")["n"] == 0
    assert not any(item["type"] == "precut_draft_updated" for item in env.ss.events(env.sid))


def test_get_uses_single_select_without_session_lock_or_write_transaction(env, monkeypatch):
    stub_detect(monkeypatch)
    first = detect(env)
    calls = []
    original = env.db.query_one

    def query(*args):
        calls.append(args[0])
        return original(*args)

    class ForbiddenLock:
        def __enter__(self):
            raise AssertionError("get acquired session lock")

    monkeypatch.setattr(env.db, "query_one", query)
    monkeypatch.setattr(env.ss, "_lock", ForbiddenLock())
    assert env.service.get(env.sid) == first
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(PrecutDocumentError) as error:
        env.service.get(env.sid, 99)
    assert error.value.code == "E_PRECUT_NOT_FOUND" and len(calls) == 1


def test_concurrent_detections_cas_one_winner_cpu_outside_session_lock(env, monkeypatch):
    barrier = Barrier(2)

    def run(*args, **kwargs):
        barrier.wait(timeout=5)
        return [{"start": 1, "end": 2}]

    monkeypatch.setattr(documents, "_detect_silence", run)

    def attempt(index):
        try:
            return detect(env, client_request_id=f"parallel-{index}")
        except PrecutDocumentError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [1, 2]))
    assert sum(isinstance(item, dict) for item in results) == 1
    assert [item.code for item in results if isinstance(item, PrecutDocumentError)] == ["E_PRECUT_REVISION_CONFLICT"]
    assert env.db.query_one("SELECT COUNT(*) AS n FROM agent_session_precut_revisions")["n"] == 1


def test_concurrent_duplicate_request_runs_cpu_once(env, monkeypatch):
    entered, release = Event(), Event()
    calls = []

    def run(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(timeout=5)
        return [{"start": 1, "end": 2}]

    monkeypatch.setattr(documents, "_detect_silence", run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(detect, env)
        assert entered.wait(timeout=5)
        second = pool.submit(detect, env)
        release.set()
        assert first.result(timeout=5) == second.result(timeout=5)
    assert calls == [1]
    assert getattr(env.ss, "_precut_detection_locks", {}) == {}


def test_detect_source_change_and_timeout_preserve_current(env, monkeypatch):
    stub_detect(monkeypatch)
    first = detect(env)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("ffmpeg", 120)

    monkeypatch.setattr(documents, "_detect_silence", timeout)
    with pytest.raises(PrecutDocumentError) as error:
        detect(env, base_revision=1, client_request_id="timeout")
    assert error.value.code == "E_PRECUT_DETECT"
    assert getattr(env.ss, "_precut_detection_locks", {}) == {}
    assert env.service.get(env.sid) == first
    fingerprints = [first["source_fingerprint"], {**first["source_fingerprint"], "mtime_ns": 1}]
    monkeypatch.setattr(documents, "_fingerprint", lambda path: fingerprints.pop(0))
    stub_detect(monkeypatch)
    with pytest.raises(PrecutDocumentError) as error:
        detect(env, base_revision=1, client_request_id="source-change")
    assert error.value.code == "E_PRECUT_SOURCE_CHANGED"
    assert getattr(env.ss, "_precut_detection_locks", {}) == {}
    assert env.service.get(env.sid) == first


def test_replay_does_not_need_available_source_and_does_not_replace_new_head(env, monkeypatch):
    calls = stub_detect(monkeypatch)
    first = detect(env)
    second = env.service.decide(env.sid, 1, [{"candidate_id": "silence_0001", "decision": "accept"}], "accept")
    env.db.execute("DELETE FROM assets WHERE asset_id=?", (env.asset["asset_id"],))
    assert detect(env) == first
    assert env.service.get(env.sid) == second and len(calls) == 1


@pytest.mark.parametrize("spans", [[{"start": float("nan"), "end": 2}],
                                   [{"start": 3, "end": 2}], [{"start": 1}], None])
def test_malformed_detector_results_fail_atomically(env, monkeypatch, spans):
    monkeypatch.setattr(documents, "_detect_silence", lambda *args, **kwargs: spans)
    with pytest.raises(PrecutDocumentError) as error:
        detect(env)
    assert error.value.code == "E_PRECUT_DETECT"
    assert env.service.get(env.sid) is None
