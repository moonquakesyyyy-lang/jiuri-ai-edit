"""视频提交去重、重启与历史清理后的恢复。"""
import importlib
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def engine(tmp_path, monkeypatch, request):
    monkeypatch.syspath_prepend(str(ROOT / "legacy" / "app" / "src"))
    monkeypatch.setenv("BCH_STORE_DIR", str(tmp_path / "store"))
    import bch_portable
    import bch_license
    monkeypatch.setattr(bch_portable, "material_root", lambda: str(tmp_path / "materials"))
    monkeypatch.setattr(bch_portable, "output_root", lambda: str(tmp_path / "out"))
    monkeypatch.setattr(bch_license, "startup_renew", lambda: None)
    monkeypatch.setattr(bch_license, "block_new_tasks", lambda: (False, ""))
    ws = importlib.import_module("web_server")
    request.node.real_gen_video = ws.bch_video.gen_video
    manager = ws.JobManager(persist_path=str(tmp_path / "jobs.json"), keep=1)
    monkeypatch.setattr(ws, "JM", manager)
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: model_endpoint("fixture", official=False))
    calls = []
    monkeypatch.setattr(ws.bch_video, "gen_video", lambda *a, **k: (
        calls.append(a) or a[2], {"model": "local"}))
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda *a, **k: {})
    yield ws, manager, calls
    manager.pool.shutdown(wait=True)


def test_concurrent_and_restarted_request_is_submitted_once(engine, tmp_path):
    ws, manager, calls = engine
    body = ws.VideoGenBody(prompt="书本翻页", out=str(tmp_path / "video.mp4"), client_request_id="request_1")
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(lambda _: ws.video_gen(body), range(8)))
    assert len({item["job_id"] for item in replies}) == 1
    manager.pool.shutdown(wait=True)
    assert len(calls) == 1
    recovered = ws.JobManager(persist_path=str(tmp_path / "jobs.json"))
    try:
        ws.JM = recovered
        assert ws.video_gen(body) == {"job_id": replies[0]["job_id"], "duplicate": True}
        with pytest.raises(ws.HTTPException) as conflict:
            ws.video_gen(body.model_copy(update={"prompt": "内容改变"}))
        assert conflict.value.status_code == 409
        old_id = replies[0]["job_id"]
        del recovered.jobs[old_id]
        recovered._unpersist(old_id)
        with pytest.raises(ws.HTTPException) as missing:
            ws.video_gen(body)
        assert missing.value.status_code == 410
        assert len(calls) == 1
    finally:
        recovered.pool.shutdown(wait=True)


def test_legacy_submit_and_kind_capability(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"))
    assert ws.video_gen(body)["duplicate"] is False
    assert ws.video_gen(body)["duplicate"] is False
    manager.pool.shutdown(wait=True)
    assert len(calls) == 2
    seen = []
    monkeypatch.setattr(ws.bch_video, "capability", lambda **kw: seen.append(kw) or {"ready": True})
    assert ws.video_capability("r2v")["idempotent_submission"] is True
    assert seen == [{"kind": "r2v"}]
    assert ws.video_capability("i2v", "1080P")["idempotent_submission"] is True
    assert seen[-1] == {"kind": "i2v", "resolution": "1080P"}


def test_duration_rejected_before_queue_and_duplicate_survives_config_change(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda *a, **k: {
        "duration_values": [6, 10], "duration_note": "当前模型支持 6 / 10 秒"})
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"), duration=2, client_request_id="duration_1")
    with pytest.raises(ws.HTTPException) as invalid:
        ws.video_gen(body)
    assert invalid.value.status_code == 400
    assert not calls and not manager.jobs
    accepted = body.model_copy(update={"duration": 6})
    original = ws.video_gen(accepted)
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda *a, **k: {"duration_values": [10]})
    assert ws.video_gen(accepted) == {"job_id": original["job_id"], "duplicate": True}


