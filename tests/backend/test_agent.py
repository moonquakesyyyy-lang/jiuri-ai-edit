# -*- coding: utf-8 -*-
"""Agent 规划与运行时：真实链路、来源可审阅、能力分级、失败可诊断。

三层覆盖：
1. 本地规则真实规划出片（不依赖任何密钥）。
2. v2 任务链（POST /tasks → 模型规划 → 渲染 → 任务状态可查）：远端用**本地 mock
   供应商**（`_MockProvider`，127.0.0.1 上的 /v1/chat/completions）驱动；
   这里验证的是「模型返回 → 规划 → 任务」这条链的形状与来源标注，
   **不是真实模型推理**（没有真实凭据时不冒充）。
3. 原引擎运行时 `bch_agent_runtime`：openai_agents + OpenAIChatCompletionsModel 的
   结构化规划、json_schema 不受支持时的降级、坏 JSON 的结构化诊断、能力三项探测。
"""
from __future__ import annotations

import http.server
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from jiuri.engine.ffmpeg import FFmpegRunner

ROOT = Path(__file__).resolve().parents[2]
LEGACY_SRC = ROOT / "legacy" / "app" / "src"


# ------------------------------------------------ 真机数据目录隔离（硬约束）

@pytest.fixture(autouse=True)
def isolate_store(tmp_path, monkeypatch):
    """任何用例都不许碰用户的真实档案目录。

    `%APPDATA%\\批量剪辑助手\\语音参数.json` 里是真密钥与角色映射（含 image 的自然语言
    映射），误写会毁掉用户配置。原引擎的数据目录由 `BCH_STORE_DIR` 决定
    （bch_portable.store_dir 优先读它），v2 由 `JIURI_DATA_DIR` 决定 —— 两个都指到
    tmp，用例跑完即弃。
    """
    safe = tmp_path / "safe-store"
    (safe / "store").mkdir(parents=True, exist_ok=True)
    (safe / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BCH_STORE_DIR", str(safe / "store"))
    monkeypatch.setenv("JIURI_DATA_DIR", str(safe / "data"))
    yield safe


# ------------------------------------------------ 本地 mock 供应商（不是真实推理）

class _MockProvider:
    """最小 OpenAI 兼容端点：按模型名切换行为，并记录每次请求的特征。

    行为表（模型名 → 行为）：
      mock-agent   正常返回剪辑计划 JSON（shots 从 prompt 里的素材清单回填）
      mock-scenes  正常返回分镜 JSON（scenes）
      mock-garbage 返回一句人话，不是 JSON
      mock-schema  请求里带 response_format → 400（模拟不支持结构化输出的服务）
      mock-401     401（模拟密钥无效）
    """

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):        # 静音
                pass

            def do_POST(self):                    # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace") if length else "{}"
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {}
                provider._record(self.path, body, self.headers.get("Authorization") or "")
                status, payload, stream = provider._answer(body)
                if stream:
                    self._send_sse(payload, body.get("model") or "mock")
                else:
                    self._send_json(status, payload)

            def _send_json(self, status, payload):
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _send_sse(self, content, model):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                chunks = [content[i:i + 24] for i in range(0, len(content), 24)] or [""]
                for piece in chunks:
                    frame = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                             "created": 0, "model": model,
                             "choices": [{"index": 0, "delta": {"content": piece},
                                          "finish_reason": None}]}
                    self.wfile.write(("data: " + json.dumps(frame, ensure_ascii=False)
                                      + "\n\n").encode("utf-8"))
                final = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                         "created": 0, "model": model,
                         "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                self.wfile.write(("data: " + json.dumps(final) + "\n\n").encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    # -- 生命周期 --
    @property
    def port(self) -> int:
        return self._server.server_address[1]

    @property
    def base(self) -> str:
        return "http://127.0.0.1:%d" % self.port

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    # -- 记录与应答 --
    def _record(self, path, body, auth):
        with self._lock:
            self.requests.append({
                "path": path,
                "model": str(body.get("model") or ""),
                "auth": auth,
                "response_format": body.get("response_format"),
                "has_tools": bool(body.get("tools")),
                "stream": bool(body.get("stream")),
                "prompt": " ".join(str(m.get("content") or "")
                                   for m in (body.get("messages") or [])
                                   if isinstance(m, dict)),
            })

    def _answer(self, body):
        model = str(body.get("model") or "")
        prompt = " ".join(str(m.get("content") or "") for m in (body.get("messages") or [])
                          if isinstance(m, dict))
        if model == "mock-401":
            return 401, {"error": {"message": "invalid api key", "type": "invalid_request_error"}}, False
        if model == "mock-schema" and body.get("response_format"):
            return 400, {"error": {"message": "response_format json_schema is not supported",
                                   "type": "invalid_request_error"}}, False
        if model == "mock-garbage":
            return self._ok("抱歉，我无法完成这个请求。", model, body)
        if model in ("mock-scenes", "mock-schema"):
            return self._ok(json.dumps({"scenes": [
                {"idx": 1, "sec": 3, "voiceover": "开场就抓住人", "visual": "深夜的城市街景",
                 "shot_class": "钩子", "clip": "[1]"},
                {"idx": 2, "sec": 3, "voiceover": "第二句往下走", "visual": "桌面上摊开的笔记",
                 "shot_class": "展开", "clip": "[2]"},
            ]}, ensure_ascii=False), model, body)
        if model == "mock-agent":
            ids = re.findall(r'"asset_id":\s*"([^"]+)"', prompt)[:3]
            shots = [{"asset_id": aid, "start": 0.0, "duration": 2.0} for aid in ids]
            return self._ok(json.dumps({"shots": shots, "rationale": "按素材时长均匀铺满目标时长"},
                                       ensure_ascii=False), model, body)
        return self._ok("OK", model, body)

    def _ok(self, content, model, body):
        payload = {
            "id": "chatcmpl-mock", "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 8, "total_tokens": 16},
        }
        return 200, payload, bool(body.get("stream"))


