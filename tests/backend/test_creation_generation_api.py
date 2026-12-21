"""Authenticated creation admission over the real legacy app and loopback image provider."""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import importlib
import io
import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from jiuri import creation_generation_api as creation
from jiuri.server import JiuriService


ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/v1/creation/generation"


@pytest.fixture
def generation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "legacy" / "app" / "src"))
    monkeypatch.setenv("BCH_STORE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "v2"))
    import bch_license
    import bch_portable

    monkeypatch.setattr(bch_license, "startup_renew", lambda: None)
    monkeypatch.setattr(bch_license, "block_new_tasks", lambda: (False, ""))
    monkeypatch.setattr(bch_portable, "material_root", lambda: str(tmp_path / "materials"))
    monkeypatch.setattr(bch_portable, "output_root", lambda: str(tmp_path / "outputs"))
    ws = importlib.import_module("web_server")
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(exist_ok=True)
    manager = ws.JobManager(persist_path=str(engine_dir / "任务历史.json"))
    monkeypatch.setattr(ws, "JM", manager)
    monkeypatch.setattr(ws, "_ACCESS_TOKEN", SimpleNamespace(verify=lambda token: token == "engine-private-token"))
    monkeypatch.setattr(ws._bch_access, "enabled", lambda: True)
    monkeypatch.setattr(ws.bch_ai, "load_params", lambda: {})
    image_stream = io.BytesIO()
    Image.effect_noise((64, 64), 100).convert("RGB").save(image_stream, format="PNG")
    image_bytes = image_stream.getvalue()
    state = {"calls": [], "images": [], "videos": [], "chat": [], "fail_lookup": False,
             "lookup_route": True, "fail_submit": False, "bad_capability": False,
             "fail_capability": False, "bad_job_response": False, "lookup_override": None,
             "job_override": None, "fail_chat": False}
    real_open = urllib.request.urlopen

    def local_only(request, *args, **kwargs):
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        assert urlsplit(url).hostname == "127.0.0.1", "Paid provider traffic is forbidden"
        return real_open(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", local_only)

    def video_worker(kind, prompt, dst, **kwargs):
        state["videos"].append({"kind": kind, "prompt": prompt, "dst": dst, **copy.deepcopy(kwargs)})
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        Path(dst).write_bytes(b"fixture-video")
        return dst, {"model": kwargs["model"], "width": 640, "height": 360}

    monkeypatch.setattr(ws.bch_video, "gen_video", video_worker)

    def chat_worker(cfg, prompt, *args, **kwargs):
        state["chat"].append({"cfg": copy.deepcopy(cfg), "prompt": prompt, **kwargs})
        return {"reply": "绘本场景说明", "endpoint_snapshot": cfg}

    monkeypatch.setattr(ws.bch_ai, "chat", chat_worker)
    with TestClient(ws.app) as engine_client:
        class Engine(BaseHTTPRequestHandler):
            def dispatch(self):
                body = None
                if self.command == "POST":
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v1/images/generations":
                    state["images"].append({"body": body, "authorization": self.headers.get("Authorization")})
                    self.answer(200, {"data": [{"b64_json": base64.b64encode(image_bytes).decode()}]})
                    return
                state["calls"].append({"method": self.command, "path": self.path, "body": copy.deepcopy(body),
                                       "token": self.headers.get("X-BCH-Token")})
                if "/requests/" in self.path and state["fail_lookup"]:
                    self.answer(503, {"detail": "private-image-key"})
                    return
                if "/requests/" in self.path and state["lookup_override"] is not None:
                    self.answer(200, state["lookup_override"])
                    return
                if self.path.startswith("/api/jobs/") and state["job_override"] is not None:
                    self.answer(200, state["job_override"])
                    return
                if self.path == "/api/ai/chat" and state["fail_chat"]:
                    self.answer(504, {"detail": "private-image-key"})
                    return
                if self.path.startswith("/api/video/requests/") and state["lookup_route"]:
                    request_id = self.path.rsplit("/", 1)[1]
                    saved = manager.video_requests.get(request_id)
                    job = manager.jobs.get(saved["job_id"]) if saved else None
                    self.answer(200, {"client_request_id": request_id,
                        "state": "known" if job else "missing" if saved else "unknown",
                        **({"job_id": saved["job_id"]} if saved else {}),
                        **({"job": ws.job_detail(saved["job_id"])} if job else {})})
                    return
                if self.path.endswith("/capability"):
                    if state["fail_capability"]:
                        self.answer(400, {"detail": "private-image-key"})
                        return
                    if state["bad_capability"]:
                        self.answer(200, {"ready": False, "reason": "private-image-key"})
                        return
                if self.path in ("/api/image/jobs", "/api/video/gen"):
                    if state["fail_submit"]:
                        self.answer(409, {"detail": "private-image-key"})
                        return
                    if state["bad_job_response"]:
                        self.answer(200, {"planned": True, "endpoint_snapshot": body.get("endpoint_snapshot")})
                        return
                response = engine_client.request(self.command, self.path, json=body,
                    headers={"X-BCH-Token": self.headers.get("X-BCH-Token") or ""})
                self.send_response(response.status_code)
                self.send_header("Content-Type", response.headers["content-type"])
                self.end_headers()
                self.wfile.write(response.content)

            def answer(self, status, value):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def log_message(self, *_args):
                pass

            do_GET = dispatch
            do_POST = dispatch

        server = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        service = JiuriService(data_dir=str(tmp_path / "v2"), token="facade-session-token", start_worker=False)
        base = f"http://127.0.0.1:{server.server_port}"
        service.ctx.legacy = SimpleNamespace(data_dir=engine_dir, token="engine-private-token",
            info=lambda: {"ready": True, "baseUrl": base})
        hub = {"providers": [
            {"id": "images", "name": "图片", "base_url": base + "/v1", "protocol": "openai",
             "api_key": "private-image-key", "models": [
                 {"id": "image-one", "kinds": ["image"], "protocol": "openai"},
                 {"id": "image-two", "kinds": ["image"], "protocol": "openai"},
                 {"id": "chat-one", "kinds": ["chat"], "protocol": "openai"}]},
            {"id": "videos", "name": "视频", "base_url": base, "protocol": "crun",
             "api_key": "private-video-key", "models": [
                 {"id": "fixture/video", "kinds": ["video_t2v", "video_i2v", "video_r2v"], "protocol": "crun"}]}
            ], "assignments": {"chat": {"provider": "images", "model": "chat-one"},
                                  "image": {"provider": "images", "model": "image-two"}}}
        service.settings.update({"model_hub": hub, "output_dir": str(tmp_path / "outputs")})
        with TestClient(service.app) as client:
            client.headers["Authorization"] = "Bearer " + service.token
            try:
                yield SimpleNamespace(client=client, service=service, state=state, ws=ws, manager=manager,
                                      tmp=tmp_path, hub=hub, base=base, engine_dir=engine_dir)
            finally:
                manager.pool.shutdown(wait=True)
                service.stop()
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


def _selection(use="image", **changes):
    return {"use": use, "provider_id": "videos" if use.startswith("video_") else "images",
            "model_id": "fixture/video" if use.startswith("video_") else "chat-one" if use == "chat" else "image-one",
            **changes}


def _capability(generation, use="image", **changes):
    response = generation.client.post(PREFIX + "/capability", json=_selection(use, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def _submit_body(generation, capability, **changes):
    use = capability["use"]
    return {**{key: capability[key] for key in ("use", "provider_id", "model_id", "provider_signature", "capability_token")},
            "confirmed": True, "prompt": "绘本场景", "client_request_id": "creation-001",
            "output": str(generation.tmp / "outputs" / ("scene.png" if use == "image" else "scene.mp4")),
            **changes}


def _wait(generation, job_id):
    job = generation.manager.jobs[job_id]
    job.future.result(timeout=10)
    assert job.status == "done", job.error
    return job


@pytest.mark.parametrize("route,payload", [("capability", _selection()), ("submit", {}), ("chat", {})])
def test_generation_routes_require_bearer_before_engine_traffic(generation, route, payload):
    generation.client.headers.pop("Authorization")
    assert generation.client.post(PREFIX + "/" + route, json=payload).status_code == 401
    assert generation.client.post(PREFIX + "/" + route, json=payload,
                                  headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert not generation.state["calls"]


def test_image_capability_and_count_use_selected_model_and_keep_assignments(generation):
    config_before = generation.service.settings.path.read_bytes()
    cap = _capability(generation)
    assert cap["ready"] is True and cap["model_id"] == "image-one"
    assert cap["count_min"] == 1 and cap["count_max"] == 8 and cap["count_mode"] == "sequential"
    assert cap["sizes"] == ["1024x1536", "1536x1024", "1024x1024"]
    payload = _submit_body(generation, cap, count=8, size="1024x1024")
    response = generation.client.post(PREFIX + "/submit", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["duplicate"] is False
    job = _wait(generation, response.json()["job_id"])
    assert len(job.outputs) == len(generation.state["images"]) == 8
    assert all(call["body"] == {"model": "image-one", "prompt": "绘本场景", "n": 1, "size": "1024x1024"}
               and call["authorization"] == "Bearer private-image-key" for call in generation.state["images"])
    assert generation.service.settings.path.read_bytes() == config_before
    assert generation.service.settings.get("model_hub") == generation.hub
    assert generation.manager.image_requests.names() == ["creation-001"]
    claims = json.loads(base64.urlsafe_b64decode(cap["capability_token"].split(".")[0] + "==="))
    public = json.dumps({"cap": cap, "claims": claims, "response": response.json(), "job": job.to_record()})
    for secret in ("private-image-key", "private-video-key", "endpoint_snapshot", "ai_key", "api_key"):
        assert secret not in public
    submits = [call for call in generation.state["calls"] if call["path"] == "/api/image/jobs"]
    assert submits[0]["body"]["endpoint_snapshot"]["ai_key"] == "private-image-key"
    digest_payload = {key: value for key, value in submits[0]["body"].items()
                      if key not in ("endpoint_snapshot", "client_request_id")}
    digest = hashlib.sha256(json.dumps(digest_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert job.submission["digest"] == digest
    assert all(call["token"] == "engine-private-token" for call in generation.state["calls"])
    assert not list((generation.tmp / "v2").glob("*requests*"))


@pytest.mark.parametrize("change,status,code", [
    ({"model_hub": None}, 409, "MODEL_NOT_CONFIGURED"),
    ({"provider_id": "absent"}, 409, "PROVIDER"),
    ({"model_id": "unsaved"}, 422, "MODEL_USE"),
    ({"model_id": "chat-one"}, 422, "MODEL_USE"),
    ({"api_key": ""}, 409, "CREDENTIALS"),
    ({"protocol": "crun"}, 422, "MODEL_USE"),
    ({"base_url": "https://user:private-image-key@invalid.example/v1"}, 422, "ENDPOINT"),
])
def test_missing_incompatible_and_invalid_saved_models_fail_before_engine(generation, change, status, code):
    hub = copy.deepcopy(generation.hub)
    selection = _selection()
    if "model_hub" in change:
        generation.service.settings.update(change)
    elif "model_id" in change or "provider_id" in change:
        selection.update(change)
    else:
        hub["providers"][0].update(change)
        if "protocol" in change:
            hub["providers"][0]["models"][0]["protocol"] = change["protocol"]
        generation.service.settings.update({"model_hub": hub})
    response = generation.client.post(PREFIX + "/capability", json=selection)
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == "E_CREATION_" + code
    assert "private-image-key" not in response.text and not generation.state["calls"]


@pytest.mark.parametrize("field,value", [("endpoint_snapshot", {"ai_key": "client-key"}),
    ("api_key", "client-key"), ("base_url", "https://untrusted.example"), ("extra", True)])
def test_client_override_fields_are_rejected(generation, field, value):
    response = generation.client.post(PREFIX + "/capability", json={**_selection(), field: value})
    assert response.status_code == 422 and not generation.state["calls"]
    assert response.json()["detail"]["code"] == "E_CREATION_VALIDATION"
    assert "client-key" not in response.text
    cap = _capability(generation)
    before = len(generation.state["calls"])
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, **{field: value}))
    assert response.status_code == 422 and len(generation.state["calls"]) == before


@pytest.mark.parametrize("changes", [
    {"confirmed": False}, {"confirmed": "true"}, {"count": True}, {"count": 0}, {"count": 9},
    {"count": "2"}, {"count": 2.0}, {"size": "invalid"}, {"duration": 6},
    {"reference": "C:/frame.png"}, {"resolution": "720P"}, {"prompt": "  "},
    {"output": "relative.png"}, {"output": "D:/output.mp4"},
    {"client_request_id": "bad id"}, {"client_request_id": "request\n"},
])
def test_image_submit_strict_whitelist_rejects_invalid_generation(generation, changes):
    cap = _capability(generation)
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, **changes))
    assert response.status_code == 422, response.text
    assert not generation.manager.jobs and not generation.state["images"]


@pytest.mark.parametrize("change", ["provider", "model", "signature", "token", "expired"])
def test_confirmation_is_bound_to_identity_signature_and_expiration(generation, change):
    cap = _capability(generation)
    payload = _submit_body(generation, cap)
    if change == "provider":
        payload["provider_id"] = "videos"
    elif change == "model":
        payload["model_id"] = "image-two"
    elif change == "signature":
        payload["provider_signature"] = "f" * 64
    elif change == "token":
        payload["capability_token"] += "x"
    else:
        claims = creation._claims(generation.service.ctx, creation.SubmitBody(**payload))
        claims["expires_at"] = 1
        payload["capability_token"] = creation._token(generation.service.ctx, claims)
    response = generation.client.post(PREFIX + "/submit", json=payload)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] in ("E_CREATION_SIGNATURE", "E_CREATION_EXPIRED")
    assert not generation.state["images"] and not generation.manager.jobs


@pytest.mark.parametrize("field,value", [("api_key", "rotated-image-key"), ("base_url", "https://changed.example/v1")])
def test_saved_endpoint_and_credential_changes_expire_fresh_submission(generation, field, value):
    cap = _capability(generation)
    hub = copy.deepcopy(generation.hub)
    hub["providers"][0][field] = value
    generation.service.settings.update({"model_hub": hub})
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "E_CREATION_MODEL_CHANGED"
    assert not generation.manager.jobs and not generation.state["images"]


def test_image_replay_queries_original_job_before_changed_credentials_and_expiry(generation):
    cap = _capability(generation)
    payload = _submit_body(generation, cap, count=2)
    first = generation.client.post(PREFIX + "/submit", json=payload)
    job_id = first.json()["job_id"]
    job = _wait(generation, job_id)
    generation.service.settings.update({"model_hub": {"providers": [], "assignments": {}}})
    claims = creation._claims(generation.service.ctx, creation.SubmitBody(**payload))
    claims["expires_at"] = 1
    payload["capability_token"] = creation._token(generation.service.ctx, claims)
    generation.state["calls"].clear()
    replay = generation.client.post(PREFIX + "/submit", json=payload)
    assert replay.status_code == 200 and replay.json() == {"job_id": job_id, "duplicate": True}
    assert [item["path"] for item in generation.state["calls"]] == [
        "/api/image/requests/creation-001", "/api/image/jobs"]
    assert "endpoint_snapshot" not in generation.state["calls"][-1]["body"]
    assert len(generation.state["images"]) == 2
    conflict = generation.client.post(PREFIX + "/submit", json={**payload, "prompt": "changed"})
    assert conflict.status_code == 409 and len(generation.state["images"]) == 2
    del generation.manager.jobs[job_id]
    generation.manager._unpersist(job_id)
    missing = generation.client.post(PREFIX + "/submit", json=payload)
    assert missing.status_code == 410 and len(generation.state["images"]) == 2
    assert job.submission["client_request_id"] == "creation-001"


def test_concurrent_same_request_uses_one_original_job_and_one_provider_post(generation):
    cap = _capability(generation)
    payload = _submit_body(generation, cap)
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(lambda _index: generation.client.post(PREFIX + "/submit", json=payload), range(6)))
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    replies = [response.json() for response in responses]
    assert sum(not reply["duplicate"] for reply in replies) == 1
    assert len({reply["job_id"] for reply in replies}) == 1
    _wait(generation, replies[0]["job_id"])
    assert len(generation.state["images"]) == 1 and len(generation.manager.jobs) == 1


@pytest.mark.parametrize("use", ["video_t2v", "video_i2v", "video_r2v"])
def test_video_snapshot_and_reference_map_to_selected_saved_model(generation, use):
    cap = _capability(generation, use)
    config_before = generation.service.settings.path.read_bytes()
    reference = generation.tmp / "reference.png"
    Image.new("RGB", (64, 64), "navy").save(reference)
    fields = {"count": 1, "duration": 6, "resolution": "720P", "aspect": "16:9"}
    if use != "video_t2v":
        fields["reference"] = str(reference)
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, **fields))
    assert response.status_code == 200, response.text
    _wait(generation, response.json()["job_id"])
    assert generation.service.settings.path.read_bytes() == config_before
    assert len(generation.state["videos"]) == 1
    called = generation.state["videos"][0]
    assert called["model"] == "fixture/video" and called["kind"] == use.removeprefix("video_")
    assert called["endpoint_snapshot"]["key"] == "private-video-key"
    assert called["endpoint_snapshot"]["proto"] == "crun" and called["endpoint_snapshot"]["base"] == generation.base
    assert called["image"] == (str(reference) if use == "video_i2v" else None)
    assert called["ref_image"] == (str(reference) if use == "video_r2v" else None)
    assert "private-video-key" not in json.dumps(response.json())
    posted = next(item["body"] for item in generation.state["calls"] if item["path"] == "/api/video/gen")
    digest_payload = {key: value for key, value in posted.items() if key not in ("endpoint_snapshot", "client_request_id")}
    digest = hashlib.sha256(json.dumps(digest_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert generation.manager.jobs[response.json()["job_id"]].submission["digest"] == digest


@pytest.mark.parametrize("changes", [{"count": 2}, {"duration": True}, {"duration": 31},
    {"size": "1024x1024"}, {"aspect": "weird"}, {"reference": "https://example.com/frame.png"}])
def test_video_generation_rejects_invalid_or_image_parameters(generation, changes):
    cap = _capability(generation, "video_t2v")
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, **changes))
    assert response.status_code == 422, response.text
    assert not generation.manager.jobs and not generation.state["videos"]