@pytest.mark.parametrize("kind,model,official,proto,pid,expected", [
    ("t2v", "MiniMax-Hailuo-2.3", True, "minimax", "minimax", {"duration_values": [6, 10]}),
    ("t2v", "T2V-01", True, "minimax", "minimax", {"duration_values": [6]}),
    ("i2v", "MiniMax-H3", True, "minimax_v2", "minimax_v2", {"duration_min": 4, "duration_max": 15}),
    ("i2v", "MiniMax-H3-Max", True, "minimax_v2", "minimax_v2", {"duration_min": 5, "duration_max": 15}),
    ("t2v", "relay-model", False, "minimax", "minimax", {}),
])
def test_duration_contract_uses_existing_model_rules(engine, kind, model, official, proto, pid, expected):
    ws, _, _ = engine
    ep = {"minimax": official and proto == "minimax", "official": official, "proto": proto, "pid": pid}
    actual = ws.bch_video._duration_constraints(ep, kind, model)
    assert {key: actual[key] for key in expected} == expected
    if not expected:
        assert actual == {}


def model_endpoint(model, *, official=True, protocol="minimax"):
    return {"minimax": official and protocol == "minimax", "official": official,
            "proto": protocol, "pid": protocol, "model": model, "key": "fixture",
            "profile": "fixture", "provider": "fixture", "base": "", "host": ""}


@pytest.mark.parametrize("model,protocol,resolution,values,default,durations", [
    ("MiniMax-Hailuo-2.3", "minimax", "", ["768P", "1080P"], "768P", [6, 10]),
    ("MiniMax-Hailuo-2.3", "minimax", "1080p", ["768P", "1080P"], "768P", [6]),
    ("MiniMax-Hailuo-02", "minimax", "512P", ["512P", "768P", "1080P"], "768P", [6, 10]),
    ("I2V-01", "minimax", "720P", ["720P"], "720P", [6]),
    ("MiniMax-H3", "minimax_v2", "2K", ["768P", "2K"], "768P", None),
    ("MiniMax-H3-Highspeed", "minimax_v2", "480P", ["480P", "768P"], "768P", None),
    ("MiniMax-H3-Lite", "minimax_v2", "720P", ["480P", "768P"], "768P", None),
    ("MiniMax-H3-Max", "minimax_v2", "768P", ["480P", "768P"], "768P", None),
])
def test_resolution_capability_reuses_model_rules(engine, monkeypatch, model, protocol, resolution,
                                                 values, default, durations):
    ws, _, _ = engine
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: model_endpoint(model, protocol=protocol))
    monkeypatch.setattr(sys.modules["bch_profiles"], "list_profiles", lambda domain: ({}, {}))
    result = ws.bch_video.capability(kind="i2v", resolution=resolution)
    assert result["resolution_values"] == values
    assert result["default_resolution"] == default
    assert result["resolution_error"] == ""
    assert result["ready"] is True
    if durations is not None:
        assert result["duration_values"] == durations
    else:
        assert result["duration_min"] == (5 if model == "MiniMax-H3-Max" else 4)
        assert result["duration_max"] == 15


@pytest.mark.parametrize("model,protocol,resolution", [
    ("MiniMax-Hailuo-2.3", "minimax", "720P"),
    ("MiniMax-H3", "minimax_v2", "480P"),
    ("MiniMax-H3-Max", "minimax_v2", "2K"),
    ("MiniMax-H3", "minimax_v2", "1080P"),
])
def test_invalid_resolution_is_reported_and_rejected_before_queue(engine, tmp_path, monkeypatch,
                                                                  model, protocol, resolution):
    ws, manager, calls = engine
    endpoint = model_endpoint(model, protocol=protocol)
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: endpoint)
    monkeypatch.setattr(sys.modules["bch_profiles"], "list_profiles", lambda domain: ({}, {}))
    result = ws.bch_video.capability(kind="i2v", resolution=resolution)
    assert result["resolution_error"]
    assert "duration_values" not in result and "duration_min" not in result
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda kind, model, resolution, **kwargs:
                        ws.bch_video._duration_constraints(endpoint, kind, model, resolution))
    body = ws.VideoGenBody(kind="i2v", model=model, prompt="书本", out=str(tmp_path / "video.mp4"),
                           duration=6, resolution=resolution, client_request_id="invalid_resolution")
    with pytest.raises(ws.HTTPException) as invalid:
        ws.video_gen(body)
    assert invalid.value.status_code == 400
    assert not manager.jobs and not calls


