"""P4 费用预估与付费能力状态的契约测试。

口径（施工任务书 P4 + Lead 指定）：
- 当前路线全本地渲染，预估**必须为 0**，`billable=false`；
- 没有接入任何付费生成模型 → `providers()` 如实回 `enabled=false` + 空列表 + 明确 reason；
- 响应里不得出现密钥或绝对路径；
- 两个路由只读、不联网。
"""
from __future__ import annotations

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jiuri import hypit_cost
from jiuri.legacy_hypit import create_hypit_router


class _FakeCtx:
    """路由构造只需要 ctx 占位；这两个路由根本不碰网关。"""

    legacy = None


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_hypit_router(_FakeCtx()))
    return TestClient(app)


# ---------------------------------------------------------------- estimate()
def test_estimate_structure_and_zero_total() -> None:
    # 形状跟真实调用点一致：`legacy_hypit` 的 /hypit/cost 只传 {"template_id": ...}
    data = hypit_cost.estimate({"template_id": "ranking"})
    assert data["currency"] == "CNY"
    assert data["total"] == 0.0
    assert data["billable"] is False
    assert data["paid_providers"] == []
    assert data["template_id"] == "ranking"
    assert "本地渲染" in data["note"]
    assert data["breakdown"], "费用必须逐项摊开，不能只给一个总数"
    for item in data["breakdown"]:
        assert set(item) == {"item", "cost", "kind"}
        assert item["cost"] == 0.0
        assert item["kind"] == "local"
        assert item["item"]


def test_estimate_defaults_to_koubo_for_unknown_or_missing_template() -> None:
    assert hypit_cost.estimate()["template_id"] == "koubo"
    assert hypit_cost.estimate({})["template_id"] == "koubo"
    assert hypit_cost.estimate({"template_id": "not-a-template"})["template_id"] == "koubo"


def test_estimate_covers_all_three_templates() -> None:
    for template in hypit_cost.TEMPLATES:
        data = hypit_cost.estimate({"template_id": template})
        assert data["template_id"] == template
        assert data["total"] == 0.0


def test_estimate_sum_equals_total() -> None:
    data = hypit_cost.estimate()
    assert sum(item["cost"] for item in data["breakdown"]) == data["total"]


# ---------------------------------------------------------------- providers()
def test_providers_reports_no_paid_capability() -> None:
    data = hypit_cost.providers()
    assert data["enabled"] is False
    assert data["configured"] is False
    assert data["items"] == []
    assert "本地" in data["reason"]
    assert "凭据" in data["reason"]


def test_providers_never_invents_entries() -> None:
    # 没接入就是空列表；编一个假 Provider 比空列表更糟。
    assert hypit_cost.providers()["items"] == []


# ---------------------------------------------------------------- 路由
def test_cost_estimate_route(client) -> None:
    response = client.get("/api/v1/hypit/cost/estimate")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 0.0
    assert body["billable"] is False
    assert body["template_id"] == "koubo"


def test_cost_estimate_route_echoes_template(client) -> None:
    body = client.get("/api/v1/hypit/cost/estimate?template_id=street").json()
    assert body["template_id"] == "street"
    assert body["total"] == 0.0


def test_cost_estimate_route_rejects_unknown_template(client) -> None:
    response = client.get("/api/v1/hypit/cost/estimate?template_id=bogus")
    assert response.status_code == 400 or response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "E_VALIDATION"


def test_providers_route(client) -> None:
    response = client.get("/api/v1/hypit/providers")
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["items"] == []


# ---------------------------------------------------------------- 红线
_ABS_PATH = re.compile(r"[A-Za-z]:\\\\|[A-Za-z]:\\")


@pytest.mark.parametrize("path", ["/api/v1/hypit/cost/estimate",
                                  "/api/v1/hypit/providers"])
def test_responses_contain_no_paths_or_secrets(client, path: str) -> None:
    text = json.dumps(client.get(path).json(), ensure_ascii=False)
    assert not _ABS_PATH.search(text), text
    lowered = text.lower()
    for forbidden in ("api_key", "apikey", "secret", "token", "password",
                      "credential", "sk-"):
        assert forbidden not in lowered, forbidden
    # 不应该出现任何「路径」字段名
    for key in ("path", "root", "dir", "executable"):
        assert f'"{key}"' not in text, key
