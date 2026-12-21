"""`hypit_replicate` 输入校验（施工契约 2.1）的单测。

口径：`inputs.hypit` 白名单 fail closed，任何越界都必须是 422 + `E_VALIDATION`，
不把脏数据带进任务账本；`hypit_replicate` 不要 `shot_mapping`，但 `asset_ids` ≥1。
"""
from __future__ import annotations

import pytest

from jiuri import errors, validation
from jiuri.engine.ffmpeg import EngineError

OUT_DIR = "D:\\九日输出"


def _body(inputs: dict | None = None, **raw) -> dict:
    body = {
        "schema_version": 1,
        "type": "hypit_replicate",
        "inputs": {"asset_ids": ["asset_a"]} if inputs is None else inputs,
        "output_dir": OUT_DIR,
    }
    body.update(raw)
    return body


def _hypit_inputs(**extra) -> dict:
    inputs = {"asset_ids": ["asset_a"], "hypit": {}}
    inputs.update(extra)
    return inputs


def _fail(body: dict) -> EngineError:
    with pytest.raises(EngineError) as info:
        validation.normalize_request(body)
    assert info.value.code == errors.E_VALIDATION, info.value.message
    return info.value


# ---------------------------------------------------------------- 正常路径
def test_hypit_type_is_registered() -> None:
    assert "hypit_replicate" in validation.TASK_TYPES


def test_defaults_are_koubo_and_empty_replace() -> None:
    normalized = validation.normalize_request(_body(_hypit_inputs()))
    assert normalized["type"] == "hypit_replicate"
    hypit = normalized["inputs"]["hypit"]
    assert hypit == {"template_id": "koubo", "replace": {}, "draft_bundle": None}


def test_shot_mapping_is_not_required_and_stays_empty() -> None:
    normalized = validation.normalize_request(_body(_hypit_inputs()))
    assert normalized["inputs"]["shot_mapping"] == []


@pytest.mark.parametrize("template", ["koubo", "ranking", "street"])
def test_all_three_templates_pass(template: str) -> None:
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"template_id": template})))
    assert normalized["inputs"]["hypit"]["template_id"] == template


def test_reference_asset_id_is_optional() -> None:
    normalized = validation.normalize_request(_body(_hypit_inputs()))
    assert normalized["inputs"]["reference_asset_id"] is None
    normalized = validation.normalize_request(
        _body(_hypit_inputs(reference_asset_id="asset_ref")))
    assert normalized["inputs"]["reference_asset_id"] == "asset_ref"


def test_replace_accepts_twenty_keys() -> None:
    replace = {"k%02d" % i: "v" for i in range(validation.HYPIT_MAX_REPLACE_KEYS)}
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"replace": replace})))
    assert normalized["inputs"]["hypit"]["replace"] == replace


def test_draft_bundle_is_passed_through() -> None:
    bundle = {"svml_version": 1, "scenes": [{"id": "s1"}]}
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"draft_bundle": bundle})))
    assert normalized["inputs"]["hypit"]["draft_bundle"] == bundle


def test_draft_bundle_at_size_limit_is_accepted() -> None:
    # 序列化后 '{"blob":"' + n + '"}' = n + 11 字节，这里刚好卡在上限之内。
    bundle = {"blob": "x" * (validation.HYPIT_MAX_DRAFT_BYTES - 11)}
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"draft_bundle": bundle})))
    assert normalized["inputs"]["hypit"]["draft_bundle"] == bundle


def test_hypit_key_is_not_injected_into_other_types() -> None:
    body = {
        "schema_version": 1,
        "type": "mix",
        "inputs": {"asset_ids": ["asset_a"]},
        "output_dir": OUT_DIR,
    }
    normalized = validation.normalize_request(body)
    assert "hypit" not in normalized["inputs"]


# ---------------------------------------------------------------- 失败分支
def test_unknown_hypit_key_is_rejected() -> None:
    failure = _fail(_body(_hypit_inputs(hypit={"template_id": "koubo",
                                              "evil": "x"})))
    assert "evil" in failure.message