@pytest.mark.parametrize("lookup_route", [True, False])
def test_video_recovery_uses_original_jm_before_deleted_model_settings(generation, lookup_route):
    generation.state["lookup_route"] = lookup_route
    cap = _capability(generation, "video_t2v")
    payload = _submit_body(generation, cap)
    first = generation.client.post(PREFIX + "/submit", json=payload)
    assert first.status_code == 200, first.text
    job_id = first.json()["job_id"]
    _wait(generation, job_id)
    generation.service.settings.update({"model_hub": {"providers": [], "assignments": {}}})
    generation.state["calls"].clear()
    replay = generation.client.post(PREFIX + "/submit", json=payload)
    assert replay.status_code == 200 and replay.json() == {"job_id": job_id, "duplicate": True}
    assert generation.state["calls"][0]["method"] == "GET"
    assert "endpoint_snapshot" not in generation.state["calls"][-1]["body"]
    assert len(generation.state["videos"]) == 1
    assert generation.manager.video_requests.names() == ["creation-001"]
    del generation.manager.jobs[job_id]
    generation.manager._unpersist(job_id)
    missing = generation.client.post(PREFIX + "/submit", json=payload)
    assert missing.status_code == 410 and len(generation.state["videos"]) == 1


def test_chat_uses_selected_model_and_preserves_assignments_and_credentials(generation):
    cap = _capability(generation, "chat")
    before = generation.service.settings.path.read_bytes()
    body = {**{key: cap[key] for key in ("use", "provider_id", "model_id", "provider_signature", "capability_token")},
            "confirmed": True, "prompt": "写绘本场景", "system": "中文", "max_tokens": 1024}
    response = generation.client.post(PREFIX + "/chat", json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "reply": "绘本场景说明", "provider_id": "images", "model_id": "chat-one"}
    assert generation.service.settings.path.read_bytes() == before
    assert len(generation.state["chat"]) == 1
    assert generation.state["chat"][0]["cfg"]["ai_model"] == "chat-one"
    assert generation.state["chat"][0]["cfg"]["ai_key"] == "private-image-key"
    assert not generation.manager.jobs


