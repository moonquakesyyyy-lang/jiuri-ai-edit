"""Real SQLite revisions and local HTTP semantic analysis acceptance."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Event, Thread
import time
import urllib.error
import urllib.request

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.legacy_api import LegacyAPIError
from jiuri.precut_document import PrecutDocumentError
from jiuri.precut_mapping import build_precut_mapping, PrecutMappingError
from jiuri.precut_plan import prepare_precut_plan, preview_precut_mapping
from jiuri.precut_semantic import PrecutSemanticService, validate_suggestions
from jiuri import semantic_model_gateway
from tests.backend.test_precut_plan import env, plan_media


def cues():
    return [{"cue_id": "filler", "start": .2, "end": .5, "text": "嗯"},
            {"cue_id": "repeat", "start": .6, "end": 1.2, "text": "一起读书"},
            {"cue_id": "keep", "start": 3.1, "end": 3.4, "text": "一起读书"},
            {"cue_id": "false", "start": 3.5, "end": 3.8, "text": "读五分钟"},
            {"cue_id": "correct", "start": 4.7, "end": 5.5, "text": "不，读十分钟"}]


def suggestions():
    return {"candidates": [
        {"cue_ids": ["filler"], "exact_quotes": ["嗯"], "category": "filler", "explanation": "独立语气词",
         "kept_cue_ids": [], "kept_exact_quotes": []},
        {"cue_ids": ["repeat"], "exact_quotes": ["一起读书"], "category": "repetition", "explanation": "后文重说一次",
         "kept_cue_ids": ["keep"], "kept_exact_quotes": ["一起读书"]},
        {"cue_ids": ["false"], "exact_quotes": ["读五分钟"], "category": "false_start", "explanation": "后句修正分钟数",
         "kept_cue_ids": ["correct"], "kept_exact_quotes": ["不，读十分钟"]}]}


@pytest.fixture
def model_http(monkeypatch):
    state = {"posts": [], "gets": 0, "signature": "a" * 64, "response": suggestions(), "status": 200,
             "entered": Event(), "release": Event(), "block": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            state["gets"] += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"ready": True, "single_request": True, "provider": "local",
                "profile": "semantic-fixture", "model": "semantic-fixture", "protocol": "openai",
                "signature": state["signature"]}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["posts"].append(body)
            state["entered"].set()
            if state["block"]:
                state["release"].wait(10)
            self.send_response(state["status"])
            self.end_headers()
            if state["status"] != 200:
                self.wfile.write(b'{"detail":{"code":"E_SEMANTIC_RESPONSE_UNKNOWN","response_unknown":true}}')
                return
            self.wfile.write(json.dumps({"ok": True, "content": json.dumps(state["response"], ensure_ascii=False),
                "provider_signature": body["provider_signature"], "request_count": 1, "finish_reason": "stop"},
                ensure_ascii=False).encode())

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()

    class Gateway:
        def request(self, path, method="GET", body=None, timeout=15):
            request = urllib.request.Request("http://127.0.0.1:%d%s" % (http.server_port, path),
                data=None if body is None else json.dumps(body, ensure_ascii=False).encode(), method=method,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as exc:
                raise LegacyAPIError(exc.code, "fixture", payload=json.loads(exc.read())) from None

    monkeypatch.setattr(semantic_model_gateway, "_gateway", lambda _ss: Gateway())
    yield state
    state["release"].set()
    http.shutdown()
    http.server_close()
    thread.join(5)


def prepare(env, request_id="semantic-first", **patch):
    if env.ss._subtitle_documents().get(env.sid) is None:
        env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], cues(), 0, "subtitle-first")
    args = {"asset_id": env.asset["asset_id"], "base_revision": env.doc["revision"],
            "subtitle_revision": 1, "client_request_id": request_id, **patch}
    return env.ss._semantic_reviews().prepare(env.sid, args)


def approve(env, prepared, **patch):
    confirmation = prepared["confirmation"]
    return env.ss.confirm(env.sid, confirmation["confirmation_id"], "approve", confirmation["digest"],
                          **{"origin": "ui", "cost_confirmed": True, **patch})


def wait_review(env, review_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = env.ss._semantic_reviews().observe(env.sid, review_id)
        if result["semantic_review"]["state"] not in ("running", "pending_confirmation"):
            return result
        time.sleep(.01)
    pytest.fail("semantic analysis did not complete")


def complete(env, model_http):
    prepared = prepare(env)
    approve(env, prepared)
    result = wait_review(env, prepared["semantic_review"]["review_id"])
    assert result["semantic_review"]["state"] == "succeeded", result
    return result


def test_confirmed_http_merge_preserves_silence_and_versions(env, model_http):
    old = deepcopy(env.doc)
    prepared = prepare(env)
    assert model_http["posts"] == []
    assert prepared["semantic_review"]["estimate"] == {"text_chars": 19, "cue_count": 5,
        "request_count": 1, "price_known": False, "cost": None, "currency": "CNY"}
    assert prepare(env) == prepared
    approve(env, prepared)
    result = wait_review(env, prepared["semantic_review"]["review_id"])
    assert result["semantic_review"]["state"] == "succeeded", result
    document = result["precut_draft"]
    assert document["revision"] == old["revision"] + 1
    assert document["candidates"][0] == old["candidates"][0]
    semantic = document["candidates"][1:]
    assert [(c["start"], c["end"]) for c in semantic] == [(.2, .5), (.6, 1.2), (3.5, 3.8)]
    assert all(c["decision"] == "pending" and c["stale"] is False for c in semantic)
    assert env.documents.get(env.sid, old["revision"]) == old
    assert len(model_http["posts"]) == 1
    assert "start" not in model_http["posts"][0]["prompt"]
    assert env.db.query_one("SELECT COUNT(*) n FROM tasks")["n"] == 0


@pytest.mark.parametrize("patch", [{"origin": "model"}, {"origin": "internal"}, {"cost_confirmed": False}])
def test_only_ui_cost_approval_submits(env, model_http, patch):
    prepared = prepare(env)
    with pytest.raises(SessionError) as error:
        approve(env, prepared, **patch)
    assert error.value.code == "E_SEMANTIC_COST_CONFIRMATION"
    assert model_http["posts"] == []


def test_reject_and_expired_confirmations_do_not_submit(env, model_http):
    prepared = prepare(env)
    cfm = prepared["confirmation"]
    env.ss.confirm(env.sid, cfm["confirmation_id"], "reject", cfm["digest"])
    assert env.ss._semantic_reviews().observe(env.sid, prepared["semantic_review"]["review_id"])["semantic_review"]["state"] == "rejected"
    second = prepare(env, "second")
    env.db.execute("UPDATE agent_session_confirmations SET expires_at='2000-01-01T00:00:00+00:00' WHERE confirmation_id=?",
                   (second["confirmation"]["confirmation_id"],))
    with pytest.raises(SessionError):
        approve(env, second)
    assert model_http["posts"] == []


def test_provider_signature_change_requires_new_confirmation(env, model_http):
    prepared = prepare(env)
    model_http["signature"] = "b" * 64
    with pytest.raises(SessionError) as error:
        approve(env, prepared)
    assert error.value.code == "E_SEMANTIC_MODEL_CHANGED"
    assert model_http["posts"] == []


@pytest.mark.parametrize("change", ["subtitle", "decisions"])
def test_changes_during_http_prevent_merge_and_keep_latest_head(env, model_http, change):
    model_http["block"] = True
    prepared = prepare(env)
    approve(env, prepared)
    assert model_http["entered"].wait(5)
    if change == "subtitle":
        edited = cues()
        edited[0]["text"] = "嗯嗯"
        env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], edited, 1, "subtitle-second")
        expected = env.doc
    else:
        expected = env.documents.decide(env.sid, env.doc["revision"],
            [{"candidate_id": "silence_0001", "decision": "reject"}], "keep-silence")
    model_http["release"].set()
    result = wait_review(env, prepared["semantic_review"]["review_id"])
    assert result["semantic_review"]["state"] == "failed"
    assert env.documents.get(env.sid) == expected
    assert len(model_http["posts"]) == 1


def test_http_unknown_never_resubmits_same_review(env, model_http):
    model_http["status"] = 503
    prepared = prepare(env)
    approve(env, prepared)
    result = wait_review(env, prepared["semantic_review"]["review_id"])
    assert result["semantic_review"]["state"] == "interrupted"
    env.ss._semantic_reviews().submit(env.sid, result["semantic_review"]["review_id"])
    time.sleep(.05)
    assert len(model_http["posts"]) == 1
    with pytest.raises(SessionError):
        approve(env, prepared)


def test_stale_subtitle_blocks_accept_mapping_and_old_plan_render(env, model_http):
    result = complete(env, model_http)
    document = result["precut_draft"]
    candidate = document["candidates"][1]
    document = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": candidate["candidate_id"], "decision": "accept"}], "adopt")
    preview = preview_precut_mapping(env.ss, env.sid, {"revision": document["revision"], "subtitle_revision": 1})
    saved = prepare_precut_plan(env.ss, env.sid, {"base_revision": document["revision"], "subtitle_revision": 1,
        "base_plan_revision": 0, "confirm_subtitle_review": True, "client_request_id": "semantic-plan"})
    assert saved["ready"] and preview["duration_seconds"] == pytest.approx(4.7)
    edited = cues()
    edited[0]["text"] = "更新了"
    subtitle = env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], edited, 1, "new-source")
    with pytest.raises(PrecutDocumentError) as error:
        env.documents.decide(env.sid, document["revision"], [{"candidate_id": candidate["candidate_id"], "decision": "accept"}], "old-adopt")
    assert error.value.code == "E_SEMANTIC_STALE"
    with pytest.raises(PrecutMappingError):
        build_precut_mapping(document, subtitle)
    with pytest.raises(SessionError) as error:
        env.ss._tool_render_preview(env.sid, {"explicit": True, "seconds": 5}, "")
    assert error.value.code == "E_SEMANTIC_STALE"
    silence_updated = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": "silence_0001", "decision": "reject"}], "stale-subtitle-keep-silence")
    document = silence_updated
    document = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": candidate["candidate_id"], "decision": "pending"}], "undo-old")
    assert document["candidates"][0]["decision"] == "reject"
    assert env.documents.get(env.sid)["candidates"][1]["stale"] is True
    preview_precut_mapping(env.ss, env.sid, {"revision": document["revision"], "subtitle_revision": 2})
    env.db.execute("DELETE FROM agent_session_plans WHERE session_id=?", (env.sid,))


def test_same_stat_source_change_blocks_approval(env, model_http):
    prepared = prepare(env)
    original = env.source.stat()
    data = bytearray(env.source.read_bytes())
    data[-1] ^= 1
    env.source.write_bytes(data)
    os.utime(env.source, ns=(original.st_atime_ns, original.st_mtime_ns))
    with pytest.raises(SessionError) as error:
        approve(env, prepared)
    assert error.value.code == "E_SEMANTIC_STALE"
    assert model_http["posts"] == []


def test_source_hash_and_http_run_without_session_or_database_lock(env, model_http, monkeypatch):
    import jiuri.precut_semantic as semantic
    original = semantic.source_hash
    def checked(path):
        assert not env.ss._lock._is_owned()
        assert env.db._tx_depth == 0
        return original(path)
    monkeypatch.setattr(semantic, "source_hash", checked)
    model_http["block"] = True
    prepared = prepare(env)
    approve(env, prepared)
    assert model_http["entered"].wait(5)
    started = time.monotonic()
    assert env.ss._row(env.sid)
    assert env.db.query_one("SELECT COUNT(*) n FROM tasks")["n"] == 0
    assert time.monotonic() - started < .2
    model_http["release"].set()
    assert wait_review(env, prepared["semantic_review"]["review_id"])["semantic_review"]["state"] == "succeeded"


def test_restart_recovers_running_analysis_as_interrupted(env, model_http):
    prepared = prepare(env)
    review_id = prepared["semantic_review"]["review_id"]
    service = env.ss._semantic_reviews()
    record = service._row(env.sid, review_id)
    record.update(state="running", owner=service.owner)
    service._save(record)
    restarted = PrecutSemanticService(AgentSessionService(env.ss.ctx))
    assert restarted.observe(env.sid, review_id)["semantic_review"]["state"] == "interrupted"
    assert model_http["posts"] == []


def test_empty_result_creates_revision_without_changing_saved_decisions(env, model_http):
    model_http["response"] = {"candidates": []}
    result = complete(env, model_http)
    assert result["precut_draft"]["revision"] == env.doc["revision"] + 1
    assert result["precut_draft"]["candidates"] == env.doc["candidates"]


def test_semantic_only_document_without_prior_silence(env, model_http):
    env.sid = env.ss.create_session("agent")["session"]["session_id"]
    env.ss._store_manifest(env.sid, {"files": [env.asset]})
    env.doc = {"revision": 0}
    result = complete(env, model_http)
    assert result["precut_draft"]["revision"] == 1
    assert len(result["precut_draft"]["candidates"]) == 3
    assert result["precut_draft"]["detector"]["min_silence"] == .4


@pytest.mark.parametrize("mutate,code", [
    (lambda raw: raw["candidates"][0].update(start=1), "E_SEMANTIC_RESPONSE"),
    (lambda raw: raw["candidates"][0].update(exact_quotes=["额"]), "E_SEMANTIC_EVIDENCE"),
    (lambda raw: raw["candidates"][0].update(category="cut_everything"), "E_SEMANTIC_CATEGORY"),
    (lambda raw: raw["candidates"][0].update(kept_cue_ids=["correct"], kept_exact_quotes=["不，读十分钟"]), "E_SEMANTIC_EVIDENCE"),
    (lambda raw: raw["candidates"][2].update(kept_cue_ids=["repeat"], kept_exact_quotes=["一起读书"]), "E_SEMANTIC_EVIDENCE"),
    (lambda raw: raw["candidates"][1].update(kept_cue_ids=[], kept_exact_quotes=[]), "E_SEMANTIC_EVIDENCE"),
    (lambda raw: raw["candidates"][0].update(cue_ids=["filler", "keep"], exact_quotes=["嗯", "一起读书"]), "E_SEMANTIC_EVIDENCE"),
])
def test_strict_output_evidence_rejects_forgery(mutate, code):
    raw = suggestions()
    mutate(raw)
    with pytest.raises(SessionError) as error:
        validate_suggestions(raw, {"cues": cues()}, "review")
    assert error.value.code == code


def test_response_and_candidate_limits():
    with pytest.raises(SessionError, match="256 KiB"):
        validate_suggestions("x" * (256 * 1024 + 1), {"cues": cues()}, "review")
    with pytest.raises(SessionError, match="100"):
        validate_suggestions({"candidates": [suggestions()["candidates"][0]] * 101}, {"cues": cues()}, "review")


def test_analysis_and_candidate_event_failure_rolls_back_revision(env, model_http, monkeypatch):
    original = env.ss.append_event
    def append(sid, run_id, kind, payload):
        if kind == "precut_draft_updated":
            raise RuntimeError("fixture write event failure")
        return original(sid, run_id, kind, payload)
    monkeypatch.setattr(env.ss, "append_event", append)
    prepared = prepare(env)
    approve(env, prepared)
    result = wait_review(env, prepared["semantic_review"]["review_id"])
    assert result["semantic_review"]["state"] == "interrupted"
    assert env.documents.get(env.sid) == env.doc
    assert env.db.query_one("SELECT COUNT(*) n FROM agent_session_precut_revisions")["n"] == 2


def test_prepare_event_failure_rolls_back_confirmation_and_analysis(env, model_http, monkeypatch):
    original = env.ss.append_event
    def append(sid, run_id, kind, payload):
        if kind == "confirmation_required":
            raise RuntimeError("fixture confirmation event failure")
        return original(sid, run_id, kind, payload)
    monkeypatch.setattr(env.ss, "append_event", append)
    with pytest.raises(RuntimeError):
        prepare(env)
    assert env.db.query_one("SELECT COUNT(*) n FROM agent_session_confirmations")["n"] == 0
    assert env.db.query_one("SELECT COUNT(*) n FROM agent_precut_semantic_reviews")["n"] == 0
    assert model_http["posts"] == []


def test_request_identity_mismatch_is_rejected(env, model_http):
    prepare(env)
    with pytest.raises(SessionError) as error:
        prepare(env, base_revision=1)
    assert error.value.code == "E_SEMANTIC_IDEMPOTENCY"
    assert model_http["posts"] == []


def test_shutdown_marks_running_review_and_ignores_late_response(env, model_http):
    model_http["block"] = True
    prepared = prepare(env)
    approve(env, prepared)
    assert model_http["entered"].wait(5)
    service = env.ss._semantic_reviews()
    service.shutdown()
    assert service.observe(env.sid, prepared["semantic_review"]["review_id"])["semantic_review"]["state"] == "interrupted"
    model_http["release"].set()
    for thread in list(service.threads):
        thread.join(5)
    assert env.documents.get(env.sid) == env.doc


def test_prepare_scope_limits_reject_before_provider_call(env, model_http):
    long = [{"cue_id": "long", "start": 0, "end": 1, "text": "字" * 30001}]
    env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], long, 0, "too-long")
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.code == "E_SEMANTIC_SCOPE"
    assert model_http["posts"] == []


def test_decision_mapping_and_plan_hashes_run_outside_locks(env, model_http, monkeypatch):
    result = complete(env, model_http)
    import jiuri.precut_semantic as semantic
    original = semantic.source_hash
    def checked(path):
        assert not env.ss._lock._is_owned()
        assert env.db._tx_depth == 0
        return original(path)
    monkeypatch.setattr(semantic, "source_hash", checked)
    document = result["precut_draft"]
    document = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": document["candidates"][1]["candidate_id"], "decision": "accept"}], "adopt-outside-lock")
    preview_precut_mapping(env.ss, env.sid, {"revision": document["revision"], "subtitle_revision": 1})
    plan = prepare_precut_plan(env.ss, env.sid, {"base_revision": document["revision"], "subtitle_revision": 1,
        "base_plan_revision": 0, "confirm_subtitle_review": True, "client_request_id": "plan-outside-lock"})["plan"]
    proof = env.ss._semantic_plan_proof(env.sid, plan)
    env.ss._task_request(env.ss._row(env.sid), plan, "preview", 5, semantic_proof=proof)
    env.db.execute("DELETE FROM agent_session_plans WHERE session_id=?", (env.sid,))


def test_retained_correction_cannot_be_cut_by_existing_accepted_silence(env, model_http):
    edited = cues()
    edited[2].update(start=2.5, end=2.9)
    env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], edited, 0, "overlap-subtitle")
    result = complete(env, model_http)
    document = result["precut_draft"]
    repeated = next(c for c in document["candidates"] if c.get("reason") == "repetition")
    with pytest.raises(PrecutDocumentError) as error:
        env.documents.decide(env.sid, document["revision"],
            [{"candidate_id": repeated["candidate_id"], "decision": "accept"}], "keep-conflict")
    assert error.value.code == "E_SEMANTIC_KEEP_CONFLICT"
    assert env.documents.get(env.sid)["revision"] == document["revision"]
    forged = deepcopy(document)
    next(c for c in forged["candidates"] if c["candidate_id"] == repeated["candidate_id"])["decision"] = "accept"
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(forged, env.ss._subtitle_documents().get(env.sid))
    assert error.value.code == "E_SEMANTIC_KEEP_CONFLICT"


def test_later_silence_accept_checks_existing_semantic_kept_evidence(env, model_http):
    edited = cues()
    edited[2].update(start=2.5, end=2.9)
    env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], edited, 0, "overlap-subtitle")
    env.doc = env.documents.decide(env.sid, env.doc["revision"],
        [{"candidate_id": "silence_0001", "decision": "reject"}], "keep-before-model")
    result = complete(env, model_http)
    document = result["precut_draft"]
    repeated = next(c for c in document["candidates"] if c.get("reason") == "repetition")
    document = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": repeated["candidate_id"], "decision": "accept"}], "adopt-repeat")
    with pytest.raises(PrecutDocumentError) as error:
        env.documents.decide(env.sid, document["revision"],
            [{"candidate_id": "silence_0001", "decision": "accept"}], "later-silence")
    assert error.value.code == "E_SEMANTIC_KEEP_CONFLICT"


def test_serialized_prompt_size_is_checked_before_preparing_confirmation(env, model_http):
    values = [{"cue_id": ("q" * 120) + str(i), "start": i * .002, "end": (i + 1) * .002, "text": "嗯"}
              for i in range(1000)]
    env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], values, 0, "many-long-ids")
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.code == "E_SEMANTIC_SCOPE"
    assert env.db.query_one("SELECT COUNT(*) n FROM agent_session_confirmations")["n"] == 0
    assert model_http["posts"] == []


def test_semantic_plan_retry_checks_current_subtitle_binding(env, model_http, monkeypatch):
    result = complete(env, model_http)
    document = result["precut_draft"]
    document = env.documents.decide(env.sid, document["revision"],
        [{"candidate_id": document["candidates"][1]["candidate_id"], "decision": "accept"}], "retry-adopt")
    plan = prepare_precut_plan(env.ss, env.sid, {"base_revision": document["revision"], "subtitle_revision": 1,
        "base_plan_revision": 0, "confirm_subtitle_review": True, "client_request_id": "retry-plan"})["plan"]
    data = env.ss._row(env.sid)
    proof = env.ss._semantic_plan_proof(env.sid, plan)
    request = env.ss._task_request(data, plan, "preview", 5, semantic_proof=proof)
    task = {"request": request, "output_dir": data["output_dir"]}
    intent = {"plan_revision": plan["revision"], "confirmation_id": "", "kind": "preview"}
    monkeypatch.setattr(env.ss, "_retry_source", lambda *_: (task, intent))
    assert env.ss._retry_context(env.sid, "task-fixture", proof)[0]["source_request"] == request
    edited = cues()
    edited[0]["text"] = "重新识别"
    env.ss._subtitle_documents().save(env.sid, env.asset["asset_id"], edited, 1, "retry-edited-source")
    with pytest.raises(SessionError) as error:
        env.ss._retry_context(env.sid, "task-fixture", proof)
    assert error.value.code == "E_SEMANTIC_STALE"
    env.db.execute("DELETE FROM agent_session_plans WHERE session_id=?", (env.sid,))


@pytest.mark.parametrize("decision", ["accept", "reject", "pending"])
def test_semantic_candidate_decisions_require_ui_origin(env, model_http, decision):
    result = complete(env, model_http)
    document = result["precut_draft"]
    args = {"base_revision": document["revision"], "decisions": [
        {"candidate_id": document["candidates"][1]["candidate_id"], "decision": decision}],
        "client_request_id": "human-decision-" + decision}
    with pytest.raises(SessionError) as error:
        env.ss.call_tool(env.sid, "decide_precut_candidates", args, origin="model")
    assert error.value.code == "E_SEMANTIC_USER_ACTION"
    assert env.documents.get(env.sid)["revision"] == document["revision"]
    assert env.ss.call_tool(env.sid, "decide_precut_candidates", args, origin="ui")["ok"]
