"""TTS capability, frozen admission and local OpenAI-compatible audio fixture."""
from __future__ import annotations

import copy
import importlib
import io
import json
import struct
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def tts_engine(tmp_path, monkeypatch, request):
    monkeypatch.syspath_prepend(str(ROOT / "legacy" / "app" / "src"))
    monkeypatch.setenv("BCH_STORE_DIR", str(tmp_path / "store"))
    import bch_portable
    import bch_license

    monkeypatch.setattr(bch_portable, "material_root", lambda: str(tmp_path / "materials"))
    monkeypatch.setattr(bch_portable, "output_root", lambda: str(tmp_path / "out"))
    monkeypatch.setattr(bch_license, "startup_renew", lambda: None)
    monkeypatch.setattr(bch_license, "block_new_tasks", lambda: (False, ""))
    ws = importlib.import_module("web_server")
    request.node.real_tts_resolve = ws.bch_profiles.resolve
    manager = ws.JobManager(persist_path=str(tmp_path / "jobs.json"), keep=10)
    monkeypatch.setattr(ws, "JM", manager)
    cfg = {"domain": "tts", "provider": "openai", "provider_name": "fixture-openai", "protocol": "openai",
           "base_url": "", "profile": "fixture-tts", "model": "tts-1", "voice": "alloy",
           "key": "fixture-key", "key2": ""}
    monkeypatch.setattr(ws.bch_profiles, "resolve", lambda *_args, **_kwargs: copy.deepcopy(cfg))
    yield ws, manager, cfg, tmp_path
    manager.pool.shutdown(wait=True)


@pytest.fixture
def audio_provider():
    calls = []
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(struct.pack("<h", 1000) * 4800)
    content = buffer.getvalue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode())
            calls.append({"path": self.path, "body": body,
                          "authorization": self.headers.get("Authorization")})
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", calls, content
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_local_openai_tts_protocol_runs_and_uses_stem_filename(tts_engine, monkeypatch):
    ws, _manager, cfg, tmp_path = tts_engine
    calls = []
    audio = b"ID3" + b"fixture-mp3" * 80

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode())
            calls.append((self.path, body, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(audio)))
            self.end_headers()
            self.wfile.write(audio)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg["base_url"] = f"http://127.0.0.1:{server.server_port}/v1"
        monkeypatch.setattr(ws.bch_profiles, "protocol_of", lambda _cfg: "openai")
        import bch_cloud
        text_path = tmp_path / "texts"
        out_path = tmp_path / "audio"
        text_path.mkdir()
        (text_path / "scene-01.txt").write_text("给孩子读一本书", encoding="utf-8")
        result = bch_cloud.run_tts_batch("fixture-tts", [("scene-01", "给孩子读一本书")], str(out_path),
                                        endpoint_snapshot=cfg)
        assert [Path(item).name for item in result] == ["scene-01.mp3"]
        assert Path(result[0]).read_bytes() == audio
        assert calls[0][0] == "/v1/audio/speech"
        assert calls[0][1] == {"model": "tts-1", "input": "给孩子读一本书", "voice": "alloy", "response_format": "mp3"}
        assert calls[0][2] == "Bearer fixture-key"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_tts_job_replay_checks_persisted_digest_before_current_config(tts_engine, monkeypatch):
    ws, manager, cfg, tmp_path = tts_engine
    text_dir = tmp_path / "texts"
    text_dir.mkdir()
    (text_dir / "line.txt").write_text("第一版", encoding="utf-8")
    signature = ws._tts_signature(cfg)
    body = ws.TtsJobBody(text_dir=str(text_dir), out_dir=str(tmp_path / "out"),
                         client_request_id="tts_request_1", provider_signature=signature)
    calls = []

    def fake_batch(*_args, **kwargs):
        calls.append(copy.deepcopy(kwargs.get("endpoint_snapshot")))
        return [str(tmp_path / "out" / "line.mp3")]

    import bch_cloud
    monkeypatch.setattr(bch_cloud, "run_tts_batch", fake_batch)
    first = ws.tts_job(body)
    manager.jobs[first["job_id"]].future.result(timeout=10)
    cfg.update(base_url="https://changed.example/v1", model="changed-tts", key="changed-key")
    assert ws.tts_job(body) == {"job_id": first["job_id"], "duplicate": True}
    assert len(calls) == 1
    assert calls[0]["model"] == "tts-1"
    with pytest.raises(ws.HTTPException) as changed:
        ws.tts_job(body.model_copy(update={"out_dir": str(tmp_path / "other")}))
    assert changed.value.status_code == 409