@pytest.mark.parametrize("flag,status", [("fail_lookup", 503), ("fail_capability", 400),
    ("bad_capability", 409), ("fail_submit", 409), ("bad_job_response", 502)])
def test_engine_errors_are_deterministic_and_credentials_stay_internal(generation, flag, status):
    cap = _capability(generation)
    generation.state[flag] = True
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"].startswith("E_CREATION_")
    assert "private-image-key" not in response.text and "endpoint_snapshot" not in response.text
    assert not generation.state["images"]


def test_engine_only_credential_resolution_reads_matching_profile_and_preserves_store(generation):
    hub = copy.deepcopy(generation.hub)
    hub["providers"][0].update(api_key="", key_in_engine=True, key_source_profile="saved-image")
    generation.service.settings.update({"model_hub": hub})
    params_path = generation.engine_dir / "语音参数.json"
    params = {"ai_profiles": {"saved-image": {"base_url": generation.base + "/v1", "provider": "custom",
               "image_model": "image-one", "model": "chat-one", "key": "engine-only-image-key"}}}
    params_path.write_text(json.dumps(params), encoding="utf-8")
    before = params_path.read_bytes()
    cap = _capability(generation)
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 200, response.text
    _wait(generation, response.json()["job_id"])
    assert generation.state["images"][0]["authorization"] == "Bearer engine-only-image-key"
    assert params_path.read_bytes() == before
    assert "engine-only-image-key" not in json.dumps(cap)
    alternate = _capability(generation, model_id="image-two")
    assert alternate["model_id"] == "image-two"