@pytest.fixture()
def mock_provider():
    provider = _MockProvider()
    try:
        yield provider
    finally:
        provider.close()


def _agent_body(imported, out_dir):
    return {
        "schema_version": 1,
        "client_request_id": "agent-" + str(abs(hash(str(out_dir)))),
        "type": "agent_plan",
        "inputs": {"asset_ids": [imported[n]["asset_id"] for n in
                                 ("视频 一.mp4", "视频 二.mp4", "视频 三.mp4")],
                   "reference_asset_id": None, "shot_mapping": []},
        "options": {"width": 540, "height": 960, "fps": 30,
                    "target_duration_seconds": 6, "output_count": 1,
                    "golden_three_seconds": True, "shuffle_shots": True},
        "output_dir": str(out_dir),
    }


# ------------------------------------------------ 1. 本地规则（无密钥）

def test_agent_plan_local_rules_renders(api, imported, tmp_path):
    status, task, _ = api.create(_agent_body(imported, tmp_path / "agent"))
    assert status == 201, task
    snap = api.wait(task["task_id"])
    assert snap["state"] == "succeeded", snap.get("error")
    result = snap["result"]
    assert result["planner"] == "local_rules"
    # 本地规则不是模型产物：必须如实标 fallback，能力三项都未测（null）
    assert result["generated_by"] == "fallback"
    assert result["role"] == "storyboard"
    assert result["capabilities"]["chat"] is None
    assert result["capabilities"]["json"] is None
    assert result["capabilities"]["tools"] is None
    assert result["plans"] and result["plans"][0]["shots"]
    out = Path(result["output_files"][0])
    info = FFmpegRunner().probe(out)
    assert info.is_video and info.duration > 4.0
    # 首镜受黄金三秒约束
    first = result["plans"][0]["shots"][0]
    assert first["duration"] <= 3.01


# ------------------------------------------------ 2. v2 任务链（mock 供应商）