def test_hypit_must_be_object() -> None:
    _fail(_body(_hypit_inputs(hypit=[1, 2, 3])))


@pytest.mark.parametrize("template", ["koubao", "Koubo", "", "free", "1"])
def test_template_id_outside_enum_is_rejected(template: str) -> None:
    _fail(_body(_hypit_inputs(hypit={"template_id": template})))


def test_replace_must_be_object() -> None:
    _fail(_body(_hypit_inputs(hypit={"replace": ["host_name"]})))


def test_replace_too_many_keys_is_rejected() -> None:
    replace = {"k%02d" % i: "v"
               for i in range(validation.HYPIT_MAX_REPLACE_KEYS + 1)}
    _fail(_body(_hypit_inputs(hypit={"replace": replace})))


@pytest.mark.parametrize("key", [
    "bad-key",          # 连字符不在白名单
    "有中文",           # 非 [A-Za-z0-9_]
    "k" * 33,           # 超长（32 是上限）
    "with space",
    "dot.key",
])
def test_replace_key_regex_is_enforced(key: str) -> None:
    _fail(_body(_hypit_inputs(hypit={"replace": {key: "v"}})))


def test_replace_key_of_32_chars_is_accepted() -> None:
    key = "k" * 32
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"replace": {key: "v"}})))
    assert normalized["inputs"]["hypit"]["replace"] == {key: "v"}


@pytest.mark.parametrize("value", [1, 99.5, True, None, ["a"], {"b": 1}])
def test_replace_value_must_be_string(value) -> None:
    _fail(_body(_hypit_inputs(hypit={"replace": {"host_name": value}})))


def test_replace_value_too_long_is_rejected() -> None:
    _fail(_body(_hypit_inputs(hypit={
        "replace": {"host_name": "x" * (validation.HYPIT_MAX_REPLACE_VALUE + 1)}})))


def test_replace_value_at_limit_is_accepted() -> None:
    text = "x" * validation.HYPIT_MAX_REPLACE_VALUE
    normalized = validation.normalize_request(
        _body(_hypit_inputs(hypit={"replace": {"host_name": text}})))
    assert normalized["inputs"]["hypit"]["replace"]["host_name"] == text


@pytest.mark.parametrize("bundle", [[], "svml", 3, True])
def test_draft_bundle_must_be_object_or_null(bundle) -> None:
    _fail(_body(_hypit_inputs(hypit={"draft_bundle": bundle})))


def test_draft_bundle_over_256kib_is_rejected() -> None:
    bundle = {"blob": "x" * validation.HYPIT_MAX_DRAFT_BYTES}
    failure = _fail(_body(_hypit_inputs(hypit={"draft_bundle": bundle})))
    assert "256" in failure.detail or "过大" in failure.message


def test_asset_ids_must_not_be_empty() -> None:
    failure = _fail(_body({"asset_ids": [], "hypit": {}}))
    assert "素材" in failure.message


def test_output_dir_is_still_required() -> None:
    body = _body(_hypit_inputs())
    body.pop("output_dir")
    _fail(body)


def test_unknown_task_type_message_lists_hypit() -> None:
    failure = _fail(_body(_hypit_inputs(), type="hypit"))
    assert "hypit_replicate" in failure.message


# ---------------------------------------------------------------- 回归
def test_replicate_still_requires_shot_mapping() -> None:
    with pytest.raises(EngineError) as info:
        validation.normalize_request({
            "schema_version": 1, "type": "replicate",
            "inputs": {"asset_ids": ["asset_a"], "shot_mapping": []},
            "output_dir": OUT_DIR})
    assert info.value.code == errors.E_VALIDATION


def test_mix_still_requires_assets() -> None:
    with pytest.raises(EngineError) as info:
        validation.normalize_request({
            "schema_version": 1, "type": "mix",
            "inputs": {"asset_ids": []}, "output_dir": OUT_DIR})
    assert info.value.code == errors.E_VALIDATION