def test_engine_only_credentials_cannot_cross_saved_endpoint_binding(generation):
    hub = copy.deepcopy(generation.hub)
    hub["providers"][0].update(api_key="", key_in_engine=True, key_source_profile="wrong")
    generation.service.settings.update({"model_hub": hub})
    (generation.engine_dir / "语音参数.json").write_text(json.dumps({"ai_profiles": {"wrong": {
        "base_url": "https://other.example/v1", "image_model": "image-one", "key": "other-site-key"}}}), encoding="utf-8")
    response = generation.client.post(PREFIX + "/capability", json=_selection())
    assert response.status_code == 409 and not generation.state["calls"]


def test_official_video_limits_are_returned_and_checked_before_submit(generation):
    hub = copy.deepcopy(generation.hub)
    provider = hub["providers"][1]
    provider.update(protocol="minimax_v2", base_url="https://api.minimax.cn", models=[
        {"id": "MiniMax-H3", "protocol": "minimax_v2", "kinds": ["video_t2v", "video_i2v", "video_r2v"]}])
    generation.service.settings.update({"model_hub": hub})
    cap = _capability(generation, "video_t2v", model_id="MiniMax-H3", resolution="720P")
    assert cap["protocol"] == "minimax_v2" and cap["duration_min"] == 4 and cap["duration_max"] == 15
    assert cap["resolution_values"] and cap["count_max"] == 1
    assert cap["default_resolution"] == "768P"
    for fields in ({"duration": 3, "resolution": "720P"}, {"duration": 16, "resolution": "720P"},
                   {"duration": 6, "resolution": "invalid"}):
        response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, **fields))
        assert response.status_code == 422, response.text
    assert not generation.state["videos"] and not generation.manager.jobs
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, duration=6,
                                                                             resolution=cap["default_resolution"].lower()))
    assert response.status_code == 200, response.text
    _wait(generation, response.json()["job_id"])
    assert generation.state["videos"][0]["endpoint_snapshot"]["official"] is True


