"""Image job idempotency, restart recovery, and frozen model admission."""
from __future__ import annotations

import copy
import importlib
import base64
import hashlib
import io
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def image_engine(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "legacy" / "app" / "src"))
    monkeypatch.setenv("BCH_STORE_DIR", str(tmp_path / "store"))
    import bch_portable
    import bch_license

    monkeypatch.setattr(bch_portable, "material_root", lambda: str(tmp_path / "materials"))
    monkeypatch.setattr(bch_portable, "output_root", lambda: str(tmp_path / "out"))
    monkeypatch.setattr(bch_license, "startup_renew", lambda: None)
    monkeypatch.setattr(bch_license, "block_new_tasks", lambda: (False, ""))
    ws = importlib.import_module("web_server")
    monkeypatch.setattr(ws, "_ACCESS_TOKEN", ws.LocalToken(tmp_path / "engine-token.txt"))
    monkeypatch.setattr(ws._bch_access, "enabled", lambda: False)
    original_open = urllib.request.urlopen

    def local_open(request, *args, **kwargs):
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        assert urlsplit(url).hostname == "127.0.0.1", "Only loopback fixture traffic is allowed"
        return original_open(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", local_open)
    jobs_path = str(tmp_path / "jobs.json")
    manager = ws.JobManager(persist_path=jobs_path, keep=10)
    monkeypatch.setattr(ws, "JM", manager)
    current = {"ai_provider": "custom", "ai_base_url": "https://images.example/v1",
               "images_url": "https://images.example/v1/images/generations",
               "ai_image_model": "image-v1", "profile": "fixture-image", "ai_key": "fixture-key"}
    monkeypatch.setattr(ws.bch_ai, "resolve_cfg", lambda **_kwargs: copy.deepcopy(current))
    yield ws, manager, jobs_path, current, tmp_path
    manager.pool.shutdown(wait=True)


def _wait(job):
    assert job.future is not None
    job.future.result(timeout=10)


def _write_image(dst, image_format="PNG"):
    path = Path(dst)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), "navy").save(path, format=image_format)
    return str(path), path.stat().st_size


def _body(engine, **updates):
    ws, _manager, _jobs_path, current, tmp_path = engine
    return ws.ImageJobBody(**{
        "prompt": "绘本场景", "out": str(tmp_path / "out" / "scene.png"),
        "client_request_id": "image_contract", "provider_signature": ws._image_signature(current),
        **updates,
    })


def test_image_same_request_replay_and_worker_use_frozen_endpoint(image_engine, monkeypatch):
    ws, manager, _jobs_path, current, tmp_path = image_engine
    entered = Event()
    release = Event()
    calls = []

    def fake_gen(prompt, dst, size=None, profile=None, log=print, endpoint_snapshot=None, **_kwargs):
        calls.append({"prompt": prompt, "size": size, "cfg": copy.deepcopy(endpoint_snapshot)})
        entered.set()
        assert release.wait(timeout=10)
        return _write_image(dst)

    monkeypatch.setattr(ws.bch_image, "gen_image", fake_gen)
    signature = ws._image_signature(current)
    body = ws.ImageJobBody(prompt="绘本关键帧", size="1024x1536",
                           out=str(tmp_path / "out" / "keyframe.png"),
                           client_request_id="image_request_1", provider_signature=signature)
    stale = body.model_copy(update={"provider_signature": "stale-signature"})
    with pytest.raises(ws.HTTPException) as changed_before_submit:
        ws.image_job(stale)
    assert changed_before_submit.value.status_code == 409
    assert not manager.jobs
    first = ws.image_job(body)
    second = ws.image_job(body)
    assert first == {"job_id": second["job_id"], "duplicate": False}
    assert second == {"job_id": first["job_id"], "duplicate": True}
    job = manager.jobs[first["job_id"]]
    assert entered.wait(timeout=10)

    current.update(ai_base_url="https://changed.example/v1",
                   images_url="https://changed.example/v1/images/generations",
                   ai_image_model="image-v2", ai_key="changed-key")
    assert ws.image_job(body) == {"job_id": first["job_id"], "duplicate": True}
    release.set()
    _wait(job)

    assert job.status == "done"
    assert len(calls) == 1
    assert calls[0]["cfg"]["images_url"] == "https://images.example/v1/images/generations"
    assert calls[0]["cfg"]["ai_image_model"] == "image-v1"
    assert job.submission["provider_signature"] == signature


