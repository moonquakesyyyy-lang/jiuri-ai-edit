"""Verify image model migration against an isolated, loopback story lab."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ["JIURI_STORY_VIDEO_LAB"]).resolve()
if not LAB.is_relative_to((ROOT / "artifacts").resolve()):
    raise SystemExit("Use an isolated lab inside artifacts")
STATE = json.loads((LAB / "server.json").read_text(encoding="utf-8"))
BASE = str(STATE["base"])
if urllib.parse.urlparse(BASE).hostname != "127.0.0.1" or not STATE.get("imageMode"):
    raise SystemExit("Use a loopback image-mode story lab")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PARAMS = LAB / "legacy-data" / "语音参数.json"
CONFIG = LAB / "data" / "config.json"
REPORT = {"ok": False, "checks": [], "paidCalls": 0, "providerSubmissions": 0}
SCRIPT_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
REPORT["scriptSha256"] = SCRIPT_SHA


def request(path: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        BASE + "/api/v1" + path,
        data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + STATE["token"], "Content-Type": "application/json"},
        method="GET" if payload is None else "PUT",
    )
    try:
        with OPENER.open(req, timeout=40) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        body = json.load(exc)
        raise AssertionError(f"{req.method} {path}: HTTP {exc.code}; {body.get('error', {}).get('code')}") from exc
    encoded = json.dumps(body, ensure_ascii=False)
    assert "local-image-fixture" not in encoded
    assert "local-chat-changed" not in encoded
    return body


def ui_payload(hub: dict) -> dict:
    return {
        "providers": [{key: copy.deepcopy(provider[key]) for key in (
            "id", "name", "base_url", "protocol", "models")} for provider in hub["providers"]],
        "assignments": copy.deepcopy(hub["assignments"]),
    }


def file_hashes() -> dict:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (PARAMS, CONFIG)}


def check_image(enabled: bool = True) -> dict:
    cap = request("/image/capability")
    assert cap["ready"] is enabled, cap.get("reason")
    if enabled:
        assert cap["model"] == "story-local-image"
        assert cap["profile"] == "九日图像（模型设置）"
        assert cap["protocol"] == "openai" and cap["idempotent_submission"] is True
        stored = json.loads(PARAMS.read_text(encoding="utf-8-sig"))
        name = stored["ai_roles"]["image"]
        assert name == cap["profile"]
        profile = stored["ai_profiles"][name]
        assert profile["base_url"] == STATE["providerBase"] + "/v1"
        assert profile["key"] == "local-image-fixture"
    return {key: cap[key] for key in ("ready", "model", "profile", "protocol")}


def record(name: str, **facts) -> None:
    REPORT["checks"].append({"name": name, "ok": True, **facts})
    print(json.dumps({"check": name, "ok": True}, ensure_ascii=True), flush=True)


try:
    initial = file_hashes()
    hub = request("/settings/models")
    assert initial == file_hashes()
    assert hub["assignments"]["image"]["model"] == "story-local-image"
    record("read-only legacy image migration", hashesUnchanged=True)

    for number in range(2):
        saved = request("/settings/models", ui_payload(hub))
        assert saved["attached"] is True
        check_image()
        hub = request("/settings/models")
    image_provider_id = hub["assignments"]["image"]["provider"]
    internal_hub = json.loads(CONFIG.read_text(encoding="utf-8"))["model_hub"]
    image_provider = next(p for p in internal_hub["providers"] if p["id"] == image_provider_id)
    assert image_provider["key_source_profile"] == "九日图像（模型设置）"
    record("migration and repeated save", saves=2, capability=check_image())

    changed = ui_payload(hub)
    changed["providers"].append({
        "id": "chat-check", "name": "Local chat check", "protocol": "openai",
        "base_url": STATE["providerBase"] + "/chat-v1", "api_key": "local-chat-changed",
        "models": [{"id": "local-chat-model", "kinds": ["chat"]}],
    })
    changed["assignments"]["chat"] = {"provider": "chat-check", "model": "local-chat-model"}
    request("/settings/models", changed)
    check_image()
    request("/settings/models", ui_payload(request("/settings/models")))
    record("chat endpoint and key change preserve image", capability=check_image())

    disabled_chat = ui_payload(request("/settings/models"))
    disabled_chat["assignments"]["chat"] = {"provider": "", "model": ""}
    request("/settings/models", disabled_chat)
    check_image()
    request("/settings/models", ui_payload(request("/settings/models")))
    record("chat disable preserves image", capability=check_image())

    enabled_chat = ui_payload(request("/settings/models"))
    enabled_chat["assignments"]["chat"] = {"provider": "chat-check", "model": "local-chat-model"}
    request("/settings/models", enabled_chat)
    request("/settings/models", ui_payload(request("/settings/models")))
    record("chat re-enable preserves image", capability=check_image())

    disabled_image = ui_payload(request("/settings/models"))
    assignment = copy.deepcopy(disabled_image["assignments"]["image"])
    disabled_image["assignments"]["image"] = {"provider": "", "model": ""}
    request("/settings/models", disabled_image)
    check_image(False)
    readback = request("/settings/models")
    assert readback["assignments"]["image"] == {"provider": "", "model": ""}
    request("/settings/models", ui_payload(readback))
    record("explicit image disable survives reload", capability=check_image(False))

    enabled_image = ui_payload(request("/settings/models"))
    provider = next(p for p in enabled_image["providers"] if p["id"] == assignment["provider"])
    provider["api_key"] = "local-image-fixture"
    enabled_image["assignments"]["image"] = assignment
    request("/settings/models", enabled_image)
    request("/settings/models", ui_payload(request("/settings/models")))
    record("image re-enable and repeated save", capability=check_image())

    hits = json.loads((LAB / "provider-hits.json").read_text(encoding="utf-8"))
    REPORT["providerSubmissions"] = sum(hit["method"] == "POST" for hit in hits)
    assert REPORT["providerSubmissions"] == 0
    REPORT["ok"] = True
except Exception as exc:
    REPORT["failure"] = {"type": type(exc).__name__, "message": str(exc)}
    raise
finally:
    (LAB / "model-hub-http-report.json").write_text(
        json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