def test_video_credential_rotation_invalidates_fresh_signed_admission(generation):
    cap = _capability(generation, "video_t2v")
    hub = copy.deepcopy(generation.hub)
    hub["providers"][1]["api_key"] = "rotated-video-key"
    generation.service.settings.update({"model_hub": hub})
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "E_CREATION_MODEL_CHANGED"
    assert not generation.state["videos"]


def test_selected_models_use_their_own_protocol_over_provider_default(generation):
    hub = copy.deepcopy(generation.hub)
    hub["providers"][0]["protocol"] = "crun"
    generation.service.settings.update({"model_hub": hub})
    cap = _capability(generation)
    assert cap["protocol"] == "openai"
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 200, response.text
    _wait(generation, response.json()["job_id"])
    assert generation.state["images"][0]["body"]["model"] == "image-one"


def test_corrupt_engine_recovery_store_prevents_new_video_submission(generation):
    generation.state["lookup_route"] = False
    cap = _capability(generation, "video_t2v")
    store = generation.engine_dir / "任务历史.json.video-requests.json"
    store.write_text("{corrupt", encoding="utf-8")
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 503 and not generation.state["videos"]
    assert response.json()["detail"]["code"] == "E_CREATION_ENGINE_STORE"


def test_image_reference_contents_are_checked_before_video_job_creation(generation):
    cap = _capability(generation, "video_i2v")
    reference = generation.tmp / "planned.png"
    reference.write_bytes(b"planned-image")
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap, reference=str(reference)))
    assert response.status_code == 422 and not generation.state["videos"] and not generation.manager.jobs