def test_image_request_replays_after_restart_and_returns_410_after_history_cleanup(image_engine,
                                                                                     monkeypatch):
    ws, manager, jobs_path, current, tmp_path = image_engine
    calls = []

    def fake_gen(prompt, dst, size=None, profile=None, log=print, endpoint_snapshot=None, **_kwargs):
        calls.append(copy.deepcopy(endpoint_snapshot))
        return _write_image(dst)

    monkeypatch.setattr(ws.bch_image, "gen_image", fake_gen)
    signature = ws._image_signature(current)
    body = ws.ImageJobBody(prompt="场景图", size="1536x1024",
                           out=str(tmp_path / "out" / "scene.png"),
                           client_request_id="image_request_restart", provider_signature=signature)
    first = ws.image_job(body)
    _wait(manager.jobs[first["job_id"]])
    assert len(calls) == 1

    manager.pool.shutdown(wait=True)
    recovered = ws.JobManager(persist_path=jobs_path, keep=10)
    monkeypatch.setattr(ws, "JM", recovered)
    try:
        assert recovered.jobs[first["job_id"]].status == "done"
        assert ws.image_job(body) == {"job_id": first["job_id"], "duplicate": True}
        with pytest.raises(ws.HTTPException) as conflict:
            ws.image_job(body.model_copy(update={"prompt": "已修改的场景图"}))
        assert conflict.value.status_code == 409
        del recovered.jobs[first["job_id"]]
        recovered._unpersist(first["job_id"])
        with pytest.raises(ws.HTTPException) as expired:
            ws.image_job(body)
        assert expired.value.status_code == 410
        assert len(calls) == 1
    finally:
        recovered.pool.shutdown(wait=True)


def test_image_capability_reports_frozen_openai_image_contract(image_engine):
    ws, _manager, _jobs_path, current, _tmp_path = image_engine
    capability = ws.image_capability()
    assert capability == {
        "ready": True,
        "reason": "",
        "provider": "custom",
        "model": "image-v1",
        "profile": "fixture-image",
        "provider_signature": ws._image_signature(current),
        "protocol": "openai",
        "sizes": ["1024x1536", "1536x1024", "1024x1024"],
        "idempotent_submission": True,
        "count_min": 1,
        "count_max": 8,
        "count_mode": "sequential",
    }


@pytest.mark.parametrize("count", range(1, 9))
def test_image_count_maps_each_output_size_and_frozen_endpoint(image_engine, monkeypatch, count):
    ws, manager, _jobs_path, current, _tmp_path = image_engine
    calls = []
    original = copy.deepcopy(current)

    def generate(prompt, dst, size=None, endpoint_snapshot=None, **_kwargs):
        calls.append((prompt, dst, size, copy.deepcopy(endpoint_snapshot)))
        endpoint_snapshot["ai_key"] = "worker-mutated-key"
        current.update(images_url="https://changed.example/v1/images/generations", ai_key="rotated-key")
        return _write_image(Path(dst).with_suffix(".jpg"), "JPEG")

    monkeypatch.setattr(ws.bch_image, "gen_image", generate)
    body = _body(image_engine, count=count, size="1536x1024")
    first = ws.image_job(body)
    job = manager.jobs[first["job_id"]]
    _wait(job)
    assert job.status == "done", job.error
    expected = [Path(body.out)] if count == 1 else [
        Path(body.out).with_name(f"scene_{index + 1:02d}.png") for index in range(count)]
    assert len(calls) == count
    assert [call[1] for call in calls] == [str(path) for path in expected]
    assert all(call[0] == body.prompt and call[2] == body.size and call[3] == original for call in calls)
    assert job.outputs == [str(path.with_suffix(".jpg")) for path in expected]
    assert job.result == {"model": "image-v1", "count": count,
                          "size_bytes": sum(Path(path).stat().st_size for path in job.outputs)}
    assert job.progress == 100
    assert ws.image_job(body) == {"job_id": job.id, "duplicate": True}
    assert manager.image_requests.names() == [body.client_request_id]
    assert "fixture-key" not in json.dumps(job.to_record())


