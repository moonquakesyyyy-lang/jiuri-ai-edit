"""Run an isolated local story-draft lab for real HTTP and browser verification."""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB_VALUE = os.environ.get("JIURI_STORY_LAB", "").strip()
if not LAB_VALUE:
    raise SystemExit("JIURI_STORY_LAB must point to a new artifact lab directory")
LAB = Path(LAB_VALUE).resolve()
ARTIFACT_ROOT = (ROOT / "artifacts").resolve()
if not LAB.is_relative_to(ARTIFACT_ROOT):
    raise SystemExit("JIURI_STORY_LAB must be inside the project artifacts directory")
if LAB.exists():
    raise SystemExit("JIURI_STORY_LAB must not already exist")

FRONTEND_DIST = ROOT / "frontend" / "dist"
if not (FRONTEND_DIST / "index.html").is_file():
    raise SystemExit("frontend/dist is missing; build the frontend before story verification")

LAB.mkdir(parents=True)
(LAB / "data").mkdir()
STOP_FILE = LAB / "stop"
TOKEN = "story-local-only"
MODEL_CALLS: list[dict] = []
NETWORK_BLOCKS: list[dict] = []


def write_json(name: str, value) -> None:
    (LAB / name).write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _host_from_socket_args(args) -> str:
    if len(args) < 2:
        return ""
    address = args[1]
    if isinstance(address, tuple) and address:
        return str(address[0])
    return str(address or "")


def local_network_only(event: str, args) -> None:
    hosts: list[str] = []
    if event in ("socket.connect", "socket.sendto"):
        hosts.append(_host_from_socket_args(args))
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        hosts.append(str(args[0] if args else ""))
    for host in hosts:
        if host in ("127.0.0.1", "localhost", "::1"):
            continue
        block = {"event": event, "host": host}
        NETWORK_BLOCKS.append(block)
        write_json("network-blocks.json", NETWORK_BLOCKS)
        raise OSError("Story verification permits only loopback network access")


sys.addaudithook(local_network_only)
os.environ.update(
    JIURI_DATA_DIR=str(LAB / "data"),
    JIURI_NO_LEGACY="1",
    JIURI_UPDATE_DISABLE="1",
)
sys.path.insert(0, str(ROOT / "backend"))
from jiuri.server import JiuriService  # noqa: E402


def _story_content(context: dict) -> dict:
    materials = context.get("materials") or []
    asset_ids = [
        str(item["asset_id"])
        for item in materials
        if isinstance(item, dict) and item.get("asset_id")
    ][:3]
    shot_assets = [[asset_ids[index % len(asset_ids)]] if asset_ids else [] for index in range(3)]
    return {
        "schema_version": 1,
        "title": "家庭阅读三镜短剧",
        "synopsis": "一家人从书架上选书，在灯下共读，并把阅读习惯传递给第二天的生活。",
        "audience": "家庭观众",
        "purpose": "说明家庭阅读如何自然发生",
        "style": "温暖写实",
        "script": "第一镜选书，第二镜共读，第三镜合书相视而笑。",
        "episodes": [{
            "episode_id": "episode-reading-1",
            "order": 0,
            "title": "灯下的共读时刻",
            "content": "一家人从书架选书，坐到灯下共读。",
            "synopsis": "用三个连续动作完成家庭阅读情境。",
        }],
        "characters": [{
            "character_id": "character-reader-1",
            "name": "阅读中的家人",
            "appearance": "日常居家服装",
            "role": "共同阅读者",
            "reference_asset_ids": asset_ids[:1],
        }],
        "scenes": [{
            "scene_id": "scene-reading-room",
            "name": "家庭阅读角",
            "description": "书架旁的书桌与暖色台灯",
            "lighting": "暖色室内灯光",
            "reference_asset_ids": asset_ids[1:2],
        }],
        "shots": [
            {
                "shot_id": f"shot-reading-{index + 1}",
                "episode_id": "episode-reading-1",
                "order": index,
                "character_ids": ["character-reader-1"],
                "scene_id": "scene-reading-room",
                "duration_seconds": 3,
                "visual_prompt": [
                    "从书架抽出一本绘本",
                    "全家人围坐在暖灯下翻页共读",
                    "合上绘本，相视微笑",
                ][index],
                "video_prompt": "稳定的缓慢推近镜头，保持家庭阅读氛围",
                "dialogue": "",
                "voiceover": "",
                "continuity": "同一家庭、同一阅读角和同一本绘本",
                "source_asset_ids": shot_assets[index],
            }
            for index in range(3)
        ],
    }