def test_expired_confirmation_can_recover_original_job_after_engine_restart(generation, monkeypatch):
    cap = _capability(generation)
    payload = _submit_body(generation, cap)
    first = generation.client.post(PREFIX + "/submit", json=payload)
    job_id = first.json()["job_id"]
    _wait(generation, job_id)
    generation.manager.pool.shutdown(wait=True)
    recovered = generation.ws.JobManager(persist_path=str(generation.engine_dir / "任务历史.json"))
    monkeypatch.setattr(generation.ws, "JM", recovered)
    generation.manager = recovered
    generation.service.settings.update({"model_hub": None})
    claims = creation._claims(generation.service.ctx, creation.SubmitBody(**payload))
    claims["expires_at"] = 1
    payload["capability_token"] = creation._token(generation.service.ctx, claims)
    replay = generation.client.post(PREFIX + "/submit", json=payload)
    assert replay.status_code == 200 and replay.json() == {"job_id": job_id, "duplicate": True}
    assert len(generation.state["images"]) == 1 and recovered.image_requests.names() == ["creation-001"]
    recovered.pool.shutdown(wait=True)


def test_bearer_holder_cannot_forge_capability_token(generation):
    cap = _capability(generation)
    payload = _submit_body(generation, cap)
    encoded = cap["capability_token"].split(".")[0]
    forged = hmac.new(generation.service.token.encode(), b"creation-capability:" + encoded.encode(),
                      hashlib.sha256).hexdigest()
    payload["capability_token"] = encoded + "." + forged
    response = generation.client.post(PREFIX + "/submit", json=payload)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "E_CREATION_SIGNATURE"
    assert not generation.manager.jobs and not generation.state["images"]


def test_known_request_rejects_changed_generation_fields_and_fresh_model_choice(generation):
    cap = _capability(generation)
    body = _submit_body(generation, cap)
    first = generation.client.post(PREFIX + "/submit", json=body)
    _wait(generation, first.json()["job_id"])
    alternate = _capability(generation, model_id="image-two")
    variants = [{**body, **change} for change in ({"count": 2}, {"size": "1024x1024"},
        {"prompt": "changed scene"}, {"output": str(generation.tmp / "outputs" / "other.png")})]
    variants.append(_submit_body(generation, alternate))
    for payload in variants:
        response = generation.client.post(PREFIX + "/submit", json=payload)
        assert response.status_code == 409, response.text
    assert len(generation.state["images"]) == 1 and len(generation.manager.jobs) == 1


@pytest.mark.parametrize("use", ["image", "video_t2v", "video_i2v", "video_r2v", "chat"])
def test_readonly_unknown_request_uses_get_and_preserves_jm(generation, use):
    before = sorted(path.name for path in generation.engine_dir.iterdir())
    for _index in range(2):
        response = generation.client.get(PREFIX + "/requests/unseen", params={"use": use})
        assert response.status_code == 200, response.text
        assert response.json() == {"client_request_id": "unseen", "state": "unknown"}
    assert not generation.manager.jobs
    assert sorted(path.name for path in generation.engine_dir.iterdir()) == before
    assert all(call["method"] == "GET" for call in generation.state["calls"])
    assert not generation.state["images"] and not generation.state["videos"] and not generation.state["chat"]


def test_readonly_request_requires_auth_and_valid_id_and_use(generation):
    route = PREFIX + "/requests/unseen"
    generation.client.headers.pop("Authorization")
    assert generation.client.get(route, params={"use": "image"}).status_code == 401
    generation.client.headers["Authorization"] = "Bearer " + generation.service.token
    for params in ({}, {"use": "invalid"}):
        assert generation.client.get(route, params=params).status_code == 422
    assert generation.client.get(PREFIX + "/requests/bad%20request", params={"use": "image"}).status_code == 422
    assert not generation.state["calls"]