@pytest.mark.parametrize("count", [0, 9, -1, True, False, "2", 2.0, 2.5, None])
def test_image_count_rejected_before_admission(image_engine, count):
    ws, manager, _jobs_path, _current, _tmp_path = image_engine
    payload = _body(image_engine).model_dump()
    payload["count"] = count
    with TestClient(ws.app) as client:
        response = client.post("/api/image/jobs", json=payload)
    assert response.status_code == 422, response.text
    assert not manager.jobs and not manager.image_requests.names()


@pytest.mark.parametrize("changes", [
    {"prompt": "   "}, {"prompt": 123}, {"size": "auto"}, {"out": "relative.png"},
    {"out": "C:/image.mp4"}, {"client_request_id": "bad request"},
    {"client_request_id": "image_contract\n"}, {"provider_signature": "wrong"},
    {"fixture": True}, {"planned": True}, {"profile": "unbound"},
])
def test_image_strict_contract_rejects_invalid_fields(image_engine, changes):
    ws, manager, _jobs_path, _current, _tmp_path = image_engine
    with TestClient(ws.app) as client:
        response = client.post("/api/image/jobs", json={**_body(image_engine).model_dump(), **changes})
    assert response.status_code == 422, response.text
    assert not manager.jobs


@pytest.mark.parametrize("field,value", [
    ("prompt", "另一场景"), ("size", "1024x1024"), ("count", 2),
    ("provider_signature", "f" * 64), ("out", "other.png"),
])
def test_image_digest_conflicts_on_each_generation_input(image_engine, monkeypatch, field, value):
    ws, manager, _jobs_path, _current, tmp_path = image_engine
    monkeypatch.setattr(ws.bch_image, "gen_image", lambda _prompt, dst, **_kwargs: _write_image(dst))
    body = _body(image_engine)
    first = ws.image_job(body)
    _wait(manager.jobs[first["job_id"]])
    if field == "out":
        value = str(tmp_path / "out" / value)
    with pytest.raises(ws.HTTPException) as conflict:
        ws.image_job(body.model_copy(update={field: value}))
    assert conflict.value.status_code == 409
    assert len(manager.jobs) == 1


def test_image_concurrent_loss_recovery_is_get_only_and_durable(image_engine, monkeypatch):
    ws, manager, jobs_path, current, _tmp_path = image_engine
    calls = []
    monkeypatch.setattr(ws.bch_image, "gen_image", lambda _prompt, dst, **_kwargs: (
        calls.append(dst) or _write_image(dst)))
    body = _body(image_engine, count=3)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _index: ws.image_job(body), range(8)))
    assert sum(not reply["duplicate"] for reply in responses) == 1
    job_id = responses[0]["job_id"]
    _wait(manager.jobs[job_id])
    manager.pool.shutdown(wait=True)
    recovered = ws.JobManager(persist_path=jobs_path, keep=10)
    monkeypatch.setattr(ws, "JM", recovered)
    monkeypatch.setattr(ws.bch_ai, "resolve_cfg", lambda **_kwargs: pytest.fail("Recovery resolved provider"))
    current.clear()
    try:
        before = Path(jobs_path + ".image-requests.json").read_bytes()
        with TestClient(ws.app) as client:
            for _index in range(3):
                response = client.get("/api/image/requests/" + body.client_request_id)
                assert response.status_code == 200
                data = response.json()
                assert data["state"] == "known" and data["job_id"] == job_id
                assert data["job"]["client_request_id"] == body.client_request_id
                assert data["job"]["provider_signature"] == body.provider_signature
                assert data["job"]["status"] == data["job"]["state"] == "done"
                assert len(data["job"]["outputs"]) == len(data["job"]["media_urls"]) == 3
            assert client.get("/api/image/requests/unseen").json() == {
                "client_request_id": "unseen", "state": "unknown"}
            del recovered.jobs[job_id]
            recovered._unpersist(job_id)
            assert client.get("/api/image/requests/" + body.client_request_id).json() == {
                "client_request_id": body.client_request_id, "job_id": job_id, "state": "missing"}
        assert Path(jobs_path + ".image-requests.json").read_bytes() == before
        assert recovered.image_requests.names() == [body.client_request_id]
        assert len(calls) == 3
    finally:
        recovered.pool.shutdown(wait=True)


