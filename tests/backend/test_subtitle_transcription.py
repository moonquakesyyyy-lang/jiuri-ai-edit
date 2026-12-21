# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.db import Database
from jiuri.subtitle_transcription import SubtitleTranscriptionService


def make_wav(path: Path, seconds: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(b"\x00\x00" * int(16_000 * seconds))
    return path


class WhisperHttp:
    def __init__(self, srt_text: str):
        self.srt_text = srt_text
        self.job_id = "j20261111_01"
        self.module = "whisper"
        self.status = "done"
        self.progress = 100
        self.error = ""
        self.outputs = []
        self.result = {}
        self.submit_bodies = []
        self.submit_count = 0
        self.get_count = 0
        self.malformed_submit = False
        self.reject_status = 0

    def brief(self):
        return {
            "id": self.job_id,
            "module": self.module,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "outputs": list(self.outputs),
            "result": dict(self.result),
        }


def handler_factory(state: WhisperHttp):
    class Handler(BaseHTTPRequestHandler):
        def _json(self, body, status=200):
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if self.path != "/api/whisper/transcribe":
                self._json({"detail": "not found"}, 404)
                return
            state.submit_count += 1
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            state.submit_bodies.append(body)
            if state.reject_status:
                self._json(
                    {"detail": {"code": "E_WHISPER_REQUEST", "message": "模型尚未缓存"}},
                    state.reject_status,
                )
                return
            if state.malformed_submit:
                self._json({"ok": True})
                return
            output = Path(body["file_path"]).with_suffix(".srt")
            output.write_text(state.srt_text, encoding="utf-8-sig")
            state.outputs = [str(output)]
            state.result = {"segments": 2, "srt": str(output)}
            self._json({"job_id": state.job_id})

        def do_GET(self):
            state.get_count += 1
            if self.path != "/api/jobs/" + state.job_id:
                self._json({"detail": "job not found"}, 404)
                return
            self._json(state.brief())

        def log_message(self, *_args):
            pass

    return Handler


def insert_asset(db: Database, asset_id: str, path: Path, *, has_audio: bool = True) -> dict:
    stats = path.stat()
    db.execute(
        "INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,"
        "video_codec,size_bytes,mtime,thumb,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id,
            str(path),
            path.name,
            1.0,
            0,
            0,
            0,
            1 if has_audio else 0,
            "",
            stats.st_size,
            stats.st_mtime,
            "",
            "2026-11-11T00:00:00+08:00",
        ),
    )
    return {
        "asset_id": asset_id,
        "path": str(path),
        "name": path.name,
        "duration": 1.0,
        "width": 0,
        "height": 0,
        "fps": 0,
        "has_audio": has_audio,
    }


@pytest.fixture()
def env(tmp_path):
    state = WhisperHttp(
        "1\n00:00:00,500 --> 00:00:01,500\n第一句\n\n"
        "2\n00:00:02,000 --> 00:00:03,000\n第二句\n"
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    db = Database(tmp_path / "subtitle.db")
    columns = [
        row["name"] for row in db.query(
            "PRAGMA table_info(agent_session_subtitle_jobs)"
        )
    ]
    assert columns == ["session_id", "job_id", "asset_id", "input_path", "created_at"]
    assets = AssetStore(db, SimpleNamespace())
    legacy = SimpleNamespace(
        token="local-test-token",
        info=lambda: {
            "ready": True,
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "sourceVersion": "test",
        },
    )
    ctx = SimpleNamespace(db=db, settings={}, assets=assets, legacy=legacy)
    sessions = AgentSessionService(ctx)
    session_id = sessions.create_session("agent")["session"]["session_id"]
    source = make_wav(tmp_path / "media" / "speech.wav")
    manifest_asset = insert_asset(db, "asset_speech", source)
    db.execute(
        "UPDATE agent_sessions SET asset_manifest = ?, asset_manifest_revision = 1"
        " WHERE session_id = ?",
        (json.dumps({"revision": 1, "assets": [manifest_asset], "errors": []}), session_id),
    )
    service = SubtitleTranscriptionService(sessions)
    try:
        yield SimpleNamespace(
            tmp=tmp_path,
            db=db,
            sessions=sessions,
            service=service,
            state=state,
            server=server,
            session_id=session_id,
            source=source,
        )
    finally:
        server.shutdown()
        server.server_close()
        db.close()


def confirmed_submit(env, asset_id: str, **kwargs):
    return env.service.submit(
        env.session_id,
        asset_id,
        allow_model_download=True,
        **kwargs,
    )


def test_submit_requires_explicit_model_download_confirmation(env):
    with pytest.raises(SessionError) as denied:
        env.service.submit(
            env.session_id,
            "asset_speech",
            client_request_id="download-not-confirmed",
        )

    assert denied.value.code == "E_SUBTITLE_MODEL_DOWNLOAD_CONFIRMATION"
    assert denied.value.status == 409
    assert env.state.submit_count == 0
    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_idempotency"
        " WHERE session_id = ? AND key = ?",
        (env.session_id, "subtitle:download-not-confirmed"),
    ) is None