@pytest.mark.parametrize("use,lookup_route", [("image", True), ("video_t2v", True), ("video_t2v", False)])
def test_readonly_known_and_missing_request_return_public_normalized_job(generation, use, lookup_route):
    generation.state["lookup_route"] = lookup_route
    cap = _capability(generation, use)
    response = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    job = _wait(generation, job_id)
    original_stores = {path.name: path.read_bytes() for path in generation.engine_dir.glob("*.json")}
    generation.service.settings.update({"model_hub": None})
    generation.state["calls"].clear()
    calls_before = len(generation.state["images"]), len(generation.state["videos"])
    route = PREFIX + "/requests/creation-001"
    for _index in range(2):
        known = generation.client.get(route, params={"use": use})
        assert known.status_code == 200, known.text
        value = known.json()
        assert value["state"] == "known" and value["job_id"] == job_id
        assert value["client_request_id"] == value["job"]["client_request_id"] == "creation-001"
        assert value["job"]["id"] == value["job"]["job_id"] == job_id
        assert value["job"]["status"] == value["job"]["state"] == "done"
        assert value["job"]["outputs"] == job.outputs
        assert value["job"]["module_id"] == ("image_gen" if use == "image" else "video_gen")
        if use == "image":
            assert value["job"]["media_urls"] == [f"/api/v1/image/jobs/{job_id}/media/0"]
    assert {path.name: path.read_bytes() for path in generation.engine_dir.glob("*.json")} == original_stores
    del generation.manager.jobs[job_id]
    generation.manager._unpersist(job_id)
    missing = generation.client.get(route, params={"use": use})
    assert missing.status_code == 200 and missing.json() == {
        "client_request_id": "creation-001", "state": "missing", "job_id": job_id}
    assert all(call["method"] == "GET" for call in generation.state["calls"])
    assert calls_before == (len(generation.state["images"]), len(generation.state["videos"]))


def test_readonly_job_filters_private_nested_results_and_logs(generation):
    cap = _capability(generation)
    reply = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    job_id = reply.json()["job_id"]
    job = _wait(generation, job_id)
    raw = generation.ws.image_job_detail(job_id)
    secret = "private-image-key"
    raw.update(endpoint_snapshot={"ai_key": secret}, submission={"key": secret},
               result={"endpoint_snapshot": {"key": secret}}, error=secret, log_tail=[secret],
               media_urls=["https://untrusted.example/" + secret])
    generation.state["lookup_override"] = {"client_request_id": "creation-001", "state": "known",
                                            "job_id": job_id, "job": raw, "api_key": secret}
    response = generation.client.get(PREFIX + "/requests/creation-001", params={"use": "image"})
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"client_request_id", "state", "job_id", "job"}
    assert response.json()["job"]["outputs"] == job.outputs
    assert response.json()["job"]["result"] is None and response.json()["job"]["log_tail"] == []
    assert secret not in response.text and "endpoint_snapshot" not in response.text


@pytest.mark.parametrize("field,value", [("id", "other-job"), ("job_id", "other-job"),
    ("client_request_id", "another-request"), ("module", "video_gen"), ("status", "planned")])
def test_readonly_lookup_rejects_wrong_job_identity(generation, field, value):
    cap = _capability(generation)
    reply = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    job_id = reply.json()["job_id"]
    _wait(generation, job_id)
    raw = generation.ws.image_job_detail(job_id)
    raw[field] = value
    generation.state["lookup_override"] = {"client_request_id": "creation-001", "state": "known",
                                            "job_id": job_id, "job": raw}
    generation.state["calls"].clear()
    response = generation.client.get(PREFIX + "/requests/creation-001", params={"use": "image"})
    assert response.status_code == 503 and response.json()["detail"]["code"] == "E_CREATION_RECOVERY"
    assert all(call["method"] == "GET" for call in generation.state["calls"])
    assert len(generation.state["images"]) == 1


def test_video_file_fallback_rejects_cross_request_history_binding(generation):
    generation.state["lookup_route"] = False
    cap = _capability(generation, "video_t2v")
    reply = generation.client.post(PREFIX + "/submit", json=_submit_body(generation, cap))
    job_id = reply.json()["job_id"]
    job = _wait(generation, job_id)
    job.submission["client_request_id"] = "another-request"
    generation.manager._persist(job)
    generation.state["calls"].clear()
    response = generation.client.get(PREFIX + "/requests/creation-001", params={"use": "video_t2v"})
    assert response.status_code == 503
    assert all(call["method"] == "GET" for call in generation.state["calls"])
    assert len(generation.state["videos"]) == 1


@pytest.mark.parametrize("use", ["image", "chat", "video_t2v"])
def test_saved_assignment_accepts_manual_model_absent_from_catalog(generation, use):
    hub = copy.deepcopy(generation.hub)
    selection = _selection(use, model_id="saved-manual-model")
    hub["assignments"][use] = {"provider": selection["provider_id"], "model": selection["model_id"]}
    generation.service.settings.update({"model_hub": hub})
    before = generation.service.settings.path.read_bytes()
    cap = _capability(generation, **selection)
    assert cap["model_id"] == "saved-manual-model"
    payload = _submit_body(generation, cap)
    if use == "chat":
        payload.pop("output")
        payload.pop("client_request_id")
        response = generation.client.post(PREFIX + "/chat", json=payload)
        assert response.status_code == 200, response.text
        assert generation.state["chat"][0]["cfg"]["ai_model"] == "saved-manual-model"
    else:
        response = generation.client.post(PREFIX + "/submit", json=payload)
        assert response.status_code == 200, response.text
        _wait(generation, response.json()["job_id"])
        if use == "image":
            assert generation.state["images"][0]["body"]["model"] == "saved-manual-model"
        else:
            assert generation.state["videos"][0]["model"] == "saved-manual-model"
    assert generation.service.settings.path.read_bytes() == before