def test_tts_frozen_worker_replay_restart_and_410_use_real_transport(tts_engine, audio_provider):
    ws, manager, cfg, tmp_path = tts_engine
    base, calls, audio = audio_provider
    cfg["base_url"] = base
    text_dir = tmp_path / "texts"
    text_dir.mkdir()
    text = "书" * 700
    (text_dir / "0001_bfirst.txt").write_text(text, encoding="utf-8-sig")
    body = ws.TtsJobBody(text_dir=str(text_dir), out_dir=str(tmp_path / "out"),
                         client_request_id="tts_real_transport", provider_signature=ws.tts_capability()["provider_signature"])
    release = threading.Event()
    entered = threading.Event()

    def block_worker():
        entered.set()
        assert release.wait(10)

    manager.pool.submit(block_worker)
    assert entered.wait(3)
    try:
        with ThreadPoolExecutor(max_workers=4) as callers:
            replies = list(callers.map(lambda _index: ws.tts_job(body), range(4)))
        job_id = replies[0]["job_id"]
        assert len({reply["job_id"] for reply in replies}) == 1
        assert sum(not reply["duplicate"] for reply in replies) == 1
        cfg.update(base_url="http://127.0.0.1:9/v1", model="changed-tts", key="changed-key", voice="other")
        assert ws.tts_job(body) == {"job_id": job_id, "duplicate": True}
        (text_dir / "0001_bfirst.txt").write_text("changed after admission", encoding="utf-8")
    finally:
        release.set()
    manager.jobs[job_id].future.result(timeout=10)
    detail = ws.job_detail(job_id)
    assert detail["status"] == "done", detail["error"]
    assert detail["client_request_id"] == body.client_request_id
    assert detail["provider_signature"] == body.provider_signature
    assert len(calls) == 1
    assert calls[0]["path"] == "/v1/audio/speech"
    assert calls[0]["body"]["input"] == text
    assert calls[0]["body"]["model"] == "tts-1"
    assert calls[0]["body"]["voice"] == "alloy"
    assert calls[0]["authorization"] == "Bearer fixture-key"
    output = Path(detail["outputs"][0])
    assert output.name == "0001_bfirst.mp3"
    assert output.read_bytes() == audio
    with wave.open(str(output)) as decoded:
        assert decoded.getnframes() == 4800
    assert "fixture-key" not in json.dumps(manager.jobs[job_id].to_record())
    with pytest.raises(ws.HTTPException) as changed:
        ws.tts_job(body)
    assert changed.value.status_code == 409
    (text_dir / "0001_bfirst.txt").write_text(text, encoding="utf-8")
    manager.pool.shutdown(wait=True)
    recovered = ws.JobManager(persist_path=str(tmp_path / "jobs.json"))
    ws.JM = recovered
    try:
        assert ws.tts_job(body) == {"job_id": job_id, "duplicate": True}
        del recovered.jobs[job_id]
        recovered._unpersist(job_id)
        with pytest.raises(ws.HTTPException) as expired:
            ws.tts_job(body)
        assert expired.value.status_code == 410
        assert len(calls) == 1
    finally:
        recovered.pool.shutdown(wait=True)