@pytest.mark.parametrize("state", ["queued", "running", "error", "cancelled", "interrupted"])
def test_image_typed_readback_matches_existing_job_state(image_engine, state):
    ws, manager, _jobs_path, current, _tmp_path = image_engine
    job = ws.Job("j_state", "image_gen", "图片生成")
    job.status = state
    job.submission = {"client_request_id": "readback", "provider_signature": ws._image_signature(current)}
    manager.jobs[job.id] = job
    typed = ws.image_job_detail(job.id)
    generic = ws.job_detail(job.id)
    assert all(typed[key] == value for key, value in generic.items())
    assert typed["job_id"] == job.id and typed["state"] == state and typed["media_urls"] == []


def test_image_restart_marks_active_job_interrupted_without_resubmission(image_engine, monkeypatch):
    ws, manager, jobs_path, current, _tmp_path = image_engine
    job = ws.Job("j_interrupted", "image_gen", "图片生成")
    job.status = "running"
    job.submission = {"client_request_id": "interrupted", "digest": "stored-digest",
                      "provider_signature": ws._image_signature(current)}
    manager._persist(job)
    recovered = ws.JobManager(persist_path=jobs_path)
    monkeypatch.setattr(ws, "JM", recovered)
    try:
        before = Path(jobs_path).read_bytes()
        data = ws.image_request_detail("interrupted")
        assert data["state"] == "known" and data["job"]["state"] == "interrupted"
        assert data["job"]["outputs"] == []
        assert Path(jobs_path).read_bytes() == before
    finally:
        recovered.pool.shutdown(wait=True)


@pytest.mark.parametrize("result", ["missing", "planned", "fake", "wrong_stem", "wrong_parent", "html", "gif"])
def test_image_worker_rejects_invalid_or_planned_outputs(image_engine, monkeypatch, result):
    ws, manager, _jobs_path, _current, tmp_path = image_engine

    def generate(_prompt, dst, **_kwargs):
        path = Path(dst)
        if result == "missing":
            return str(path), 4096
        if result in ("planned", "fake", "html"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((result * 400).encode())
            return str(path), path.stat().st_size
        if result == "wrong_stem":
            path = path.with_stem("other")
        if result == "wrong_parent":
            path = tmp_path / "other" / path.name
        return _write_image(path, "GIF" if result == "gif" else "PNG")

    monkeypatch.setattr(ws.bch_image, "gen_image", generate)
    job_id = ws.image_job(_body(image_engine))["job_id"]
    job = manager.jobs[job_id]
    _wait(job)
    assert job.status == "error" and job.error
    assert job.outputs == [] and ws.image_job_detail(job_id)["media_urls"] == []
    with pytest.raises(ws.HTTPException) as unavailable:
        ws.image_job_media(job_id, 0)
    assert unavailable.value.status_code == 404


def test_image_media_is_bound_to_registered_outputs_and_content(image_engine, monkeypatch):
    ws, manager, _jobs_path, _current, tmp_path = image_engine
    monkeypatch.setattr(ws.bch_image, "gen_image", lambda _prompt, dst, **_kwargs: _write_image(dst))
    job_id = ws.image_job(_body(image_engine))["job_id"]
    job = manager.jobs[job_id]
    _wait(job)
    with TestClient(ws.app) as client:
        route = f"/api/image/jobs/{job_id}/media/0"
        response = client.get(route)
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"
        assert response.content == Path(job.outputs[0]).read_bytes()
        assert response.headers["cache-control"] == "no-store"
        assert client.get(route.replace("/0", "/-1")).status_code == 404
        assert client.get(route.replace("/0", "/1")).status_code == 404
        unrelated, _size = _write_image(tmp_path / "private.png")
        job.outputs[0] = unrelated
        assert client.get(route).status_code == 404
        job.outputs[0] = job.submission["output_paths"][0]
        Path(job.outputs[0]).write_text("<html>planned</html>")
        assert client.get(route).status_code == 404
        manager.jobs["j_video"] = ws.Job("j_video", "video_gen", "视频生成")
        assert client.get("/api/image/jobs/j_video").status_code == 404
        assert client.get("/api/image/jobs/missing").status_code == 404


def test_image_output_link_is_rejected_before_provider(image_engine, monkeypatch):
    ws, manager, _jobs_path, _current, tmp_path = image_engine
    original = Path.is_symlink
    linked = tmp_path / "out"
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == linked or original(path))
    linked.mkdir()
    with pytest.raises(ws.HTTPException) as error:
        ws.image_job(_body(image_engine, count=8))
    assert error.value.status_code == 422 and not manager.jobs