def test_agent_plan_remote_chain_marks_model_provenance(api, imported, tmp_path,
                                                        mock_provider):
    """模型返回 → 规划 → 任务：来源必须标 model，端点必须脱敏、不含密钥。

    这是 **mock 验证**（127.0.0.1 的本地端点），证明链路形状与标注诚实，
    不代表真实供应商推理质量。"""
    status, _body, _ = api.put("/api/v1/settings", {"llm": {
        "base_url": mock_provider.base + "/v1", "api_key": "sk-mock-key",
        "model": "mock-agent", "timeout_seconds": 20}})
    assert status == 200
    status, health, _ = api.get("/api/v1/health")
    planner = health["capabilities"]["agent_plan"]
    assert planner["remote_configured"] is True
    assert planner["role"] == "storyboard"
    # 未探测 → 三项全 null，且明确标注「0 次计费调用」
    assert {k: planner["capabilities"][k] for k in ("chat", "json", "tools")} == {
        "chat": None, "json": None, "tools": None}
    assert planner["capabilities"]["probed"] is False
    assert planner["capabilities"]["billed_calls"] == 0
    assert planner["capabilities"]["evidence"]["chat"]["verified"] is None

    status, task, _ = api.create(_agent_body(imported, tmp_path / "remote"))
    assert status == 201, task
    snap = api.wait(task["task_id"], timeout=180)
    assert snap["state"] == "succeeded", snap.get("error")
    result = snap["result"]
    assert result["planner"] == "remote_llm"
    assert result["generated_by"] == "model"
    assert result["model"] == "mock-agent"
    assert result["role"] == "storyboard"
    # 本地 mock 可能 1 毫秒内返回，duration_ms 允许为 0（真实耗时不虚报）；
    # 整个任务耗时一定是正数。
    assert isinstance(result["duration_ms"], int) and result["duration_ms"] >= 0
    assert result["total_ms"] > 0
    assert result["capabilities"]["chat"] is True
    assert result["capabilities"]["json"] is True
    assert result["capabilities"]["tools"] is None            # 没试过就是 null
    # 证据字段：验证过才 true，via 指出实际代码路径；v2 不发额外探测 → 0 次计费
    env_chat = result["capabilities"]["evidence"]["chat"]
    assert env_chat["verified"] is True and env_chat["via"]
    assert result["capabilities"]["billed_calls"] == 0
    assert "0 次" in result["billing_note"] or "没有额外" in result["billing_note"]
    assert result["plans"][0]["generated_by"] == "model"
    assert result["plans"][0]["shots"], result["plans"][0]
    # 端点脱敏：有地址、无密钥
    assert mock_provider.base in result["endpoint"]
    assert "sk-mock-key" not in result["endpoint"]
    # 真的调到了模型（且用的是 json_object 而不是自造字段）
    assert mock_provider.requests, "模型一次都没被调用"
    assert mock_provider.requests[-1]["auth"] == "Bearer sk-mock-key"
    assert mock_provider.requests[-1]["response_format"] == {"type": "json_object"}
    out = Path(result["output_files"][0])
    assert FFmpegRunner().probe(out).is_video


def test_agent_plan_bad_json_falls_back_with_code(api, imported, tmp_path, mock_provider):
    """模型返回非 JSON：回退本地规则 + 结构化 code，消息不拿异常类名当结论。"""
    status, _body, _ = api.put("/api/v1/settings", {"llm": {
        "base_url": mock_provider.base + "/v1", "api_key": "sk-mock-key",
        "model": "mock-garbage", "timeout_seconds": 20}})
    assert status == 200
    status, task, _ = api.create(_agent_body(imported, tmp_path / "garbage"))
    assert status == 201
    snap = api.wait(task["task_id"], timeout=180)
    assert snap["state"] == "succeeded", snap.get("error")
    result = snap["result"]
    assert result["planner"] == "local_rules"
    assert result["generated_by"] == "fallback"
    assert result["fallback_code"] in ("E_LLM_JSON", "E_LLM_SCHEMA", "E_LLM_EMPTY")
    assert result["fallback_reason"]
    assert result["code"] == result["fallback_code"]
    # chat 真的通了（模型回了话），json 没通过 —— 两项必须分开报
    assert result["capabilities"]["chat"] is True
    assert result["capabilities"]["json"] is None
    for token in ("Error", "Exception", "Traceback"):
        assert token not in result["fallback_reason"], result["fallback_reason"]