def test_selected_resolution_controls_duration_before_queue(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    endpoint = model_endpoint("MiniMax-Hailuo-2.3")
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda kind, model, resolution, **kwargs:
                        ws.bch_video._duration_constraints(endpoint, kind, model, resolution))
    body = ws.VideoGenBody(kind="i2v", model=endpoint["model"], prompt="书本", out=str(tmp_path / "video.mp4"),
                           duration=10, resolution="1080P", client_request_id="selected_resolution")
    with pytest.raises(ws.HTTPException) as invalid:
        ws.video_gen(body)
    assert invalid.value.status_code == 400
    assert not manager.jobs and not calls


@pytest.mark.parametrize("model,protocol,official", [
    ("relay-model", "minimax", False),
    ("relay-model", "minimax_v2", False),
    ("unknown-model", "minimax", True),
    ("S2V-01", "minimax", True),
])
def test_resolution_without_known_matrix_stays_free(engine, monkeypatch, model, protocol, official):
    ws, _, _ = engine
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind:
                        model_endpoint(model, official=official, protocol=protocol))
    monkeypatch.setattr(sys.modules["bch_profiles"], "list_profiles", lambda domain: ({}, {}))
    result = ws.bch_video.capability(kind="r2v", resolution="custom-tier")
    assert result["resolution_values"] == []
    assert result["default_resolution"] == ""
    assert result["resolution_error"] == ""


@pytest.mark.parametrize("missing", ["key", "model"])
def test_unready_capability_keeps_resolution_contract(engine, monkeypatch, missing):
    ws, _, _ = engine
    endpoint = model_endpoint("MiniMax-H3", protocol="minimax_v2")
    endpoint[missing] = ""
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: endpoint)
    monkeypatch.setattr(sys.modules["bch_profiles"], "list_profiles", lambda domain: ({}, {}))
    result = ws.bch_video.capability(kind="i2v", resolution="768P")
    assert result["ready"] is False
    assert result["resolution_values"] == []
    assert result["default_resolution"] == ""
    assert result["resolution_error"] == ""


def test_resolution_survives_job_and_idempotent_recovery(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    seen = []
    monkeypatch.setattr(ws.bch_video, "gen_video", lambda *args, **kwargs:
                        (seen.append(kwargs) or args[2], {"model": "fixture"}))
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"),
                           resolution="768P", client_request_id="resolution_recovery")
    first = ws.video_gen(body)
    manager.pool.shutdown(wait=True)
    assert seen[0]["resolution"] == "768P"
    assert ws.video_gen(body) == {"job_id": first["job_id"], "duplicate": True}
    with pytest.raises(ws.HTTPException) as conflict:
        ws.video_gen(body.model_copy(update={"resolution": "1080P"}))
    assert conflict.value.status_code == 409
    assert len(seen) == 1


def test_provider_signature_covers_public_identity_and_excludes_credentials(engine, monkeypatch):
    ws, _, _ = engine
    original = model_endpoint("MiniMax-Hailuo-2.3")
    original.update(base="https://source.example/v1", profile="original")
    signature = ws.bch_video.provider_signature("i2v", original)
    assert len(signature) == 64
    reordered = dict(reversed(list(original.items())))
    assert ws.bch_video.provider_signature("i2v", reordered) == signature
    rotated = {**original, "key": "rotated-fixture"}
    assert ws.bch_video.provider_signature("i2v", rotated) == signature
    for field in ("profile", "provider", "proto", "base", "model"):
        assert ws.bch_video.provider_signature("i2v", {**original, field: "changed"}) != signature
    assert ws.bch_video.provider_signature("t2v", original) != signature
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: original)
    monkeypatch.setattr(sys.modules["bch_profiles"], "list_profiles", lambda domain: ({}, {}))
    result = ws.bch_video.capability(kind="i2v")
    assert result["provider_signature"] == signature
    assert "key" not in result