def _gateway_context(body: dict) -> dict:
    system = str(body.get("system") or "")
    marker = "当前会话真实状态："
    if marker not in system:
        raise AssertionError("Agent request is missing model context")
    return json.loads(system.split(marker, 1)[1])


class StoryGateway:
    def chat_status(self):
        return {"ready": True, "configured": True}

    def agent_status(self):
        return {"ready": True, "configured": True}

    def request(self, path, method="POST", body=None, **_kwargs):
        if path != "/api/ai/chat" or method != "POST" or not isinstance(body, dict):
            raise AssertionError(f"Unexpected model request: {method} {path}")
        context = _gateway_context(body)
        MODEL_CALLS.append(context)
        write_json("model-calls.json", MODEL_CALLS)
        feedback = context.get("tool_feedback") or []
        if feedback:
            story_result = next(
                (
                    item.get("result", {}).get("story_draft")
                    for item in feedback
                    if item.get("tool") == "prepare_story_draft"
                    and item.get("ok")
                    and isinstance(item.get("result"), dict)
                ),
                None,
            )
            revision = story_result.get("revision") if isinstance(story_result, dict) else None
            reply = {
                "reply": f"三镜家庭阅读短剧已保存为 v{revision}，可以继续核对镜头。"
            }
            return {"reply": json.dumps(reply, ensure_ascii=False)}

        prompt = str(body.get("prompt") or "")
        if "创建三镜家庭阅读短剧" in prompt:
            decision = {
                "tool_calls": [{
                    "tool": "prepare_story_draft",
                    "args": {
                        "content": _story_content(context),
                        "base_revision": 0,
                        "client_request_id": "story-lab-family-reading-1",
                        "source_text": prompt,
                    },
                }],
            }
        else:
            decision = {"reply": "已读取当前家庭阅读三镜草稿。"}
        return {"reply": json.dumps(decision, ensure_ascii=False)}


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def request(self, method: str, path: str, body=None, timeout=30):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            self.base + "/api/v1" + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + TOKEN,
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read().decode("utf-8", "replace")
                return response.status, json.loads(payload) if payload else {}
        except urllib.error.HTTPError as error:
            payload = error.read().decode("utf-8", "replace")
            raise RuntimeError(
                f"{method} {path}: HTTP {error.code} {payload}"
            ) from error

    def get(self, path: str):
        return self.request("GET", path)

    def post(self, path: str, body=None):
        return self.request("POST", path, body or {})

    def put(self, path: str, body=None):
        return self.request("PUT", path, body or {})


def wait_run(api: Api, session_id: str, run_id: str, timeout=30.0) -> list[dict]:
    deadline = time.time() + timeout
    path = f"/agent/sessions/{session_id}/events?after_seq=0"
    while time.time() < deadline:
        status, body = api.get(path)
        events = body.get("events") or []
        if any(
            event.get("run_id") == run_id
            and event.get("type") in ("run_finished", "run_failed")
            for event in events
        ):
            return events
        time.sleep(0.1)
    raise TimeoutError(f"Agent run {run_id} did not finish")


def send_and_wait(api: Api, session_id: str, text: str, request_id: str):
    status, sent = api.post(
        f"/agent/sessions/{session_id}/messages",
        {"text": text, "client_message_id": request_id},
    )
    if status != 200:
        raise AssertionError(sent)
    events = wait_run(api, session_id, sent["run_id"])
    failed = [
        event for event in events
        if event.get("run_id") == sent["run_id"] and event.get("type") == "run_failed"
    ]
    if failed:
        raise AssertionError(failed[-1])
    status, snapshot = api.get(f"/agent/sessions/{session_id}")
    if status != 200:
        raise AssertionError(snapshot)
    return sent, events, snapshot


def browser_candidate() -> str:
    candidates = [
        ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe",
        Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
        Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
    ]
    return str(next((path for path in candidates if path.is_file()), candidates[-1]))


