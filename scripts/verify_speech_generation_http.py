"""Exercise speech confirmation, recovery, audio adoption, and history over HTTP."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ["JIURI_SPEECH_LAB"]).resolve()
if not LAB.is_relative_to((ROOT / "artifacts").resolve()):
    raise SystemExit("Use a lab inside artifacts")
STATE = json.loads((LAB / "server.json").read_text(encoding="utf-8"))
if urllib.parse.urlparse(STATE["base"]).hostname != "127.0.0.1":
    raise SystemExit("Use a loopback lab")
SID = STATE["sessionId"]
PREFIX = "/agent/sessions/" + SID
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
REPORT = {"ok": False, "checks": [], "media": [], "paidCalls": 0,
          "scriptSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def raw(path, payload=None, auth=True):
    req = urllib.request.Request(
        STATE["base"] + "/api/v1" + path,
        data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + STATE["token"]} if auth else {})},
        method="GET" if payload is None else "POST",
    )
    try:
        with OPENER.open(req, timeout=45) as response:
            data = response.read()
            value = json.loads(data) if "json" in response.headers.get("Content-Type", "") else data
            return response.status, value, dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc), dict(exc.headers)


def request(path, payload=None):
    status, value, _headers = raw(path, payload)
    assert status == 200, (path, status, value)
    assert "local-speech-fixture" not in json.dumps(value, ensure_ascii=False)
    return value


def tool(name, args):
    value = request(PREFIX + "/tools/" + name, {"args": args})
    assert value.get("ok") is True
    return value["result"]


def posts():
    return json.loads((LAB / "provider-hits.json").read_text(encoding="utf-8"))


def record(name, **facts):
    REPORT["checks"].append({"name": name, "ok": True, **facts})
    print(json.dumps({"check": name, "ok": True}), flush=True)


try:
    content = {
        "schema_version": 1, "title": "亲子阅读口播", "script": "挑选适龄绘本。每天共读十分钟。",
        "character_source": "本机受控测试", "segments": [
            {"segment_id": "b-first", "order": 0, "text": "挑选适龄绘本。\r\n每天安排共读。"},
            {"segment_id": "a-second", "order": 1, "text": "每天共读十分钟。"},
        ],
    }
    created = tool("prepare_speech_draft", {"content": content, "base_revision": 0, "client_request_id": "speech-http-draft"})
    draft = created["speech_draft"]
    assert draft["revision"] == 1 and len(draft["segments"]) == 2
    prepared = tool("prepare_speech_generation", {"base_revision": 1, "scope": "whole_script", "client_request_id": "speech-http-prepare"})
    assert prepared["ready"] is True
    generation = prepared["generation_draft"]
    gid = generation["generation_id"]
    assert generation["segment_ids"] == ["b-first", "a-second"]
    assert len(posts()) == 0
    status, failure, _headers = raw(PREFIX + "/tools/resume_speech_generation", {"args": {
        "generation_id": gid, "client_request_id": generation["client_request_id"]}})
    assert status == 422 and len(posts()) == 0
    record("saved segments and frozen generation", revision=1, segments=generation["segment_ids"])

    confirmed = tool("confirm_speech_generation", {"generation_id": gid, "draft_digest": generation["draft_digest"],
        "cost_confirmed": True, "client_request_id": "speech-http-confirm"})
    confirmation = confirmed["confirmation"]
    assert confirmation["action"] == "speech_tts_generation"
    assert len(posts()) == 0
    submitted = request(PREFIX + "/confirmations/" + confirmation["confirmation_id"], {
        "decision": "approve", "digest": confirmation["digest"]})
    snapshot = request(PREFIX)
    current = next(item for item in snapshot["speech_generations"] if item["generation_id"] == gid)
    assert current["status"] == "unknown" and not current["job_id"]
    record("confirmation gates submission and preserves unknown response", state=current["status"])

    recovered = tool("resume_speech_generation", {"generation_id": gid, "client_request_id": generation["client_request_id"]})
    job_id = recovered["generation"]["job_id"]
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        current = tool("observe_speech_generation", {"generation_id": gid})["generation"]
        if current["status"] in ("done", "succeeded"):
            break
        assert current["status"] not in ("error", "failed", "interrupted"), current.get("error")
        time.sleep(.15)
    assert current["status"] in ("done", "succeeded")
    assert len(current["outputs"]) == 2 and len(posts()) == 2
    assert posts()[0]["inputDigest"] == hashlib.sha256(content["segments"][0]["text"].encode("utf-8")).hexdigest()
    ledger = json.loads((LAB / "tts-requests.json").read_text(encoding="utf-8"))
    assert ledger[0]["job_id"] == ledger[1]["job_id"] == job_id
    assert ledger[0]["duplicate"] is False and ledger[1]["duplicate"] is True
    record("recovery reuses original job", jobId=job_id, providerPosts=2, crlfTextPreserved=True)

    mimes = []
    for index, output in enumerate(current["outputs"]):
        assert output["available"] is True
        assert output["segment_id"] == content["segments"][index]["segment_id"]
        path = urllib.parse.urlsplit(output["media_url"]).path.removeprefix("/api/v1")
        assert raw(path, auth=False)[0] == 401
        status, audio, headers = raw(path)
        assert status == 200 and isinstance(audio, bytes) and len(audio) > 1024
        mime = next(value for key, value in headers.items() if key.lower() == "content-type")
        mimes.append(mime)
        saved = LAB / ("received-" + str(index) + (".wav" if index else ".mp3"))
        saved.write_bytes(audio)
        probe = subprocess.run([STATE["ffprobe"], "-v", "error", "-show_format", "-show_streams", "-of", "json", str(saved)], capture_output=True, check=True)
        info = json.loads(probe.stdout)
        assert any(stream["codec_type"] == "audio" for stream in info["streams"])
        assert 1.9 < float(info["format"]["duration"]) < 2.2
        decode = subprocess.run([STATE["ffmpeg"], "-v", "error", "-i", str(saved), "-f", "null", "-"], capture_output=True)
        assert decode.returncode == 0
        REPORT["media"].append({"index": index, "segmentId": output["segment_id"], "mime": mime,
            "duration": float(info["format"]["duration"]), "bytes": len(audio), "decodeExit": 0,
            "sha256": hashlib.sha256(audio).hexdigest()})
    assert mimes[0].startswith("audio/mpeg") and mimes[1].startswith("audio/wav"), mimes
    record("protected real audio and format detection", mimeTypes=mimes)

    adopted_ids = []
    for index, output in enumerate(current["outputs"]):
        args = {"generation_id": gid, "output_index": index, "base_revision": 1,
            "segment_id": output["segment_id"], "client_request_id": "speech-http-adopt-" + str(index)}
        adopted = tool("adopt_speech_generation", args)
        replay = tool("adopt_speech_generation", args)
        assert adopted["asset"]["asset_id"] == replay["asset"]["asset_id"]
        assert adopted["speech_draft"]["revision"] == 1
        adopted_ids.append(adopted["asset"]["asset_id"])
    snapshot = request(PREFIX)
    assert len(snapshot["speech_audio_assets"]) == 2
    assert snapshot["speech_draft"]["revision"] == 1
    assert not (snapshot.get("manifest") or {}).get("assets")
    assert all("path" not in item for item in snapshot["speech_audio_assets"])
    record("audio adoption is idempotent and restores history", assetIds=adopted_ids, revision=1)

    other = request("/agent/sessions", {"workspace": "agent", "output_dir": STATE["outputs"]})
    other_sid = other["session"]["session_id"]
    status, failure, _headers = raw("/agent/sessions/" + other_sid + "/tools/observe_speech_generation", {"args": {"generation_id": gid}})
    assert status == 422 and failure["detail"]["code"] == "E_SPEECH_GENERATION_SCOPE"
    stale = tool("prepare_speech_generation", {"base_revision": 1, "scope": "whole_script",
        "client_request_id": "speech-http-prepare-stale-confirm"})["generation_draft"]
    stale_confirmation = tool("confirm_speech_generation", {"generation_id": stale["generation_id"],
        "draft_digest": stale["draft_digest"], "cost_confirmed": True,
        "client_request_id": "speech-http-confirm-stale"})["confirmation"]
    content["segments"][0]["text"] = "按年龄挑选绘本。"
    updated = tool("update_speech_draft", {"content": content, "base_revision": 1, "client_request_id": "speech-http-update"})
    assert updated["speech_draft"]["revision"] == 2
    status, rejected_confirmation, _headers = raw(PREFIX + "/confirmations/" + stale_confirmation["confirmation_id"], {
        "decision": "approve", "digest": stale_confirmation["digest"]})
    assert status == 409, rejected_confirmation
    status, failure, _headers = raw(PREFIX + "/tools/prepare_speech_generation", {"args": {
        "base_revision": 1, "scope": "whole_script", "client_request_id": "speech-http-stale"}})
    assert status == 422
    assert len(posts()) == 2
    record("session scope and stale draft refuse submission", crossSessionCode="E_SPEECH_GENERATION_SCOPE",
        staleCode=failure["detail"]["code"], staleConfirmationCode=rejected_confirmation["detail"]["code"])
    REPORT["ok"] = True
except Exception as exc:
    REPORT["failure"] = {"type": type(exc).__name__, "message": str(exc)[:1000]}
    raise
finally:
    (LAB / "speech-http-report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
