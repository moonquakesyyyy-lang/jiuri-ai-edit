# -*- coding: utf-8 -*-
"""`models_api` 档案保存语义与连通测试语义（契约 §8）。

不 mock 业务代码：只把 `LegacyGateway.request` 换成一个内存版原引擎，
路由函数、角色收敛、表单优先级、明文密钥不外泄都走真实实现；
最后一条用例把 `/api/ai/probe` 直接接到真实的 `bch_ai.probe()` + 本地假供应商，
用来钉死 v2 ↔ 原引擎的字段 ABI。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "legacy" / "app" / "src", ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from jiuri import models_api  # noqa: E402
from jiuri.legacy_api import LegacyGateway  # noqa: E402


# ------------------------------------------------ 内存版原引擎

@pytest.fixture(autouse=True)
def _isolate_store(monkeypatch, tmp_path):
    """绝不读写真实用户配置（生产文件里有真密钥与真角色映射）。"""
    import bch_ai

    monkeypatch.setattr(bch_ai, "store_path", lambda: tmp_path / "语音参数.json")


class FakeEngine:
    """只实现 models_api 用到的两条接口：/api/settings/ai（GET/PUT）、/api/ai/probe。

    密钥语义照原引擎：PUT 里 `key == "***"` 表示「保留旧密钥」，GET 只回 `has_key`
    与掩码，绝不回明文。
    """

    def __init__(self, profiles=None, roles=None):
        self.profiles = [dict(p) for p in (profiles or [])]
        self.roles = dict(roles or {})
        self.secrets = {p["name"]: ("sk-stored" if p.get("has_key") else "")
                        for p in self.profiles}
        self.puts: list[dict] = []
        self.probe_payloads: list[dict] = []
        self.probe_result: dict | None = None
        self.probe_fn = None

    def _view(self) -> list[dict]:
        out = []
        for prof in self.profiles:
            item = dict(prof)
            has_key = bool(self.secrets.get(item["name"]))
            item["has_key"] = has_key
            item["key_masked"] = "***" if has_key else ""
            out.append(item)
        return out

    # LegacyGateway.info() 需要的形状
    def info(self) -> dict:
        return {"ready": True, "baseUrl": "http://127.0.0.1:9", "token": "engine-token"}

    @property
    def token(self) -> str:
        return "engine-token"


def _fake_request(self, path, method="GET", body=None, timeout=30, query=None):
    engine: FakeEngine = self.ctx.legacy
    if path == "/api/settings/ai":
        if method == "GET":
            return copy.deepcopy({"profiles": engine._view(), "roles": engine.roles,
                                  "role_labels": {}})
        incoming = [dict(p) for p in (body or {}).get("profiles") or []]
        for prof in incoming:
            name = prof.pop("name")
            key = prof.pop("key", "***")
            if key != "***":
                engine.secrets[name] = key
            engine.secrets.setdefault(name, "")
            prof["name"] = name
        engine.profiles = incoming
        engine.roles = dict((body or {}).get("roles") or {})
        engine.puts.append(copy.deepcopy(body))
        return {"ok": True}
    if path == "/api/ai/probe":
        engine.probe_payloads.append(dict(body or {}))
        if engine.probe_fn is not None:
            return engine.probe_fn(dict(body or {}))
        if engine.probe_result is not None:
            return copy.deepcopy(engine.probe_result)
        return {"ok": True, "code": "ok", "message": "模型回复正常", "http_status": 200,
                "request_url": "http://stub/v1/chat/completions",
                "resolved_base_url": "http://stub/v1", "content_type": "application/json",
                "request_id": "req_stub", "latency_ms": 12, "model": "m", "profile": "",
                "reply": "OK", "attempts": [], "capabilities": {"chat": True, "json": None,
                                                                "tools": None}}
    raise AssertionError("unexpected legacy path: %s %s" % (method, path))


def _endpoints(monkeypatch, engine: FakeEngine | None) -> dict:
    monkeypatch.setattr(LegacyGateway, "request", _fake_request)
    ctx = SimpleNamespace(legacy=engine)
    router = models_api.create_models_router(ctx)
    return {route.path: route.endpoint for route in router.routes}


def _save(ep, payload):
    return ep["/api/v1/models/save"](payload=payload)


def _test(ep, payload):
    return ep["/api/v1/models/test"](payload=payload)


def _profile(name: str, base: str = "http://old.example.com/v1", key: str = "",
             model: str = "old-model") -> dict:
    return {"name": name, "provider": "custom", "base_url": base, "model": model,
            "api_path": "/chat/completions", "has_key": bool(key), "needs_key": True,
            "key_masked": "***" if key else ""}


# ------------------------------------------------ 同名新建 / 覆盖

def test_save_duplicate_name_without_overwrite_is_409(monkeypatch):
    engine = FakeEngine([_profile("甲")], {"storyboard": "甲", "chat": "甲"})
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _save(ep, {"name": "甲", "base_url": "https://new.example.com/v1"})
    assert exc.value.status_code == 409
    assert "已存在" in str(exc.value.detail)
    assert engine.puts == []          # 没有静默覆盖


def test_save_duplicate_name_with_overwrite_updates_in_place(monkeypatch):
    engine = FakeEngine([_profile("甲"), _profile("乙")],
                        {"storyboard": "甲", "chat": "甲", "copy": "乙"})
    ep = _endpoints(monkeypatch, engine)
    body = _save(ep, {"name": "甲", "base_url": "https://new.example.com/v1",
                      "overwrite": True})
    assert body["saved"] == "甲"
    names = [p["name"] for p in engine.profiles]
    assert names == ["甲", "乙"]
    saved = next(p for p in engine.profiles if p["name"] == "甲")
    assert saved["base_url"] == "https://new.example.com/v1"
    # 旧密码不回传：PUT 里必须是掩码
    assert all(p["key"] == "***" for p in engine.puts[-1]["profiles"])


# ------------------------------------------------ 角色映射

def test_activate_switches_every_plan_role_but_not_image(monkeypatch):
    """出方案要 copy/titles/storyboard（原引擎 _agent_precheck），执行要 hunjian/analyze。
    以前只切 storyboard/chat，导致「选好模型仍报未配置 AI Key」。"""
    engine = FakeEngine([_profile("甲")],
                        {"copy": "甲", "titles": "甲", "storyboard": "甲", "chat": "甲",
                         "image": "甲", "analyze": "甲", "hunjian": "甲"})
    ep = _endpoints(monkeypatch, engine)
    _save(ep, {"name": "乙", "base_url": "https://b.example.com/v1"})
    roles = engine.roles
    for key in ("copy", "titles", "storyboard", "chat", "analyze", "hunjian"):
        assert roles[key] == "乙", (key, roles)
    assert roles["image"] == "甲"


def _activate(ep, payload):
    return ep["/api/v1/models/activate"](payload=payload)


def test_activate_endpoint_switches_existing_profile_without_409(monkeypatch):
    engine = FakeEngine([_profile("默认", key="sk-a"), _profile("dsh", key="sk-b")],
                        {k: "默认" for k in models_api._ROLE_KEYS})
    ep = _endpoints(monkeypatch, engine)
    body = _activate(ep, {"name": "dsh"})
    assert body["activated"] == "dsh" and body["active"] == "dsh"
    assert engine.roles["hunjian"] == "dsh" and engine.roles["image"] == "默认"
    # 只改角色，不碰档案内容；密钥一律掩码
    assert all(p["key"] == "***" for p in engine.puts[-1]["profiles"])
    assert [p["base_url"] for p in engine.profiles] == ["http://old.example.com/v1"] * 2
    # 来回切
    _activate(ep, {"name": "默认"})
    assert engine.roles["storyboard"] == "默认"


def test_activate_endpoint_unknown_profile_is_404(monkeypatch):
    engine = FakeEngine([_profile("甲")], {"storyboard": "甲"})
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _activate(ep, {"name": "乙"})
    assert exc.value.status_code == 404
    assert engine.puts == []


def test_activate_endpoint_roles_all_and_subset(monkeypatch):
    engine = FakeEngine([_profile("甲"), _profile("乙")], {k: "甲" for k in models_api._ROLE_KEYS})
    ep = _endpoints(monkeypatch, engine)
    _activate(ep, {"name": "乙", "roles": ["copy"]})
    assert engine.roles["copy"] == "乙" and engine.roles["storyboard"] == "甲"
    _activate(ep, {"name": "乙", "roles_all": True})
    assert set(engine.roles.values()) == {"乙"}


def test_agent_status_checks_every_plan_role(monkeypatch):
    """门禁和原引擎一致：分镜有密钥、但剪辑参数决策还指向没密钥的「默认」，必须拦下并说清楚。"""
    engine = FakeEngine([_profile("默认", key=""), _profile("dsh", key="sk-b")],
                        {"copy": "dsh", "titles": "dsh", "storyboard": "dsh", "chat": "dsh",
                         "analyze": "dsh", "hunjian": "默认"})
    monkeypatch.setattr(LegacyGateway, "request", _fake_request)
    gateway = LegacyGateway(SimpleNamespace(legacy=engine))
    monkeypatch.setattr(LegacyGateway, "info", lambda self: {"ready": True})
    status = gateway.agent_status()
    assert status["configured"] is False
    assert [m["role"] for m in status["missing_roles"]] == ["hunjian"]
    assert "剪辑参数决策" in status["reason"] and "默认" in status["reason"]
    engine.roles["hunjian"] = "dsh"
    assert gateway.agent_status()["configured"] is True


def test_explicit_roles_are_applied_item_by_item(monkeypatch):
    engine = FakeEngine([_profile("甲")],
                        {"copy": "甲", "titles": "甲", "storyboard": "甲", "chat": "甲"})
    ep = _endpoints(monkeypatch, engine)
    _save(ep, {"name": "乙", "base_url": "https://b.example.com/v1",
               "roles": {"copy": "乙", "chat": "乙"}})
    assert engine.roles["copy"] == "乙"
    assert engine.roles["chat"] == "乙"
    assert engine.roles["titles"] == "甲"


def test_roles_all_overwrites_every_role(monkeypatch):
    engine = FakeEngine([_profile("甲")],
                        {"copy": "甲", "titles": "甲", "storyboard": "甲", "chat": "甲",
                         "image": "甲", "analyze": "甲", "hunjian": "甲"})
    ep = _endpoints(monkeypatch, engine)
    _save(ep, {"name": "乙", "base_url": "https://b.example.com/v1", "roles_all": True})
    assert set(engine.roles.values()) == {"乙"}
    assert set(engine.roles) == set(models_api._ROLE_KEYS)


def test_activate_keeps_image_role_on_its_own_profile(monkeypatch):
    """生产线活样本：image 指向「生图」，activate 新档案后 image 必须还在「生图」。"""
    engine = FakeEngine(
        [{"name": "gpt-5.6（文字）", "provider": "openai",
          "base_url": "https://x.ailzd.com/v1", "api_path": "", "model": "gpt-5.6-sol",
          "has_key": True, "needs_key": True},
         {"name": "生图", "provider": "custom", "base_url": "https://new.youyangai.top/v1",
          "api_path": "", "model": "gpt-image-2", "has_key": True, "needs_key": True}],
        {"copy": "gpt-5.6（文字）", "titles": "gpt-5.6（文字）",
         "storyboard": "gpt-5.6（文字）", "chat": "gpt-5.6（文字）",
         "analyze": "gpt-5.6（文字）", "hunjian": "gpt-5.6（文字）", "image": "生图"})
    ep = _endpoints(monkeypatch, engine)
    _save(ep, {"name": "新档案", "base_url": "https://x.ailzd.com/v1"})
    assert engine.roles["image"] == "生图"
    assert engine.roles["storyboard"] == "新档案" and engine.roles["chat"] == "新档案"
    assert engine.roles["copy"] == "新档案" and engine.roles["hunjian"] == "新档案"


def test_roles_pointing_to_unknown_profile_is_rejected(monkeypatch):
    engine = FakeEngine([_profile("甲")], {"storyboard": "甲", "chat": "甲"})
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _save(ep, {"name": "乙", "base_url": "https://b.example.com/v1",
                   "roles": {"copy": "根本没有这条"}})
    assert exc.value.status_code == 400
    assert engine.puts == []


def test_save_keeps_has_key_semantics(monkeypatch):
    """回写契约：PUT 里必须是 `key="***"`（原引擎见 *** 才沿用已存密钥）。

    断言落在**请求体**上，而不是我自己假引擎的实现细节：`***` 被当成新密钥写回去，
    用户下一次测试就会拿一个 3 个星号的密钥去打供应商。
    """
    engine = FakeEngine([_profile("甲", key="sk-real")], {"storyboard": "甲", "chat": "甲"})
    ep = _endpoints(monkeypatch, engine)
    body = _save(ep, {"name": "甲", "overwrite": True, "model": "new-model"})
    sent = engine.puts[-1]["profiles"]
    assert [p["key"] for p in sent] == ["***"]
    assert sent[0]["model"] == "new-model"
    # 快照仍是「已配置」，且明文密钥没回前端
    prof = next(p for p in body["profiles"] if p["name"] == "甲")
    assert prof["has_key"] is True
    assert prof["key_masked"] == "***"
    assert "sk-real" not in json.dumps(body)


# ------------------------------------------------ /models/test 语义（契约 §8）

def test_test_unknown_profile_falls_back_to_local_key_for_same_endpoint(monkeypatch):
    """界面传来的档案名在原引擎里不存在时，用本地已存的对话密钥测同一地址。"""
    engine = FakeEngine([_profile("甲", base="http://stored.example.com/v1", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    monkeypatch.setattr(LegacyGateway, "local_llm",
                        lambda self: {"base_url": "https://cn.aiapi.bot/v1", "api_key": "sk-local"})
    out = _test(ep, {"base_url": "https://cn.aiapi.bot/v1",
                     "model": "deepseek-v4.1-flash"})
    payload = engine.probe_payloads[-1]
    assert payload["api_key"] == "sk-local"
    assert payload["base_url"] == "https://cn.aiapi.bot/v1"
    assert "profile" not in payload
    assert out["probed"] is True


def test_test_prefers_form_values_even_without_existing_profile(monkeypatch):
    """编辑/新建未保存的配置也要能测：表单值优先，不被旧档案或空密钥挡住。"""
    engine = FakeEngine([_profile("甲", base="http://stored.example.com/v1", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    out = _test(ep, {"name": "全新档案", "base_url": "http://form.example.com/v1",
                     "model": "form-model", "api_key": "sk-form"})
    payload = engine.probe_payloads[-1]
    assert payload["base_url"] == "http://form.example.com/v1"
    assert payload["model"] == "form-model"
    assert payload["api_key"] == "sk-form"
    assert "profile" not in payload          # 档案不存在，不能传给原引擎
    assert out["ok"] is True and out["tested"] is True and out["probed"] is True


def test_test_with_blank_key_borrows_profile_key_but_uses_form_base(monkeypatch):
    """留空密钥 + 改了地址：地址用表单值，密钥用档案已存的（绝不再测旧地址）。"""
    engine = FakeEngine([_profile("甲", base="http://stored.example.com/v1", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    _test(ep, {"name": "甲", "base_url": "http://form.example.com/v1"})
    payload = engine.probe_payloads[-1]
    assert payload["base_url"] == "http://form.example.com/v1"
    assert payload["profile"] == "甲"
    assert "api_key" not in payload          # 让原引擎去档案里取密钥


def test_test_ignores_masked_key(monkeypatch):
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    _test(ep, {"name": "甲", "api_key": "***"})
    payload = engine.probe_payloads[-1]
    assert "api_key" not in payload


def test_test_missing_profile_is_404(monkeypatch):
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _test(ep, {"name": "不存在"})
    assert exc.value.status_code == 404
    assert engine.probe_payloads == []


def test_test_profile_without_key_is_400(monkeypatch):
    engine = FakeEngine([_profile("甲", key="")])
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _test(ep, {"name": "甲"})
    assert exc.value.status_code == 400
    assert "E_NO_KEY" in str(exc.value.detail)
    assert engine.probe_payloads == []


def test_test_without_base_or_profile_is_400(monkeypatch):
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    with pytest.raises(HTTPException) as exc:
        _test(ep, {})
    assert exc.value.status_code == 400
    assert engine.probe_payloads == []


def test_test_passes_resolve_flags_through(monkeypatch):
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    _test(ep, {"name": "甲", "api_path": "/v1/chat/completions",
               "resolve_path": False, "probe_capabilities": True,
               "timeout_seconds": 7})
    payload = engine.probe_payloads[-1]
    assert payload["api_path"] == "/v1/chat/completions"
    assert payload["resolve_path"] is False
    assert payload["probe_capabilities"] is True
    assert payload["timeout_seconds"] == 7


def test_test_response_carries_diagnostic_fields(monkeypatch):
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    engine.probe_result = {
        "ok": False, "code": "E_NON_JSON", "message": "服务返回网页而非 API JSON（HTTP 200）",
        "http_status": 200, "request_url": "http://x/chat/completions",
        "resolved_base_url": "http://x", "content_type": "text/html",
        "request_id": "req_x", "latency_ms": 88, "model": "old-model", "profile": "甲",
        "reply": "", "attempts": [{"url": "http://x/chat/completions", "http_status": 200,
                                   "content_type": "text/html", "verdict": "html"}],
        "capabilities": {"chat": None, "json": None, "tools": None},
    }
    out = _test(ep, {"name": "甲"})
    assert out["ok"] is False and out["tested"] is False and out["probed"] is True
    assert out["code"] == "E_NON_JSON"
    assert "网页" in out["message"]
    assert out["resolved_base_url"] == "http://x"
    assert out["attempts"][0]["verdict"] == "html"
    assert out["content_type"] == "text/html"


def test_test_echoes_the_timeout_actually_used(monkeypatch):
    """用户填 2 秒、实际等 5 秒时，接口必须把 5 回出来。"""
    engine = FakeEngine([_profile("甲", key="sk-old")])
    ep = _endpoints(monkeypatch, engine)
    out = _test(ep, {"name": "甲", "timeout_seconds": 2})
    assert engine.probe_payloads[-1]["timeout_seconds"] == 5
    assert out["timeout_seconds"] == 5


def test_test_engine_down_reports_E_ENGINE(monkeypatch):
    ep = _endpoints(monkeypatch, None)       # 原引擎没起来
    out = _test(ep, {"name": "甲", "base_url": "http://x/v1"})
    assert out["ok"] is False and out["tested"] is False
    assert out["code"] == "E_ENGINE"


# ------------------------------------------------ 端到端：v2 ↔ 原引擎字段 ABI

def test_form_first_round_trip_through_real_probe(monkeypatch, tmp_path):
    """把假引擎的 `/api/ai/probe` 接到真实 `bch_ai.probe()`，验证字段名对得上。

    档案走**真实读取路径**：`store_path` 指向临时 JSON，用 `bch_ai.save_params()` 写进去，
    让真实的 `load_params` / `resolve_cfg` 去读——生产的
    `%APPDATA%\\批量剪辑助手\\语音参数.json` 里有真密钥和真角色映射，一行都不碰。
    """
    from mock_openai_server import start_mock
    import bch_ai

    store = tmp_path / "语音参数.json"
    monkeypatch.setattr(bch_ai, "store_path", lambda: store)
    bch_ai.save_params({
        "ai_profiles": {"甲": {"provider": "custom",
                              "base_url": "http://stored.example.com/v1",
                              "api_path": "", "model": "old-model", "key": "sk-old"}},
        "ai_roles": {"storyboard": "甲", "chat": "甲"},
    })
    assert bch_ai.load_params()["ai_profiles"]["甲"]["key"] == "sk-old"   # 真读回来了

    server, port = start_mock({"mode": "ok_v1", "quiet": True})
    mock_base = "http://127.0.0.1:%d" % port
    try:
        engine = FakeEngine([_profile("甲", base="http://stored.example.com/v1", key="sk-old")])

        def _bridge(payload: dict) -> dict:
            # 与 legacy/app/src/web_server.py 的 /api/ai/probe 同一套 ABI
            override = {"ai_base_url": str(payload.get("base_url") or ""),
                        "ai_api_path": str(payload.get("api_path") or ""),
                        "ai_model": str(payload.get("model") or ""),
                        "ai_key": str(payload.get("api_key") or "")}
            override = {k: v for k, v in override.items() if v}
            return bch_ai.probe(override, profile=payload.get("profile") or None,
                                prompt=payload.get("prompt") or "Reply only OK",
                                timeout=int(payload.get("timeout_seconds") or 30),
                                resolve_path=bool(payload.get("resolve_path", True)),
                                probe_capabilities=bool(payload.get("probe_capabilities")))

        engine.probe_fn = _bridge
        ep = _endpoints(monkeypatch, engine)
        out = _test(ep, {"name": "甲", "base_url": mock_base, "model": "mock-model"})

        assert out["ok"] is True, out
        assert out["tested"] is True
        assert out["code"] == "ok"
        assert out["resolved_base_url"] == mock_base + "/v1"
        assert out["request_url"] == mock_base + "/v1/chat/completions"
        assert [a["http_status"] for a in out["attempts"]] == [404, 200]
        assert out["capabilities"]["chat"] is True
        # 用的是档案里的密钥（表单没填），且密钥不出现在响应体里
        assert server.state.paths_with_auth()
        assert "sk-old" not in json.dumps(out)
    finally:
        server.stop()