def test_agent_plan_remote_failure_falls_back_honestly(api, imported, tmp_path):
    """配置了远程模型但连不上：必须回退本地并写明原因，不能假装远程成功。"""
    status, _body, _ = api.put("/api/v1/settings", {"llm": {
        "base_url": "http://127.0.0.1:1/v1", "api_key": "sk-not-real",
        "model": "deepseek-chat", "timeout_seconds": 5}})
    assert status == 200
    status, health, _ = api.get("/api/v1/health")
    assert health["capabilities"]["agent_plan"]["remote_configured"] is True
    assert "remote_llm" in health["capabilities"]["agent_plan"]["modes"]

    status, task, _ = api.create(_agent_body(imported, tmp_path / "fallback"))
    assert status == 201
    snap = api.wait(task["task_id"], timeout=180)
    assert snap["state"] == "succeeded", snap.get("error")
    assert snap["result"]["planner"] == "local_rules"
    assert snap["result"]["fallback_reason"]
    assert snap["result"]["fallback_code"] == "E_LLM_NET"
    assert snap["result"]["generated_by"] == "fallback"
    events = list(api.events(task["task_id"]))
    assert any("回退本地规则" in (e["message"] or "") for e in events)


def test_endpoint_masking_drops_secrets():
    from jiuri.engine import agent as engine_agent
    masked = engine_agent.mask_endpoint(
        "https://api.example.com/v1/chat/completions?api_key=sk-secret&x=2")
    assert "sk-secret" not in masked
    assert "x=2" in masked
    assert masked.startswith("https://api.example.com/v1/chat/completions")
    assert "api_key=***" in masked          # 占位可读，不被编码成 %2A%2A%2A
    # userinfo 也不能带出去
    assert "user:pass@" not in engine_agent.mask_endpoint(
        "https://user:pass@api.example.com/v1/chat/completions")


# ------------------------------------------------ 3. 原引擎运行时（openai_agents）

def _runtime():
    if not LEGACY_SRC.is_dir():
        pytest.skip("缺少 legacy/app/src（原引擎源码不在本检出里）")
    pytest.importorskip("openai")
    pytest.importorskip("agents")
    if str(LEGACY_SRC) not in sys.path:
        sys.path.insert(0, str(LEGACY_SRC))
    import bch_agent_runtime
    return bch_agent_runtime


def _runtime_cfg(mock_provider, model, profile="测试档案"):
    return {"ai_model": model, "ai_key": "sk-mock-key", "needs_key": True,
            "sdk_base": mock_provider.base + "/v1",
            "url": mock_provider.base + "/v1/chat/completions",
            "ai_timeout": 20, "profile": profile, "role": "storyboard"}