service = None
api = None
verification = {}
try:
    service = JiuriService(
        data_dir=str(LAB / "data"),
        token=TOKEN,
        start_worker=False,
    )
    service.ctx.agent_sessions._intent_gateway = lambda: StoryGateway()
    service.start()
    api = Api(service.base_url)

    status, health = api.get("/health")
    if (
        status != 200
        or (health.get("frontend") or {}).get("mode") != "dist"
    ):
        raise AssertionError(f"Current frontend dist is not active: {health}")
    status, created = api.post("/agent/sessions", {"workspace": "agent"})
    if status != 200:
        raise AssertionError(created)
    session_id = created["session"]["session_id"]
    status, selected = api.put(
        "/agent/selection/agent",
        {"session_id": session_id, "expected_revision": 0},
    )
    if status != 200:
        raise AssertionError(selected)

    created_request, create_events, first_snapshot = send_and_wait(
        api,
        session_id,
        "创建三镜家庭阅读短剧",
        "story-lab-user-create-1",
    )
    document = first_snapshot.get("story_draft")
    if not isinstance(document, dict):
        raise AssertionError(f"Story draft was not persisted: {first_snapshot}")
    if document.get("revision") != 1 or len(document["content"].get("shots") or []) != 3:
        raise AssertionError(f"Unexpected story draft: {document}")
    story_events = [
        event for event in create_events
        if event.get("run_id") == created_request["run_id"]
        and event.get("type") == "story_draft_updated"
    ]
    if len(story_events) != 1:
        raise AssertionError(f"Expected one story event, got {story_events}")

    duplicate_request, duplicate_events, duplicate_snapshot = send_and_wait(
        api,
        session_id,
        "创建三镜家庭阅读短剧",
        "story-lab-user-create-2",
    )
    story_events_after = [
        event for event in duplicate_events
        if event.get("run_id") == duplicate_request["run_id"]
        and event.get("type") == "story_draft_updated"
    ]
    if duplicate_snapshot["story_draft"]["revision"] != 1 or story_events_after:
        raise AssertionError("Idempotent story replay created another revision or event")

    status, read_tool = api.post(
        f"/agent/sessions/{session_id}/tools/get_story_draft",
        {"args": {}},
    )
    if (
        status != 200
        or not read_tool.get("ok")
        or read_tool["result"]["story_draft"]["revision"] != 1
    ):
        raise AssertionError(f"Story read tool failed: {read_tool}")

    verification = {
        "ok": True,
        "sessionId": session_id,
        "storyId": document["story_id"],
        "revision": document["revision"],
        "shotCount": len(document["content"]["shots"]),
        "assetCount": len(first_snapshot.get("manifest", {}).get("assets") or []),
        "createRunId": created_request["run_id"],
        "duplicateRunId": duplicate_request["run_id"],
        "storyEvents": len(story_events),
        "modelCalls": len(MODEL_CALLS),
        "paidCalls": 0,
        "researchCalls": 0,
    }
    write_json("story-draft.json", document)
    write_json("verification.json", verification)
    write_json("server.json", {
        **verification,
        "base": service.base_url,
        "token": TOKEN,
        "dataDir": str(LAB / "data"),
        "frontendDist": str(FRONTEND_DIST),
        "browser": browser_candidate(),
        "pid": os.getpid(),
        "port": service.port,
        "stopFile": str(STOP_FILE),
        "health": health,
    })
    print(json.dumps({
        "base": service.base_url,
        "sessionId": session_id,
        "storyId": document["story_id"],
        "revision": document["revision"],
        "pid": os.getpid(),
    }, ensure_ascii=False), flush=True)

    if os.environ.get("JIURI_STORY_VERIFY_ONCE") == "1":
        STOP_FILE.write_text("verified\n", encoding="utf-8")
    while not STOP_FILE.exists():
        time.sleep(0.2)
finally:
    if service is not None:
        service.stop()
    summary = {
        **verification,
        "stopped": True,
        "modelCalls": len(MODEL_CALLS),
        "networkBlocks": NETWORK_BLOCKS,
        "paidCalls": 0,
        "researchCalls": 0,
    }
    write_json("server-complete.json", summary)