def test_changed_signature_rejected_before_queue(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    original = model_endpoint("old-model", official=False)
    signature = ws.bch_video.provider_signature("t2v", original)
    current = {**original, "profile": "changed", "model": "new-model"}
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: current)
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"),
                           provider_signature=signature, client_request_id="changed_provider")
    with pytest.raises(ws.HTTPException) as invalid:
        ws.video_gen(body)
    assert invalid.value.status_code == 409
    assert not manager.jobs and not calls


@pytest.mark.parametrize("signed", [False, True])
def test_queued_generation_freezes_endpoint_and_keeps_credentials_in_memory(engine, tmp_path, monkeypatch,
                                                                           request, signed):
    import json
    import threading
    ws, manager, _ = engine
    original = model_endpoint("old-model", official=False)
    original.update(base="https://source.example/v1", profile="original", key="private-queue-fixture")
    original_key = original["key"]
    original_base = original["base"]
    original_profile = original["profile"]
    signature = ws.bch_video.provider_signature("t2v", original) if signed else ""
    endpoint_calls, requests, saved_endpoints = [], [], []
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: endpoint_calls.append(kind) or original)
    monkeypatch.setattr(ws.bch_video, "gen_video", request.node.real_gen_video)

    def checked_constraints(kind, model, resolution, *, endpoint_snapshot):
        assert endpoint_snapshot["profile"] == original_profile
        assert model == "old-model"
        return ws.bch_video._duration_constraints(endpoint_snapshot, kind, model, resolution)

    monkeypatch.setattr(ws.bch_video, "duration_constraints", checked_constraints)

    def local_request(url, key, method="GET", body=None, **kwargs):
        requests.append((url, key, body))
        assert bool(key == original_key)
        assert kwargs["ep"]["profile"] == original_profile
        if url.endswith("/video_generation"):
            return {"task_id": "fixture-task"}
        if "/query/video_generation?" in url:
            return {"status": "Success", "file_id": "fixture-file", "video_width": 640, "video_height": 360}
        if "/files/retrieve?" in url:
            return {"file": {"download_url": "https://media.example/result.mp4"}}
        raise AssertionError("Unexpected local request")

    def local_save(url, dst, log, ep=None):
        assert bool(ep["key"] == original_key)
        saved_endpoints.append(dict(ep))
        Path(dst).write_bytes(b"local-video")
        return str(dst)

    monkeypatch.setattr(ws.bch_video, "_req", local_request)
    monkeypatch.setattr(ws.bch_video, "_save", local_save)
    occupied, release = threading.Event(), threading.Event()

    def blocker(runner, log):
        occupied.set()
        assert release.wait(10)
        return []

    manager.submit("local", "blocker", blocker)
    assert occupied.wait(5)
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "snapshot.mp4"),
                           provider_signature=signature, client_request_id="snapshot_request")
    try:
        reply = ws.video_gen(body)
        assert manager.jobs[reply["job_id"]].status == "queued"
        assert endpoint_calls == ["t2v"]
        original.update(profile="changed", base="https://changed.example/v1", model="new-model", key="new-fixture")

        def unexpected_endpoint(kind):
            raise AssertionError("Endpoint was read after queuing")

        monkeypatch.setattr(ws.bch_video, "_endpoint", unexpected_endpoint)
        assert ws.video_gen(body) == {"job_id": reply["job_id"], "duplicate": True}
    finally:
        release.set()
    manager.pool.shutdown(wait=True)
    job = manager.jobs[reply["job_id"]]
    assert job.status == "done", job.error
    assert len(requests) == 3
    assert all(url.startswith(original_base) for url, _, _ in requests)
    assert requests[0][2]["model"] == "old-model"
    assert saved_endpoints[0]["profile"] == original_profile
    ledger = json.dumps(job.to_record(), ensure_ascii=False)
    assert bool(original_key not in ledger)
    assert "endpoint_snapshot" not in ledger
    for file in tmp_path.rglob("*.json"):
        assert bool(original_key not in file.read_text(encoding="utf-8"))


