"""存储乐观并发契约测试。

原引擎的 `store_get` 只回 `{store,name,value}`，不带版本号；冲突时以 409 + 扁平 body
（`conflict/current_revision/server_value`）返回。适配层必须：
1. 用历史栈顶 `v` 还原 revision（与原引擎 `store_put` 的比对口径一致）；
2. 把 409 还原成声明契约里的 200 结构化冲突，而不是拍平成错误文案。

不依赖原引擎进程：只打桩 `LegacyGateway.request`。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jiuri.legacy_api import LegacyAPIError, LegacyGateway
from jiuri.legacy_modules import create_modules_router


class _FakeCtx:
    """路由构造只需要 ctx 占位；网关在真正发请求时才读 ctx.legacy。"""

    legacy = None


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_modules_router(_FakeCtx()))
    return TestClient(app)


def test_store_get_derives_revision_from_history_top(client, monkeypatch) -> None:
    def fake_request(self, path, method="GET", body=None, timeout=30, query=None):
        if path.endswith("/history"):
            # 故意乱序：栈顶是最大版本号，不是列表末位
            return {"versions": [{"v": 3}, {"v": 7}, {"v": 5}]}
        return {"store": "项目", "name": "a", "value": {"x": 1}}

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    res = client.get("/api/v1/stores/项目/a")
    assert res.status_code == 200
    body = res.json()
    assert body["revision"] == 7
    assert body["versioned"] is True
    assert body["value"] == {"x": 1}


def test_store_get_keeps_none_when_store_has_no_history(client, monkeypatch) -> None:
    def fake_request(self, path, method="GET", body=None, timeout=30, query=None):
        if path.endswith("/history"):
            raise LegacyAPIError(404, "存储不存在")
        return {"store": "语音参数", "name": "keys", "value": {"a": "***"}}

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    body = client.get("/api/v1/stores/语音参数/keys").json()
    assert body["revision"] is None
    assert body["versioned"] is False


def test_store_put_translates_409_into_structured_conflict(client, monkeypatch) -> None:
    def fake_request(self, path, method="GET", body=None, timeout=30, query=None):
        raise LegacyAPIError(
            409,
            "conflict",
            payload={
                "ok": False,
                "conflict": True,
                "current_revision": 9,
                "server_value": {"x": 2},
            },
        )

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    res = client.put(
        "/api/v1/stores/项目/a",
        json={"value": {"x": 1}, "expected_revision": 4},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["conflict"] is True
    assert body["current_revision"] == 9
    assert body["server_value"] == {"x": 2}
    assert body["ok"] is False


def test_store_put_reraises_409_without_conflict_flag(client, monkeypatch) -> None:
    def fake_request(self, path, method="GET", body=None, timeout=30, query=None):
        raise LegacyAPIError(409, "其他冲突", payload={"detail": "别的东西"})

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    with pytest.raises(LegacyAPIError):
        client.put("/api/v1/stores/项目/a", json={"value": {"x": 1}})


def test_store_put_passes_expected_revision_upstream(client, monkeypatch) -> None:
    seen: dict = {}

    def fake_request(self, path, method="GET", body=None, timeout=30, query=None):
        seen["method"] = method
        seen["body"] = body
        return {"ok": True, "versioned": True, "version": 5}

    monkeypatch.setattr(LegacyGateway, "request", fake_request)
    body = client.put(
        "/api/v1/stores/项目/a",
        json={"value": {"x": 1}, "expected_revision": 4},
    ).json()
    assert seen["method"] == "PUT"
    assert seen["body"] == {"value": {"x": 1}, "expected_revision": 4}
    assert body["version"] == 5
    assert body["conflict"] is False


# --------------------------------------------------------------------------
# 网关 URL 编码：原引擎的存储名是中文，urllib 只吃 ASCII URL
# --------------------------------------------------------------------------

class _StubLegacy:
    token = "stub-token"

    @staticmethod
    def info() -> dict:
        return {"ready": True, "baseUrl": "http://127.0.0.1:9", "sourceVersion": "stub"}


class _StubCtx:
    legacy = _StubLegacy()


class _FakeResponse:
    def read(self) -> bytes:
        return b'{"ok": true}'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture_url(monkeypatch) -> dict:
    captured: dict = {}

    def fake_urlopen(req, timeout=30):
        captured["url"] = req.full_url
        return _FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return captured


def test_request_percent_encodes_non_ascii_path(monkeypatch) -> None:
    captured = _capture_url(monkeypatch)
    LegacyGateway(_StubCtx()).request("/api/stores/混剪项目/条目")
    url = captured["url"]
    url.encode("ascii")  # 不抛异常即证明已是 ASCII URL
    assert "%E6%B7%B7%E5%89%AA%E9%A1%B9%E7%9B%AE" in url


def test_request_does_not_double_encode_existing_escapes(monkeypatch) -> None:
    captured = _capture_url(monkeypatch)
    LegacyGateway(_StubCtx()).request("/api/jobs/abc%2Fdef")
    url = captured["url"]
    assert "%2F" in url
    assert "%252F" not in url


def test_request_keeps_ascii_path_untouched(monkeypatch) -> None:
    captured = _capture_url(monkeypatch)
    LegacyGateway(_StubCtx()).request("/api/modules/split")
    assert captured["url"].endswith("/api/modules/split")