@pytest.mark.parametrize("key", ["key", "key2"])
def test_tts_credential_change_invalidates_new_admission(tts_engine, key):
    ws, manager, cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    (directory / "line.txt").write_text("book", encoding="utf-8")
    signature = ws.tts_capability()["provider_signature"]
    cfg[key] = "changed-credential"
    body = ws.TtsJobBody(text_dir=str(directory), out_dir=str(tmp_path / "out"),
                         client_request_id="signature_test", provider_signature=signature)
    with pytest.raises(ws.HTTPException) as stale:
        ws.tts_job(body)
    assert stale.value.status_code == 409
    assert not manager.jobs


@pytest.mark.parametrize("content", [b"invalid\xff", ("书" * 4001).encode("utf-8"), b"", b"x" * 16004],
                         ids=["invalid-utf8", "over-character-limit", "empty", "over-byte-limit"])
def test_tts_text_input_is_rejected_without_submission(tts_engine, content):
    ws, manager, cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    (directory / "line.txt").write_bytes(content)
    body = ws.TtsJobBody(text_dir=str(directory), out_dir=str(tmp_path / "out"),
                         client_request_id="invalid_text", provider_signature=ws.tts_capability()["provider_signature"])
    with pytest.raises(ws.HTTPException) as invalid:
        ws.tts_job(body)
    assert invalid.value.status_code == 422
    assert not manager.jobs


def test_tts_capability_accepts_sapi_and_body_rejects_overrides(tts_engine):
    ws, _manager, cfg, tmp_path = tts_engine
    cfg.update(provider="sapi", protocol="", key="", model="", voice="")
    capability = ws.tts_capability()
    assert capability["ready"] is True
    assert capability["protocol"] == "sapi"
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ws.TtsJobBody(text_dir=str(tmp_path), out_dir=str(tmp_path / "out"),
                       client_request_id="override", provider_signature="signature", voice="other")


@pytest.mark.parametrize("provider", ["openai", "sapi"])
@pytest.mark.parametrize("protocol", [None, ""], ids=["missing-protocol", "empty-protocol"])
def test_tts_capability_signature_matches_job_for_legacy_profiles(
        tts_engine, audio_provider, monkeypatch, request, provider, protocol):
    ws, manager, _cfg, tmp_path = tts_engine
    base, calls, audio = audio_provider
    profile = {"provider": provider, "base_url": base if provider == "openai" else "",
               "key": "fixture-key" if provider == "openai" else "", "key2": "",
               "model": "tts-1" if provider == "openai" else "",
               "voice": "alloy" if provider == "openai" else "fixture-sapi"}
    if protocol is not None:
        profile["protocol"] = protocol
    monkeypatch.setattr(ws.bch_profiles, "list_profiles", lambda domain:
                        ({"legacy-tts": dict(profile)}, {"default": "legacy-tts"}))
    monkeypatch.setattr(ws.bch_profiles, "resolve", request.node.real_tts_resolve)
    if provider == "sapi":
        monkeypatch.setattr(ws.bch_cloud, "sapi_tts", lambda text, out_path, **kwargs:
                            Path(out_path).write_bytes(audio) or out_path)
    resolved = ws.bch_profiles.resolve("tts")
    assert resolved["protocol"] == ""
    capability = ws.tts_capability()
    assert capability["ready"] is True
    assert capability["protocol"] == provider
    assert capability["provider_signature"] == ws._tts_signature(resolved)
    directory = tmp_path / "legacy-texts"
    directory.mkdir()
    (directory / "line.txt").write_text("legacy profile", encoding="utf-8")
    body = ws.TtsJobBody(text_dir=str(directory), out_dir=str(tmp_path / "legacy-audio"),
                         client_request_id="legacy_protocol", provider_signature=capability["provider_signature"])
    result = ws.tts_job(body)
    job = manager.jobs[result["job_id"]]
    job.future.result(timeout=10)
    assert job.status == "done", job.error
    assert Path(job.outputs[0]).read_bytes() == audio
    assert len(calls) == (1 if provider == "openai" else 0)
    assert ws.tts_job(body) == {"job_id": job.id, "duplicate": True}