def test_existing_same_name_srt_is_not_overwritten(env):
    existing = env.source.with_suffix(".srt")
    existing.write_text("用户原有字幕\n", encoding="utf-8")

    with pytest.raises(SessionError) as blocked:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="existing-srt",
        )

    assert blocked.value.code == "E_SUBTITLE_EXISTING_SRT"
    assert "同名字幕已存在" in blocked.value.message
    assert env.state.submit_count == 0
    assert existing.read_text(encoding="utf-8") == "用户原有字幕\n"
    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_idempotency"
        " WHERE session_id = ? AND key = ?",
        (env.session_id, "subtitle:existing-srt"),
    ) is None


def test_latest_returns_mapping_pointer_without_network(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="latest-request",
    )
    before = env.state.get_count

    latest = env.service.latest(env.session_id)

    assert latest == {
        "job_id": submitted["job_id"],
        "asset_id": "asset_speech",
        "state": "unknown",
        "source_name": "speech.wav",
        "created_at": submitted["created_at"],
    }
    assert env.state.get_count == before
    assert str(env.tmp) not in json.dumps(latest, ensure_ascii=False)


def test_definitive_submit_rejection_releases_idempotency(env):
    env.state.reject_status = 400
    with pytest.raises(SessionError) as rejected:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="rejected-request",
        )

    assert rejected.value.code == "E_SUBTITLE_SUBMIT_REJECTED"
    assert rejected.value.status == 400
    assert "模型尚未缓存" in rejected.value.message
    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_idempotency"
        " WHERE session_id = ? AND key = ?",
        (env.session_id, "subtitle:rejected-request"),
    ) is None

    env.state.reject_status = 0
    retried = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="rejected-request",
    )
    assert retried["job_id"] == env.state.job_id
    assert env.state.submit_count == 2


def test_http_422_rejection_is_not_recorded_as_unknown(env):
    env.state.reject_status = 422
    with pytest.raises(SessionError) as rejected:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="unprocessable-request",
        )

    assert rejected.value.code == "E_SUBTITLE_SUBMIT_REJECTED"
    assert rejected.value.status == 422
    assert "模型尚未缓存" in rejected.value.message
    assert env.db.query_one(
        "SELECT 1 AS found FROM agent_session_idempotency"
        " WHERE session_id = ? AND key = ?",
        (env.session_id, "subtitle:unprocessable-request"),
    ) is None


def test_submit_uses_real_asset_path_and_is_idempotent(env):
    first = confirmed_submit(
        env,
        "asset_speech",
        lang="auto",
        model_size="base",
        client_request_id="subtitle-request-1",
    )
    second = confirmed_submit(
        env,
        "asset_speech",
        lang="auto",
        model_size="base",
        client_request_id="subtitle-request-1",
    )

    assert first["job_id"] == env.state.job_id
    assert first["state"] == "queued"
    assert second["duplicate"] is True
    assert env.state.submit_count == 1
    assert env.state.submit_bodies == [{
        "file_path": str(env.source.resolve()),
        "lang": "",
        "model_size": "base",
    }]
    mapping = env.db.query_one(
        "SELECT session_id, job_id, asset_id, input_path"
        " FROM agent_session_subtitle_jobs WHERE session_id = ? AND job_id = ?",
        (env.session_id, env.state.job_id),
    )
    assert tuple(mapping) == (
        env.session_id,
        env.state.job_id,
        "asset_speech",
        str(env.source.resolve()),
    )

    with pytest.raises(SessionError) as conflict:
        confirmed_submit(
            env,
            "asset_speech",
            lang="zh",
            model_size="base",
            client_request_id="subtitle-request-1",
        )
    assert conflict.value.code == "E_SUBTITLE_IDEMPOTENCY"
    assert env.state.submit_count == 1