def test_image_batch_failure_is_terminal_and_replay_does_not_repeat_partial_calls(image_engine, monkeypatch):
    ws, manager, _jobs_path, _current, _tmp_path = image_engine
    calls = []

    def generate(_prompt, dst, **_kwargs):
        calls.append(dst)
        if len(calls) == 2:
            raise RuntimeError("fixture provider failure")
        return _write_image(dst)

    monkeypatch.setattr(ws.bch_image, "gen_image", generate)
    body = _body(image_engine, count=3)
    reply = ws.image_job(body)
    job = manager.jobs[reply["job_id"]]
    _wait(job)
    assert job.status == "error" and len(calls) == 2
    assert ws.image_job(body) == {"job_id": job.id, "duplicate": True}
    assert ws.image_request_detail(body.client_request_id)["job"]["state"] == "error"
    assert len(calls) == 2


def test_image_real_worker_posts_once_per_image_to_loopback_fixture(image_engine):
    ws, manager, _jobs_path, current, _tmp_path = image_engine
    stream = io.BytesIO()
    Image.effect_noise((64, 64), 100).convert("RGB").save(stream, format="PNG")
    image_bytes = stream.getvalue()
    assert len(image_bytes) > 1024
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append((self.path, self.headers.get("Authorization"),
                          json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            content = json.dumps({"data": [{"b64_json": base64.b64encode(image_bytes).decode()}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    current.update(ai_base_url=f"http://127.0.0.1:{server.server_port}/v1",
                   images_url=f"http://127.0.0.1:{server.server_port}/v1/images/generations")
    try:
        body = _body(image_engine, count=2, size="1024x1024")
        reply = ws.image_job(body)
        job = manager.jobs[reply["job_id"]]
        _wait(job)
        assert job.status == "done", job.error
        assert len(calls) == 2 and len(job.outputs) == 2
        assert all(call == ("/v1/images/generations", "Bearer fixture-key", {
            "model": "image-v1", "prompt": body.prompt, "n": 1, "size": "1024x1024"}) for call in calls)
        assert all(Path(path).read_bytes() == image_bytes for path in job.outputs)
        assert ws.image_request_detail(body.client_request_id)["state"] == "known"
        assert len(calls) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_image_snapshot_capability_and_submission_use_override_without_role_or_secret_records(image_engine,
                                                                                             monkeypatch):
    ws, manager, jobs_path, _current, tmp_path = image_engine
    real_resolve = importlib.reload(ws.bch_ai).resolve_cfg
    monkeypatch.setattr(ws.bch_ai, "load_params", lambda: {})
    snapshot = {"ai_provider": "custom", "ai_base_url": "https://selected.example/v1",
                "ai_api_path": "/chat/completions", "ai_model": "selected-chat",
                "ai_image_model": "selected-image", "ai_key": "internal-selected-secret"}
    calls = []

    def resolve(**kwargs):
        calls.append(copy.deepcopy(kwargs))
        assert set(kwargs) == {"override"}
        return real_resolve(**kwargs)

    monkeypatch.setattr(ws.bch_ai, "resolve_cfg", resolve)
    generated = []

    def generate(_prompt, dst, endpoint_snapshot=None, **_kwargs):
        generated.append(copy.deepcopy(endpoint_snapshot))
        return _write_image(dst)

    monkeypatch.setattr(ws.bch_image, "gen_image", generate)
    capability = ws.image_snapshot_capability(ws.ImageCapabilityBody(endpoint_snapshot=snapshot))
    expected_cfg = real_resolve(override=snapshot)
    assert capability["ready"] and capability["model"] == "selected-image"
    assert capability["provider_signature"] == ws._image_signature(expected_cfg)
    body = _body(image_engine, provider_signature=capability["provider_signature"], endpoint_snapshot=snapshot)
    reply = ws.image_job(body)
    job = manager.jobs[reply["job_id"]]
    _wait(job)
    assert job.status == "done", job.error
    assert len(calls) == 2 and generated == [expected_cfg]
    assert generated[0]["images_url"] == "https://selected.example/v1/images/generations"
    assert not (tmp_path / "store" / "语音参数.json").exists()
    assert "internal-selected-secret" not in json.dumps(job.to_record())
    assert "internal-selected-secret" not in Path(jobs_path).read_text(encoding="utf-8")
    replay = body.model_copy(update={"endpoint_snapshot": {**snapshot, "ai_key": "rotated-secret"}})
    assert ws.image_job(replay) == {"job_id": job.id, "duplicate": True}
    assert len(calls) == 2


def test_image_default_count_digest_matches_existing_single_output_ledger(image_engine, monkeypatch):
    ws, manager, _jobs_path, _current, _tmp_path = image_engine
    monkeypatch.setattr(ws.bch_image, "gen_image", lambda _prompt, dst, **_kwargs: _write_image(dst))
    body = _body(image_engine)
    reply = ws.image_job(body)
    job = manager.jobs[reply["job_id"]]
    _wait(job)
    legacy_payload = body.model_dump(exclude={"client_request_id", "endpoint_snapshot", "count"})
    legacy_digest = hashlib.sha256(json.dumps(legacy_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert job.submission["digest"] == legacy_digest


@pytest.mark.parametrize("route,payload", [
    ("/api/ai/chat", {"prompt": "测试"}), ("/api/ai/test", {"prompt": "测试"}),
    ("/api/image/capability", {}), ("/api/image/jobs", {}),
    ("/api/video/capability", {}), ("/api/video/gen", {"prompt": "测试"}),
])
def test_internal_snapshot_requires_engine_credential_even_when_legacy_guard_is_off(image_engine, route, payload):
    ws, manager, _jobs_path, _current, _tmp_path = image_engine
    with TestClient(ws.app) as client:
        response = client.post(route, json={**payload, "endpoint_snapshot": {"ai_key": "internal-secret"}})
    assert response.status_code == 401
    assert not manager.jobs and "internal-secret" not in response.text


def test_internal_image_snapshot_accepts_engine_token(image_engine):
    ws, _manager, _jobs_path, _current, _tmp_path = image_engine
    with TestClient(ws.app) as client:
        response = client.post("/api/image/capability", json={"endpoint_snapshot": {}},
                               headers={"X-BCH-Token": ws._ACCESS_TOKEN.get()})
    assert response.status_code == 200 and response.json()["ready"]


@pytest.mark.parametrize("snapshot", [None, {"ai_provider": "custom", "ai_model": "chosen", "ai_key": "internal"}])
def test_chat_snapshot_is_resolved_without_role_and_keeps_legacy_profile_behavior(image_engine, monkeypatch,
                                                                                snapshot):
    ws, _manager, _jobs_path, _current, _tmp_path = image_engine
    calls = []
    monkeypatch.setattr(ws.bch_ai, "resolve_cfg", lambda **kwargs: calls.append(kwargs) or {"ai_model": "chosen"})
    monkeypatch.setattr(ws.bch_ai, "chat", lambda cfg, *args, **kwargs: {"reply": cfg["ai_model"]})
    body = ws.AiChatBody(prompt="绘本方案", profile="legacy-profile", endpoint_snapshot=snapshot)
    assert ws.ai_chat(body) == {"ok": True, "reply": "chosen"}
    assert calls == ([{"override": snapshot}] if snapshot is not None else [
        {"profile": "legacy-profile", "role": "chat"}])


def test_video_snapshot_capability_delegates_frozen_endpoint_and_model(image_engine, monkeypatch):
    ws, _manager, _jobs_path, _current, _tmp_path = image_engine
    calls = []
    snapshot = {"proto": "openai_video", "key": "private-video", "model": "chosen-video"}
    monkeypatch.setattr(ws.bch_video, "capability", lambda **kwargs: calls.append(kwargs) or {"ready": True})
    body = ws.VideoCapabilityBody(endpoint_snapshot=snapshot, kind="i2v", resolution="720P", model="chosen-video")
    assert ws.video_snapshot_capability(body) == {"ready": True, "idempotent_submission": True}
    assert calls == [{"endpoint_snapshot": snapshot, "kind": "i2v", "resolution": "720P", "model": "chosen-video"}]
    assert calls[0]["endpoint_snapshot"] is not body.endpoint_snapshot


def test_video_snapshot_submission_binds_signature_and_excludes_secrets_from_ledger(image_engine, monkeypatch):
    ws, manager, jobs_path, _current, tmp_path = image_engine
    snapshot = {"proto": "openai_video", "pid": "openai_video", "key": "private-video",
                "model": "chosen-video", "base": "https://chosen.example/v1", "profile": "chosen"}
    monkeypatch.setattr(ws.bch_video, "_endpoint", lambda *_args: pytest.fail("Used global endpoint"))
    monkeypatch.setattr(ws.bch_video, "_resolved_model", lambda kind, cfg, model: model or cfg["model"])
    monkeypatch.setattr(ws.bch_video, "duration_constraints", lambda *_args, **_kwargs: {})
    calls = []

    def generate(_kind, _prompt, dst, **kwargs):
        calls.append(copy.deepcopy(kwargs))
        return dst, {"model": "chosen-video", "width": 640, "height": 360}

    monkeypatch.setattr(ws.bch_video, "gen_video", generate)
    signature = ws.bch_video.provider_signature("t2v", snapshot, "chosen-video")
    body = ws.VideoGenBody(prompt="翻书", out=str(tmp_path / "out.mp4"), client_request_id="snapshot-video",
                           provider_signature=signature, endpoint_snapshot=snapshot)
    reply = ws.video_gen(body)
    job = manager.jobs[reply["job_id"]]
    _wait(job)
    assert job.status == "done", job.error
    assert len(calls) == 1 and calls[0]["endpoint_snapshot"] == snapshot
    assert job.submission["provider_signature"] == signature
    assert "private-video" not in json.dumps(job.to_record())
    assert "private-video" not in Path(jobs_path).read_text(encoding="utf-8")
    changed = body.model_copy(update={"endpoint_snapshot": {**snapshot, "key": "rotated-video"}})
    assert ws.video_gen(changed) == {"job_id": job.id, "duplicate": True}
    with pytest.raises(ws.HTTPException) as conflict:
        ws.video_gen(changed.model_copy(update={"provider_signature": "changed-signature"}))
    assert conflict.value.status_code == 409 and len(calls) == 1


def test_image_facade_recovery_and_blob_use_bearer_and_engine_credentials(image_engine, monkeypatch):
    from jiuri.api import create_app
    from jiuri.server import JiuriService

    ws, manager, _jobs_path, _current, tmp_path = image_engine
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "facade"))
    monkeypatch.setattr(ws.bch_image, "gen_image", lambda _prompt, dst, **_kwargs: _write_image(dst))
    body = _body(image_engine)
    job_id = ws.image_job(body)["job_id"]
    _wait(manager.jobs[job_id])
    engine_calls = []
    with TestClient(ws.app) as engine_client:
        class Engine(BaseHTTPRequestHandler):
            def do_GET(self):
                engine_calls.append((self.command, self.path, self.headers.get("X-BCH-Token")))
                result = engine_client.get(self.path)
                self.send_response(result.status_code)
                self.send_header("Content-Type", result.headers["content-type"])
                self.end_headers()
                self.wfile.write(result.content)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        service = JiuriService(data_dir=str(tmp_path / "facade"), start_worker=False)
        service.ctx.legacy = SimpleNamespace(token="internal-engine-token", info=lambda: {
            "ready": True, "baseUrl": f"http://127.0.0.1:{server.server_port}"})
        try:
            with TestClient(create_app(service.ctx)) as client:
                routes = [f"/api/v1/image/jobs/{job_id}",
                          f"/api/v1/image/requests/{body.client_request_id}",
                          f"/api/v1/image/jobs/{job_id}/media/0"]
                for route in routes:
                    assert client.get(route).status_code == 401
                    assert client.get(route, headers={"Authorization": "Bearer wrong"}).status_code == 401
                assert not engine_calls
                client.headers["Authorization"] = "Bearer " + service.token
                job = client.get(routes[0]).json()
                lookup = client.get(routes[1]).json()
                assert job["job_id"] == lookup["job_id"] == job_id
                assert lookup["state"] == "known" and lookup["job"]["media_urls"] == [routes[2]]
                image = client.get(job["media_urls"][0])
                assert image.status_code == 200 and image.headers["content-type"] == "image/png"
                assert image.headers["cache-control"] == "no-store"
                assert image.headers["x-content-type-options"] == "nosniff"
                assert image.content == Path(manager.jobs[job_id].outputs[0]).read_bytes()
                assert client.get("/api/v1/image/requests/unseen").json()["state"] == "unknown"
                assert client.get(f"/api/v1/image/jobs/{job_id}/media/8").status_code == 404
                assert len(manager.jobs) == 1 and manager.image_requests.names() == [body.client_request_id]
                assert all(call[0] == "GET" and call[2] == "internal-engine-token" for call in engine_calls)
        finally:
            service.stop()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