def test_tts_text_count_is_bounded_before_queue(tts_engine):
    ws, manager, _cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    for index in range(241):
        (directory / f"{index:04d}.txt").write_text("book", encoding="utf-8")
    body = ws.TtsJobBody(text_dir=str(directory), out_dir=str(tmp_path / "out"),
                         client_request_id="too_many", provider_signature=ws.tts_capability()["provider_signature"])
    with pytest.raises(ws.HTTPException) as invalid:
        ws.tts_job(body)
    assert invalid.value.status_code == 422
    assert not manager.jobs


@pytest.mark.parametrize("target", ["relative-text-dir", "relative-out-dir", "output-is-file"])
def test_tts_paths_reject_relative_or_nondirectory_output(tts_engine, target):
    ws, manager, _cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    (directory / "line.txt").write_text("book", encoding="utf-8")
    text_dir = str(directory)
    out_dir = str(tmp_path / "out")
    if target == "relative-text-dir":
        text_dir = "relative-texts"
    elif target == "relative-out-dir":
        out_dir = "relative-output"
    else:
        output = tmp_path / "existing.mp3"
        output.write_bytes(b"existing")
        out_dir = str(output)
    body = ws.TtsJobBody(text_dir=text_dir, out_dir=out_dir, client_request_id="bad_path",
                         provider_signature=ws.tts_capability()["provider_signature"])
    with pytest.raises(ws.HTTPException) as invalid:
        ws.tts_job(body)
    assert invalid.value.status_code == 422
    assert not manager.jobs


def test_tts_queued_history_recovers_as_interrupted_without_resubmission(tts_engine):
    ws, manager, _cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    (directory / "line.txt").write_text("book", encoding="utf-8")
    body = ws.TtsJobBody(text_dir=str(directory), out_dir=str(tmp_path / "out"),
                         client_request_id="restart_queued", provider_signature=ws.tts_capability()["provider_signature"])
    entered = threading.Event()
    release = threading.Event()

    def block_worker():
        entered.set()
        assert release.wait(10)

    manager.pool.submit(block_worker)
    assert entered.wait(3)
    recovered = None
    try:
        submitted = ws.tts_job(body)
        original = manager.jobs[submitted["job_id"]]
        assert original.status == "queued"
        assert original.future.cancel()
        manager.tts_requests.delete(body.client_request_id)
        recovered = ws.JobManager(persist_path=str(tmp_path / "jobs.json"))
        ws.JM = recovered
        restored = recovered.jobs[submitted["job_id"]]
        assert restored.status == "interrupted"
        assert restored.future is None
        assert recovered.tts_requests.get(body.client_request_id)["job_id"] == restored.id
        assert ws.tts_job(body) == {"job_id": restored.id, "duplicate": True}
    finally:
        release.set()
        if recovered is not None:
            recovered.pool.shutdown(wait=True)


def test_legacy_ai_tts_keeps_original_request_and_module_contract(tts_engine, monkeypatch):
    ws, manager, _cfg, tmp_path = tts_engine
    directory = tmp_path / "texts"
    directory.mkdir()
    calls = []
    monkeypatch.setattr(ws.WM, "run_tts_batch_web", lambda r, log, text_dir, out_dir, provider:
                        calls.append((text_dir, out_dir, provider)) or [])
    request = ws.TtsBody(text_dir=str(directory), out_dir=str(tmp_path / "out"), provider="旧配音档案")
    response = ws.ai_tts(request)
    assert set(response) == {"job_id"}
    job = manager.jobs[response["job_id"]]
    job.future.result(timeout=10)
    assert job.status == "done"
    assert job.submission is None
    assert calls == [(request.text_dir, request.out_dir, request.provider)]