def test_observe_normalizes_state_without_exposing_paths(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="observe-request",
    )
    observed = env.service.observe(env.session_id, submitted["job_id"])

    assert observed["state"] == "succeeded"
    assert observed["srt_available"] is True
    assert observed["outputs_count"] == 1
    assert "outputs" not in observed
    assert "input_path" not in observed
    assert str(env.tmp) not in json.dumps(observed, ensure_ascii=False)

    env.state.status = "error"
    env.state.error = "fixture failure"
    failed = env.service.observe(env.session_id, submitted["job_id"])
    assert failed["state"] == "failed"
    assert failed["error"] == "fixture failure"


def test_read_srt_uses_registered_output_and_strips_bom(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="read-request",
    )
    result = env.service.read_srt(env.session_id, submitted["job_id"])

    assert result["job_id"] == env.state.job_id
    assert result["asset_id"] == "asset_speech"
    assert result["source_name"] == "speech.wav"
    assert result["text"].splitlines()[0] == "1"
    assert "第一句" in result["text"]
    assert "\ufeff" not in result["text"]
    assert env.source.read_bytes()  # source remains present
    assert result['source_binding']['kind'] == 'transcription'
    assert result['source_binding']['media']['sha256'] == hashlib.sha256(env.source.read_bytes()).hexdigest()

    with pytest.raises(SessionError) as invalid_index:
        env.service.read_srt(env.session_id, submitted["job_id"], index=1)
    assert invalid_index.value.code == "E_SUBTITLE_INDEX"
    with pytest.raises(SessionError) as bool_index:
        env.service.read_srt(env.session_id, submitted["job_id"], index=True)
    assert bool_index.value.code == "E_SUBTITLE_INDEX"