def test_runtime_json_schema_plan_is_model_output(mock_provider, monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-scenes")
    env = runtime.storyboard_structured_ex(
        cfg, "把这段口播拆成分镜", log=lambda *_: None, system="你是分镜师，只输出 JSON。")
    assert env["ok"] is True, env
    assert env["generated_by"] == "model"
    assert env["mode"] == "json_schema"
    assert len(env["scenes"]) == 2
    assert env["role"] == "storyboard"
    assert env["profile"] == "测试档案"
    assert env["model"] == "mock-scenes"
    assert env["duration_ms"] >= 0
    assert mock_provider.base in env["endpoint"]
    assert "sk-mock-key" not in json.dumps(env, ensure_ascii=False)
    # 实测到的能力：对话 + 结构化都通；工具没测过 → null
    assert env["capabilities"]["chat"] is True
    assert env["capabilities"]["json"] is True
    assert env["capabilities"]["tools"] is None
    assert len(mock_provider.requests) == 1
    # 兼容壳仍然只回 scenes（bch_agent.py 依赖这个契约）
    legacy = runtime.storyboard_structured(cfg, "拆镜头", log=lambda *_: None)
    assert legacy and legacy["scenes"]


def test_runtime_degrades_to_prompt_json_when_schema_unsupported(mock_provider,
                                                                 monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-schema")
    env = runtime.storyboard_structured_ex(cfg, "拆镜头", log=lambda *_: None)
    assert env["ok"] is True, env
    assert env["generated_by"] == "model"          # 仍然是模型产出，不是模板
    assert env["mode"] == "prompt_json"
    assert env["scenes"]
    assert env["capabilities"]["json"] is False    # 实测：不支持 json_schema
    assert any(d["code"] == "E_JSON_UNSUPPORTED" for d in env["degradations"])
    assert len(mock_provider.requests) == 2
def test_runtime_bad_json_reports_structured_code(mock_provider, monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-garbage")
    env = runtime.storyboard_structured_ex(cfg, "拆镜头", log=lambda *_: None)
    assert env["ok"] is False
    assert env["generated_by"] == "fallback"
    assert env["scenes"] == []
    assert env["code"] in ("E_PLAN_JSON", "E_PLAN_SCHEMA")
    assert env["message"] and "Error" not in env["message"]
    # 异常类名只能躲在 detail 里，不能当结论
    assert "异常" in env["message"] or "JSON" in env["message"]
    assert runtime.storyboard_structured(cfg, "拆镜头", log=lambda *_: None) is None


def test_runtime_auth_failure_is_diagnosable(mock_provider, monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-401")
    env = runtime.storyboard_structured_ex(cfg, "拆镜头", log=lambda *_: None)
    assert env["ok"] is False and env["generated_by"] == "fallback"
    assert env["code"] == "E_AUTH"
    assert "密钥" in env["message"]


def test_runtime_template_choice_never_calls_model(mock_provider, monkeypatch):
    """用户显式选静态模板：一次模型都不调，如实标 fallback。"""
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-scenes")
    env = runtime.storyboard_structured_ex(cfg, "拆镜头", log=lambda *_: None,
                                           degrade="template")
    assert env["ok"] is False and env["generated_by"] == "fallback"
    assert env["mode"] == "template"
    assert env["code"] == "E_DEGRADED_BY_CHOICE"
    assert mock_provider.requests == []            # 没有产生任何调用


def test_runtime_switch_off_reports_reason(mock_provider, monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: False)
    cfg = _runtime_cfg(mock_provider, "mock-scenes")
    env = runtime.storyboard_structured_ex(cfg, "拆镜头", log=lambda *_: None)
    assert env["ok"] is False and env["code"] == "E_RUNTIME_OFF"
    assert env["generated_by"] == "fallback"
    # 兼容壳在开关关闭时保持 P1 的「零日志、零调用」，不打扰默认用户
    logs: list[str] = []
    assert runtime.storyboard_structured(cfg, "拆镜头", log=logs.append) is None
    assert logs == []
    assert mock_provider.requests == []


def test_capability_probe_reports_three_items_separately(mock_provider, monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    cfg = _runtime_cfg(mock_provider, "mock-agent")
    # prefer_shared=False：直接测本模块的 SDK 探针（不依赖 bch_ai 的演进）
    probed = runtime.capability_probe(cfg, log=lambda *_: None, prefer_shared=False)
    assert probed["probed"] is True
    assert probed["chat"] is True
    assert probed["json"] is True
    assert probed["tools"] is True
    assert probed["probe_calls"] == 3
    assert probed["billed_calls"] == 3
    assert "sk-mock-key" not in probed["endpoint"]
    # 每项都带证据：verified + via（实际代码路径）
    for key in ("chat", "json", "tools"):
        evidence = probed["evidence"][key]
        assert evidence["verified"] is True
        assert "capability_probe" in evidence["via"]
    # 探测确实带上了 tools / response_format，不是靠猜
    assert any(r["has_tools"] for r in mock_provider.requests)
    assert any(r["response_format"] for r in mock_provider.requests)


def test_capability_probe_prefers_shared_bch_ai_probe(mock_provider, monkeypatch):
    """有 bch_ai.probe 时复用它（全项目唯一供应商调用点），不另造第二套口径。"""
    runtime = _runtime()
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    try:
        import bch_ai
    except Exception:                              # pragma: no cover - 环境缺依赖
        pytest.skip("bch_ai 不可导入")
    if not callable(getattr(bch_ai, "probe", None)):
        pytest.skip("bch_ai 还没有 probe（P0-1 未落地）")
    cfg = _runtime_cfg(mock_provider, "mock-agent")
    probed = runtime.capability_probe(cfg, log=lambda *_: None)
    if probed.get("source") != "bch_ai.probe":
        pytest.skip("本次走的是本地兜底探针：%s" % probed.get("errors"))
    assert probed["probed"] is True
    assert set(probed[k] for k in ("chat", "json", "tools")) <= {True, False, None}
    assert probed["chat"] is True
    assert "sk-mock-key" not in json.dumps(probed, ensure_ascii=False)
    assert probed["billed_calls"] == 3
    assert probed["evidence"]["chat"]["via"].startswith("bch_ai.probe")


def test_entry_roles_single_read_point(mock_provider, monkeypatch, tmp_path):
    """三个入口读 storyboard 档案、对话读 chat 档案 —— 只有一个映射表。"""
    runtime = _runtime()
    params = tmp_path / "语音参数.json"
    params.write_text(json.dumps({
        "ai_profiles": {
            "分镜档案": {"provider": "custom", "base_url": mock_provider.base + "/v1",
                         "model": "mock-scenes", "key": "sk-mock-key"},
            "对话档案": {"provider": "custom", "base_url": mock_provider.base + "/v1",
                         "model": "mock-agent", "key": "sk-mock-key"},
        },
        "ai_roles": {"copy": "分镜档案", "titles": "分镜档案", "storyboard": "分镜档案",
                     "chat": "对话档案"},
    }, ensure_ascii=False), encoding="utf-8")
    import bch_ai
    monkeypatch.setattr(bch_ai, "store_path", lambda: params)
    monkeypatch.setattr(runtime, "enabled", lambda: True)

    assert runtime.ENTRY_ROLES["plan"] == "storyboard"
    assert runtime.ENTRY_ROLES["execute"] == "storyboard"
    assert runtime.ENTRY_ROLES["task"] == "storyboard"
    assert runtime.ENTRY_ROLES["chat"] == "chat"
    plan_binding = runtime.role_binding("plan")
    chat_binding = runtime.role_binding("chat")
    assert plan_binding["profile"] == "分镜档案" and plan_binding["resolved"] is True
    assert chat_binding["profile"] == "对话档案"
    assert plan_binding["endpoint"].endswith("/v1/chat/completions")
    assert "sk-mock-key" not in json.dumps(plan_binding, ensure_ascii=False)


# ------------------------------------------------ 4. v2 侧入口契约标注（不依赖原引擎）

_SAVED = {
    "roles": {"storyboard": "分镜档案", "chat": "对话档案", "copy": "分镜档案"},
    "profiles": [
        {"name": "分镜档案", "model": "deepseek-chat", "provider": "deepseek",
         "base_url": "https://api.deepseek.com", "api_path": "/chat/completions",
         "has_key": True, "needs_key": True, "key_masked": "sk-***abcd"},
        {"name": "对话档案", "model": "glm-4-flash", "provider": "glm",
         "base_url": "https://open.bigmodel.cn/api/paas/v4", "api_path": "/chat/completions",
         "has_key": True, "needs_key": True, "key_masked": "***"},
    ],
}


@pytest.mark.parametrize("model,expected_calls,mode", [
    ("mock-scenes", 1, "json_object"),
    ("mock-schema", 2, "prompt_json"),
])
def test_chat_json_compatibility_over_http(mock_provider, model, expected_calls, mode):
    if not LEGACY_SRC.is_dir():
        pytest.skip("缺少 legacy/app/src（原引擎源码不在本检出里）")
    if str(LEGACY_SRC) not in sys.path:
        sys.path.insert(0, str(LEGACY_SRC))
    import bch_ai

    cfg = {"ai_provider": "custom", "provider_name": "local", "ai_model": model,
           "sdk_base": mock_provider.base + "/v1", "ai_key": "sk-mock-key"}
    result = bch_ai.chat(cfg, "Return JSON scenes", json_mode=True, json_fallback=True,
                         return_metadata=True, log=lambda _: None)
    assert json.loads(result["reply"])["scenes"]
    assert result["response_format"] == mode
    assert result["format_fallback"] is (expected_calls == 2)
    assert len(mock_provider.requests) == expected_calls
    assert mock_provider.requests[0]["response_format"] == {"type": "json_object"}
    if expected_calls == 2:
        assert mock_provider.requests[1]["response_format"] is None
        assert mock_provider.requests[1]["prompt"] == mock_provider.requests[0]["prompt"]


def test_entry_binding_maps_three_entries_to_storyboard():
    from jiuri.legacy_agent import ENTRY_ROLES, entry_binding
    assert ENTRY_ROLES["plan"] == ENTRY_ROLES["execute"] == ENTRY_ROLES["task"] == "storyboard"
    assert ENTRY_ROLES["chat"] == "chat"
    plan = entry_binding(_SAVED, "plan")
    execute = entry_binding(_SAVED, "execute")
    task = entry_binding(_SAVED, "task")
    chat = entry_binding(_SAVED, "chat")
    assert plan["role"] == execute["role"] == task["role"] == "storyboard"
    assert plan["profile"] == execute["profile"] == task["profile"] == "分镜档案"
    assert plan["model"] == "deepseek-chat"
    assert plan["endpoint"] == "https://api.deepseek.com/chat/completions"
    assert plan["has_key"] is True and plan["code"] == ""
    assert chat["role"] == "chat" and chat["profile"] == "对话档案"
    assert chat["model"] == "glm-4-flash"
    # 「复用分镜方案」不等于「执行阶段又调了一次模型」
    assert plan["uses_model"] is True and chat["uses_model"] is True
    assert execute["uses_model"] is False and task["uses_model"] is False
    assert "hunjian" in execute["role_note"]
    # 一次读档就能回答「入口 → role → profile 名」，前端不必再问一次角色表
    from jiuri.legacy_agent import role_map
    mapping = role_map(_SAVED)
    assert mapping["plan"] == {"role": "storyboard", "profile": "分镜档案",
                               "model": "deepseek-chat", "uses_model": True,
                               "code": "", "message": ""}
    assert mapping["chat"]["role"] == "chat" and mapping["chat"]["profile"] == "对话档案"
    assert mapping["execute"]["uses_model"] is False
    # 读不到档案时形状恒定（同样的键），只是 profile 为空、带原因
    broken = role_map({}, {"code": "E_ENGINE", "message": "原引擎未就绪"})
    assert set(broken) == {"plan", "execute", "task", "replan", "chat"}
    assert broken["plan"]["profile"] == "" and broken["plan"]["code"] == "E_ENGINE"
    # 只读快照：不返回任何密钥明文/掩码
    assert "sk-***abcd" not in json.dumps(plan, ensure_ascii=False)


def test_entry_binding_reports_missing_profile():
    from jiuri.legacy_agent import entry_binding
    missing = entry_binding({"roles": {}, "profiles": []}, "plan")
    assert missing["code"] == "E_PROFILE" and missing["resolved"] is False
    no_key = entry_binding({"roles": {"storyboard": "空档案"},
                            "profiles": [{"name": "空档案", "model": "m",
                                          "base_url": "https://x.example/v1",
                                          "has_key": False, "needs_key": True}]}, "plan")
    assert no_key["code"] == "E_NO_KEY"


def test_annotate_plan_marks_provenance_from_events():
    from jiuri.legacy_agent import annotate_plan
    plan = {"plan_id": "agent_plan_1", "scenes": [{"idx": 1}],
            "events": [{"kind": "plan_created",
                        "data": {"runtime": "openai-agents 0.22.3"}}]}
    out = annotate_plan(plan, _SAVED)
    assert out["generated_by"] == "model"
    assert out["provenance"]["planner_runtime"] == "openai-agents 0.22.3"
    assert out["entry"]["role"] == "storyboard"
    assert out["entry"]["profile_source"] == "saved-now"
    assert "generated_by" not in plan          # 入参不被改写
    # 旧方案没有来源事件 → unknown，不凭空说是模型产的
    legacy_plan = {"plan_id": "agent_plan_2", "scenes": []}
    assert annotate_plan(legacy_plan, _SAVED)["generated_by"] == "unknown"
    # chat_json 也是模型（只是没有 json_schema 契约），口径要区分开
    chat_json_plan = {"plan_id": "agent_plan_3", "scenes": [],
                      "events": [{"kind": "plan_created", "data": {"runtime": "chat_json"}}]}
    out2 = annotate_plan(chat_json_plan, _SAVED)
    assert out2["generated_by"] == "model" and out2["provenance"]["plan_mode"] == "prompt_json"
    # 读不到已保存档案时如实报错，不假装解析成功
    broken = annotate_plan({"plan_id": "p"}, None, {"code": "E_ENGINE", "message": "原引擎未就绪"})
    assert broken["entry"]["code"] == "E_ENGINE"


def test_annotate_task_reads_task_own_planner_profile():
    from jiuri.legacy_agent import annotate_task
    model_task = {"task_id": "t1", "request": {"planner_profile": "分镜档案"},
                  "execution": {"mode": "deepagents", "reason": ""}}
    out = annotate_task(model_task)
    assert out["generated_by"] == "model"
    assert out["entry"]["role"] == "storyboard"
    assert out["entry"]["profile"] == "分镜档案"
    assert out["entry"]["source"] == "task.request"
    local_task = {"task_id": "t2", "request": {},
                  "execution": {"mode": "local_rules", "reason": "未配置模型"}}
    out2 = annotate_task(local_task)
    assert out2["generated_by"] == "fallback"
    assert out2["entry"]["profile"] == ""
    assert out2["entry"]["code"] == "E_NO_PLANNER_PROFILE"
    unknown = annotate_task({"task_id": "t3"})
    assert unknown["generated_by"] == "unknown"


def test_runtime_entries_route_survives_engine_down(api):
    """原引擎没起时：入口契约如实报 E_ENGINE，不许假装解析到档案。"""
    status, body, _ = api.get("/api/v1/agent/runtime/entries")
    assert status == 200, body
    assert body["role_map"]["plan"]["role"] == "storyboard"
    assert body["role_map"]["chat"]["role"] == "chat"
    assert body["entries"]["execute"]["role"] == "storyboard"
    assert body["entries"]["execute"]["uses_model"] is False
    assert body["entries"]["plan"]["uses_model"] is True
    assert body["entries"]["chat"]["role_note"]
    # 读不到档案时形状恒定，不出现「有时是字符串有时是对象」的分支
    assert body["role_map"]["plan"]["role"] == "storyboard"
    assert body["role_map"]["plan"]["code"] == "E_ENGINE"
    assert body["code"] == "E_ENGINE"
    assert body["entries"]["plan"]["code"] == "E_ENGINE"


def test_runtime_capabilities_route_nulls_until_probed(api):
    status, body, _ = api.get("/api/v1/agent/runtime/capabilities?entry=plan")
    assert status == 200, body
    assert {k: body["capabilities"][k] for k in ("chat", "json", "tools")} == {
        "chat": None, "json": None, "tools": None}
    assert body["capabilities"]["probed"] is False
    # probe 默认 false：一次计费调用都不许发生，并要在返回体里说清楚
    assert body["billed_calls"] == 0
    assert "0 次" in body["billing_note"] or "没有" in body["billing_note"]
    assert body["role"] == "storyboard"
    assert body["role_map"]["plan"]["role"] == "storyboard"
    assert body["role_map"]["chat"]["role"] == "chat"
    # probe=true 也要能优雅失败（原引擎没起 / 还没有 /api/ai/probe）
    status, probed, _ = api.get("/api/v1/agent/runtime/capabilities?probe=true")
    assert status == 200, probed
    assert probed["probed"] is False
    assert probed["billed_calls"] == 0
    assert probed["code"] in ("E_ENGINE", "E_PROBE_ROUTE")


def test_store_isolation_keeps_real_appdata_untouched(isolate_store):
    """测试进程的档案目录必须落在 tmp：绝不读写用户的 %APPDATA% 真档案。"""
    if not LEGACY_SRC.is_dir():
        pytest.skip("缺少 legacy/app/src（原引擎源码不在本检出里）")
    if str(LEGACY_SRC) not in sys.path:
        sys.path.insert(0, str(LEGACY_SRC))
    pytest.importorskip("openai")
    import bch_ai
    store_file = Path(bch_ai.store_path()).resolve()
    safe_root = isolate_store.resolve()
    assert str(store_file).lower().startswith(str(safe_root).lower()), store_file
    assert "批量剪辑助手" not in str(store_file)
    assert not store_file.exists()          # 只解析路径，没有创建/读取真档案
    from jiuri import paths
    assert str(paths.user_data_dir().resolve()).lower().startswith(str(safe_root).lower())

