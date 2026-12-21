# -*- coding: utf-8 -*-
"""Hypit 适配层：参数必须真实透传，缺参/多参在 v2 就拒绝（不丢任务上下文）。

本机没有 Hypit 运行时也能测的部分：字段白名单、必填校验、缺上下文时的结构化失败。
真机链路（preflight→approve→submit）需要真实工程 + 1.7GB 运行时，见证据里的 BLOCKED 记录。
"""
from __future__ import annotations

import pytest


def test_preflight_requires_business_context(api):
    status, body, _ = api.post("/api/v1/hypit/execution/preflight", {})
    assert status == 400, body
    assert body["detail"]["code"] == "E_HYPIT_PARAM_REQUIRED", body

    status, body, _ = api.post("/api/v1/hypit/execution/preflight", {"task_id": "task_x"})
    assert status == 400, body
    assert "draft_ref" in body["detail"]["message"], body


def test_extra_fields_rejected(api):
    status, body, _ = api.post("/api/v1/hypit/execution/preflight",
                               {"task_id": "t", "draft_ref": "d", "approval_ref": "a"})
    assert status == 400, body
    assert body["detail"]["code"] == "E_HYPIT_EXTRA_FIELD", body


def test_submit_needs_approval_ref(api):
    status, body, _ = api.post("/api/v1/hypit/execution/submit", {"task_id": "t"})
    assert status == 400, body
    assert "approval_ref" in body["detail"]["message"], body


def test_observe_needs_operation_ref(api):
    status, body, _ = api.post("/api/v1/hypit/execution/observe", {"task_id": "t"})
    assert status == 400, body
    assert "operation_ref" in body["detail"]["message"], body


def test_project_template_requires_template_id(api):
    status, body, _ = api.get("/api/v1/hypit/project/template?task_id=t")
    assert status == 400, body
    assert body["detail"]["code"] == "E_HYPIT_PARAM_REQUIRED", body


def test_artifact_requires_ids(api):
    status, body, _ = api.get("/api/v1/hypit/execution/artifact?task_id=t")
    assert status == 400, body
    status, body, _ = api.get(
        "/api/v1/hypit/execution/artifact?task_id=t&operation_ref=opr_op_x")
    assert status == 400, body
    assert "artifact_id" in body["detail"]["message"], body


def test_status_without_runtime_is_structured(api):
    """没有原引擎时必须是可读的 503，而不是 500 或伪造的 enabled=True。"""
    status, body, _ = api.get("/api/v1/hypit/execution/status?task_id=t")
    assert status in (503, 200), body
    if status == 503:
        code = (body.get("error") or body.get("detail") or {}).get("code")
        assert code == "E_LEGACY_API", body
    else:
        assert body.get("enabled") is not True, body