def test_read_srt_rejects_same_path_changed_media_even_with_restored_mtime(env):
    import os
    submitted = confirmed_submit(env, 'asset_speech', client_request_id='changed-media')
    before = env.source.stat()
    env.source.write_bytes(b'X' * before.st_size)
    os.utime(env.source, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(SessionError) as failure:
        env.service.read_srt(env.session_id, submitted['job_id'])
    assert failure.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert env.state.submit_count == 1


def test_old_transcription_without_source_evidence_cannot_bind_current_media(env):
    submitted = confirmed_submit(env, 'asset_speech', client_request_id='old-source')
    env.db.execute('DELETE FROM agent_session_idempotency WHERE session_id=? AND key=?',
        (env.session_id, 'subtitle-source:' + submitted['job_id']))
    with pytest.raises(SessionError) as failure:
        env.service.read_srt(env.session_id, submitted['job_id'])
    assert failure.value.code == 'E_SUBTITLE_SOURCE_UNVERIFIED'


def test_source_proof_persists_across_service_restart(env):
    submitted = confirmed_submit(env, 'asset_speech', client_request_id='source-restart')
    first = env.service.read_srt(env.session_id, submitted['job_id'])
    service = SubtitleTranscriptionService(env.sessions)
    second = service.read_srt(env.session_id, submitted['job_id'])
    assert second['source_binding'] == first['source_binding']
    assert confirmed_submit(env, 'asset_speech', client_request_id='source-restart')['duplicate']
    assert env.state.submit_count == 1


def test_cross_session_non_whisper_and_unknown_job_are_rejected(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="scope-request",
    )
    other_id = env.sessions.create_session("agent")["session"]["session_id"]
    with pytest.raises(SessionError) as cross_session:
        env.service.observe(other_id, submitted["job_id"])
    assert cross_session.value.code == "E_SUBTITLE_JOB_NOT_FOUND"

    env.state.module = "video_gen"
    with pytest.raises(SessionError) as wrong_module:
        env.service.observe(env.session_id, submitted["job_id"])
    assert wrong_module.value.code == "E_SUBTITLE_JOB_SCOPE"

    with pytest.raises(SessionError) as invalid_id:
        env.service.observe(env.session_id, "../other")
    assert invalid_id.value.code == "E_SUBTITLE_JOB_ID"


def test_read_srt_rejects_success_output_outside_expected_path(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="outside-request",
    )
    outside = env.source.parent / "other.srt"
    outside.write_text("outside\n", encoding="utf-8")
    env.state.outputs = [str(outside)]

    with pytest.raises(SessionError) as rejected:
        env.service.read_srt(env.session_id, submitted["job_id"])
    assert rejected.value.code == "E_SUBTITLE_OUTPUT_SCOPE"


def test_read_srt_enforces_two_megabyte_limit(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="large-srt-request",
    )
    env.source.with_suffix(".srt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))

    with pytest.raises(SessionError) as too_large:
        env.service.read_srt(env.session_id, submitted["job_id"])
    assert too_large.value.code == "E_SUBTITLE_TOO_LARGE"


def test_read_srt_rejects_asset_path_change(env):
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="path-change-request",
    )
    moved = make_wav(env.tmp / "elsewhere" / "speech.wav")
    with env.db.transaction() as tx:
        tx.execute("UPDATE assets SET path = ? WHERE asset_id = ?", (str(moved), "asset_speech"))
        row = tx.query_one(
            "SELECT asset_manifest FROM agent_sessions WHERE session_id = ?",
            (env.session_id,),
        )
        manifest = json.loads(row["asset_manifest"])
        manifest["assets"][0]["path"] = str(moved)
        tx.execute(
            "UPDATE agent_sessions SET asset_manifest = ? WHERE session_id = ?",
            (json.dumps(manifest), env.session_id),
        )

    with pytest.raises(SessionError) as changed:
        env.service.read_srt(env.session_id, submitted["job_id"])
    assert changed.value.code == "E_SUBTITLE_PATH_CHANGED"


def test_malformed_submit_is_unknown_and_never_retried(env):
    env.state.malformed_submit = True
    with pytest.raises(SessionError) as first:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="unknown-request",
        )
    assert first.value.code == "E_SUBTITLE_SUBMIT_UNKNOWN"
    assert env.state.submit_count == 1
    before_get = env.state.get_count
    pending = env.service.pending(env.session_id)
    assert pending == {
        "state": "unknown",
        "client_request_id": "unknown-request",
        "asset_id": "asset_speech",
        "message": "Whisper 提交响应是合法数据但缺少 job_id，结果未知",
    }
    assert env.state.get_count == before_get

    with pytest.raises(SessionError) as different_id:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="different-request",
        )
    assert different_id.value.code == "E_SUBTITLE_SUBMIT_UNKNOWN"
    assert env.state.submit_count == 1

    with pytest.raises(SessionError) as second:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="unknown-request",
        )
    assert second.value.code == "E_SUBTITLE_SUBMIT_UNKNOWN"
    assert env.state.submit_count == 1
    row = env.db.query_one(
        "SELECT result FROM agent_session_idempotency"
        " WHERE session_id = ? AND key = ?",
        (env.session_id, "subtitle:unknown-request"),
    )
    assert json.loads(row["result"])["state"] == "unknown"


def test_pending_is_scoped_to_session_and_blocks_only_that_session(env):
    other_id = env.sessions.create_session("agent")["session"]["session_id"]
    env.db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)"
        " VALUES(?,?,?,?,?)",
        (
            other_id,
            "subtitle:other-unknown",
            "digest",
            json.dumps({
                "state": "unknown",
                "client_request_id": "other-unknown",
                "asset_id": "asset-other",
            }),
            "2026-11-11T00:00:00+08:00",
        ),
    )

    assert env.service.pending(env.session_id) is None
    submitted = confirmed_submit(
        env,
        "asset_speech",
        client_request_id="isolated-session-request",
    )
    assert submitted["job_id"] == env.state.job_id
    assert env.state.submit_count == 1
    assert env.service.pending(other_id)["state"] == "unknown"