@pytest.mark.parametrize("assignment", [
    {"image": {"provider": "videos", "model": "manual"}},
    {"chat": {"provider": "images", "model": "manual"}},
    {"image": {"provider": "images", "model": "another-model"}},
])
def test_manual_model_must_match_current_use_provider_and_saved_assignment(generation, assignment):
    hub = copy.deepcopy(generation.hub)
    hub["assignments"] = assignment
    generation.service.settings.update({"model_hub": hub})
    response = generation.client.post(PREFIX + "/capability", json=_selection(model_id="manual"))
    assert response.status_code == 422 and not generation.state["calls"]


def test_manual_assignment_still_requires_compatible_protocol(generation):
    hub = copy.deepcopy(generation.hub)
    hub["assignments"]["image"] = {"provider": "videos", "model": "manual"}
    generation.service.settings.update({"model_hub": hub})
    response = generation.client.post(PREFIX + "/capability", json=_selection(provider_id="videos", model_id="manual"))
    assert response.status_code == 422 and not generation.state["calls"]


def test_chat_failure_reports_unknown_and_readback_does_not_resend(generation):
    cap = _capability(generation, "chat")
    payload = {**{key: cap[key] for key in ("use", "provider_id", "model_id", "provider_signature", "capability_token")},
               "confirmed": True, "prompt": "写绘本场景", "client_request_id": "chat-request"}
    generation.state["fail_chat"] = True
    response = generation.client.post(PREFIX + "/chat", json=payload)
    assert response.status_code == 504 and response.json()["detail"]["state"] == "unknown"
    assert "private-image-key" not in response.text
    for _index in range(3):
        readback = generation.client.get(PREFIX + "/requests/chat-request", params={"use": "chat"})
        assert readback.json() == {"client_request_id": "chat-request", "state": "unknown"}
    calls = [call for call in generation.state["calls"] if call["path"] == "/api/ai/chat"]
    assert len(calls) == 1 and not generation.manager.jobs
    assert calls[0]["body"]["logical_request_id"] == "chat-request"


@pytest.mark.parametrize("request_id", ["chat-001_ABC", "", "a" * 100])
def test_chat_request_id_is_forwarded_to_original_logical_request(generation, request_id):
    cap = _capability(generation, "chat")
    body = {**{key: cap[key] for key in ("use", "provider_id", "model_id", "provider_signature", "capability_token")},
            "confirmed": True, "prompt": "绘本场景", "client_request_id": request_id}
    response = generation.client.post(PREFIX + "/chat", json=body)
    assert response.status_code == 200, response.text
    calls = [call for call in generation.state["calls"] if call["path"] == "/api/ai/chat"]
    assert len(calls) == 1 and calls[0]["body"]["logical_request_id"] == request_id
    if request_id:
        assert generation.state["chat"][0]["cfg"]["logical_request_id"] == request_id
    assert not generation.manager.jobs


@pytest.mark.parametrize("request_id", [None, 123, True, "bad request", "bad/id", "request\n", "a" * 101])
def test_chat_request_id_rejects_invalid_types_and_format(generation, request_id):
    cap = _capability(generation, "chat")
    body = {**{key: cap[key] for key in ("use", "provider_id", "model_id", "provider_signature", "capability_token")},
            "confirmed": True, "prompt": "绘本场景", "client_request_id": request_id}
    response = generation.client.post(PREFIX + "/chat", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "E_CREATION_VALIDATION"
    assert not generation.state["chat"]
    assert not any(call["path"] == "/api/ai/chat" for call in generation.state["calls"])


def test_generation_router_inserts_before_fallback_and_preserves_original_order(tmp_path, monkeypatch):
    from jiuri import server as server_module

    monkeypatch.setenv("JIURI_DATA_DIR", str(tmp_path / "route-order"))
    original_create = server_module.create_app
    baseline = []

    def capture_routes(ctx):
        app = original_create(ctx)
        baseline.extend(app.router.routes)
        return app

    monkeypatch.setattr(server_module, "create_app", capture_routes)
    service = server_module.JiuriService(data_dir=str(tmp_path / "route-order"), start_worker=False)
    try:
        original_fallback = next(route for route in baseline if getattr(route, "path", None) == "/{path:path}")
        mounted = service.app.router.routes
        added = [route for route in mounted if all(route is not original for original in baseline)]
        assert added
        original_routes = [route for route in mounted if any(route is original for original in baseline)]
        assert len(original_routes) == len(baseline)
        assert all(actual is original for actual, original in zip(original_routes, baseline))
        fallback_index = mounted.index(original_fallback)
        assert mounted[fallback_index - len(added):fallback_index] == added
        with TestClient(service.app) as client:
            response = client.get(PREFIX + "/requests/unseen", params={"use": "chat"},
                                   headers={"Authorization": "Bearer " + service.token})
            assert response.status_code == 200 and response.json()["state"] == "unknown"
    finally:
        service.stop()