def test_signed_recovery_keeps_original_job_after_provider_changes(engine, tmp_path, monkeypatch):
    ws, manager, calls = engine
    original = model_endpoint("old-model", official=False)
    endpoint_reads = []
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: endpoint_reads.append(kind) or original)
    signature = ws.bch_video.provider_signature("t2v", original)
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"),
                           provider_signature=signature, client_request_id="signed_recovery")
    first = ws.video_gen(body)
    manager.pool.shutdown(wait=True)
    original.update(profile="changed", model="changed-model")
    recovered = ws.JobManager(persist_path=str(tmp_path / "jobs.json"))
    try:
        ws.JM = recovered
        assert ws.video_gen(body) == {"job_id": first["job_id"], "duplicate": True}
        assert endpoint_reads == ["t2v"]
        with pytest.raises(ws.HTTPException) as conflict:
            ws.video_gen(body.model_copy(update={"provider_signature": "f" * 64}))
        assert conflict.value.status_code == 409
        assert len(calls) == 1
    finally:
        recovered.pool.shutdown(wait=True)


def test_unsigned_old_digest_recovers_after_signature_field_added(engine, tmp_path, monkeypatch):
    import hashlib
    import json
    ws, manager, calls = engine
    body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "video.mp4"), client_request_id="old_shape")
    old_payload = body.model_dump(exclude={"client_request_id", "provider_signature"})
    digest = hashlib.sha256(json.dumps(old_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    job = ws.Job("existing-old-job", "video_gen", "video")
    job.status = "done"
    job.submission = {"client_request_id": "old_shape", "digest": digest}
    manager.jobs[job.id] = job
    manager.video_requests.put("old_shape", {"job_id": job.id, "digest": digest})
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: pytest.fail("Existing job re-resolved provider"))
    assert ws.video_gen(body) == {"job_id": job.id, "duplicate": True}
    assert not calls


def test_crun_image_upload_uses_endpoint_snapshot(engine, tmp_path, monkeypatch):
    import io
    ws, _, _ = engine
    snapshot = model_endpoint("bytedance/seedance2-5-i2v", official=False, protocol="crun")
    snapshot.update(base="https://source.example", key="private-upload-fixture")
    image = tmp_path / "frame.png"
    image.write_bytes(b"frame")
    requests = []

    def request_upload(url, key, **kwargs):
        requests.append(url)
        assert bool(key == snapshot["key"])
        assert kwargs["ep"] is snapshot
        return {"code": 200, "data": {"presigned_url": "https://upload.example/frame",
                                      "file_url": "https://media.example/frame.png"}}

    class Uploaded(io.BytesIO):
        status = 200

    monkeypatch.setattr(ws.bch_video, "_req", request_upload)
    monkeypatch.setattr(ws.bch_video.urllib.request, "urlopen", lambda *a, **k: Uploaded())
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda kind: pytest.fail("Upload re-resolved provider"))
    body = ws.bch_video._crun_body("i2v", "书本", snapshot["model"], 6, "720p", "",
                                    str(image), None, ep=snapshot)
    assert requests[0].startswith(snapshot["base"])
    assert body["input"]["img_urls"] == ["https://media.example/frame.png"]


def test_running_cloud_video_does_not_claim_cancellation(engine):
    ws, manager, _ = engine
    job = ws.Job("cloud-running", "video_gen", "video")
    job.status = "running"
    manager.jobs[job.id] = job
    with pytest.raises(ws.HTTPException) as error:
        manager.cancel(job.id)
    assert error.value.status_code == 409
    assert job.status == "running" and job.cancelled is False


def test_queued_video_cancels_before_provider_call(engine, tmp_path):
    import threading
    ws, manager, calls = engine
    occupied = threading.Event()
    release = threading.Event()
    def blocker(runner, log):
        occupied.set()
        assert release.wait(10)
        return []
    manager.submit("local", "blocker", blocker)
    assert occupied.wait(5)
    try:
        body = ws.VideoGenBody(prompt="书本", out=str(tmp_path / "queued.mp4"))
        jid = ws.video_gen(body)["job_id"]
        assert manager.cancel(jid) is True
        assert manager.jobs[jid].status == "cancelled"
        assert not calls
    finally:
        release.set()