def test_pending_ignores_terminal_and_newer_success_states(env):
    env.db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)"
        " VALUES(?,?,?,?,?)",
        (
            env.session_id,
            "subtitle:old-failed",
            "digest-failed",
            json.dumps({"state": "failed", "asset_id": "asset_speech"}),
            "2026-11-11T00:00:00+08:00",
        ),
    )
    assert env.service.pending(env.session_id) is None
    confirmed_submit(
        env,
        "asset_speech",
        client_request_id="after-failed",
    )
    assert env.service.pending(env.session_id) is None


def test_older_unknown_is_found_even_when_newer_success_row_exists(env):
    job_id = "j20261111_old"
    env.db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)"
        " VALUES(?,?,?,?,?)",
        (
            env.session_id,
            "subtitle:older-unknown",
            "older-digest",
            json.dumps({
                "state": "unknown",
                "client_request_id": "older-unknown",
                "asset_id": "asset_speech",
            }),
            "2026-11-11T00:00:00+08:00",
        ),
    )
    env.db.execute(
        "INSERT INTO agent_session_subtitle_jobs("
        "session_id,job_id,asset_id,input_path,created_at) VALUES(?,?,?,?,?)",
        (
            env.session_id,
            job_id,
            "asset_speech",
            str(env.source.resolve()),
            "2026-11-11T00:00:01+08:00",
        ),
    )
    env.db.execute(
        "INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at)"
        " VALUES(?,?,?,?,?)",
        (
            env.session_id,
            "subtitle:newer-success",
            "newer-digest",
            json.dumps({
                "job_id": job_id,
                "state": "queued",
                "client_request_id": "newer-success",
                "asset_id": "asset_speech",
            }),
            "2026-11-11T00:00:02+08:00",
        ),
    )

    pending = env.service.pending(env.session_id)
    assert pending == {
        "state": "unknown",
        "client_request_id": "older-unknown",
        "asset_id": "asset_speech",
    }
    with pytest.raises(SessionError) as blocked:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="after-success",
        )
    assert blocked.value.code == "E_SUBTITLE_SUBMIT_UNKNOWN"
    assert env.state.submit_count == 0


def test_pending_submitting_includes_asset_scope(env):
    class BlockingGateway:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()

        def request(self, path, method="GET", body=None, **_kwargs):
            if method == "POST" and path == "/api/whisper/transcribe":
                self.started.set()
                assert self.release.wait(5)
                return {"job_id": "j20261111_inflight"}
            raise AssertionError("unexpected gateway request")

    gateway = BlockingGateway()
    service = SubtitleTranscriptionService(env.sessions, gateway=gateway)
    result = {}

    def submit_inflight():
        try:
            result["value"] = service.submit(
                env.session_id,
                "asset_speech",
                client_request_id="inflight-request",
                allow_model_download=True,
            )
        except BaseException as error:
            result["error"] = error

    thread = threading.Thread(target=submit_inflight)
    thread.start()
    assert gateway.started.wait(5)
    pending = service.pending(env.session_id)
    assert pending == {
        "state": "submitting",
        "client_request_id": "inflight-request",
        "asset_id": "asset_speech",
    }
    gateway.release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert "error" not in result
    assert result["value"]["job_id"] == "j20261111_inflight"


def test_asset_scope_language_model_and_audio_are_validated(env):
    with pytest.raises(SessionError) as foreign_asset:
        confirmed_submit(env, "asset_foreign", client_request_id="foreign")
    assert foreign_asset.value.code == "E_SUBTITLE_ASSET_SCOPE"

    with pytest.raises(SessionError) as bad_lang:
        confirmed_submit(
            env,
            "asset_speech",
            lang="arbitrary",
            client_request_id="bad-lang",
        )
    assert bad_lang.value.code == "E_SUBTITLE_LANG"

    with pytest.raises(SessionError) as bad_size:
        confirmed_submit(
            env,
            "asset_speech",
            model_size="large",
            client_request_id="bad-size",
        )
    assert bad_size.value.code == "E_SUBTITLE_MODEL_SIZE"

    env.db.execute("UPDATE assets SET has_audio = 0 WHERE asset_id = ?", ("asset_speech",))
    with pytest.raises(SessionError) as no_audio:
        confirmed_submit(
            env,
            "asset_speech",
            client_request_id="no-audio",
        )
    assert no_audio.value.code == "E_SUBTITLE_NO_AUDIO"
    assert env.state.submit_count == 0
