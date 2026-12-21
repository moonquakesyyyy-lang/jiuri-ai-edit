"""`hypit_health` 自检结果 TTL 缓存（60 秒）的契约测试。

不测耗时（CI 上不稳定），只测**探测函数被调用了几次**——这才是缓存的本体语义：
同一环境 60 秒内只探测一次；`force=True`、`clear_cache()`、换根、TTL 过期这四条
路径都必须真的重测。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from jiuri import hypit_health


@pytest.fixture()
def counter(monkeypatch):
    """把真正的探测实现换成计数器，返回 (调用次数, 结果构造器)。"""
    state = {"calls": 0, "payload": {"ok": True, "enabled": True, "reason": "",
                                     "checks": [{"id": "runtime", "ok": True}]}}

    def fake_probe_uncached():
        state["calls"] += 1
        return dict(state["payload"])

    monkeypatch.setattr(hypit_health, "_probe_uncached", fake_probe_uncached)
    return state


def test_second_call_hits_cache(counter) -> None:
    first = hypit_health.probe()
    second = hypit_health.probe()
    assert counter["calls"] == 1
    assert first == second
    assert first["ok"] is True


def test_force_bypasses_cache(counter) -> None:
    hypit_health.probe()
    hypit_health.probe(force=True)
    assert counter["calls"] == 2
    hypit_health.probe()
    assert counter["calls"] == 2  # force 的结果进了缓存


def test_clear_cache_forces_reprobe(counter) -> None:
    hypit_health.probe()
    hypit_health.clear_cache()
    hypit_health.probe()
    assert counter["calls"] == 2


def test_expired_ttl_reprobes(counter, monkeypatch) -> None:
    monkeypatch.setattr(hypit_health, "CACHE_TTL_SECONDS", 0.0)
    hypit_health.probe()
    hypit_health.probe()
    assert counter["calls"] == 2


def test_failure_result_is_cached_too(counter) -> None:
    counter["payload"] = {"ok": False, "enabled": False,
                          "code": "E_HYPIT_BROWSER_ACL",
                          "message": "Chrome 所在目录是 Low 完整性级别",
                          "checks": [{"id": "browser-integrity", "ok": False}]}
    first = hypit_health.probe()
    second = hypit_health.probe()
    assert counter["calls"] == 1
    assert first["code"] == second["code"] == "E_HYPIT_BROWSER_ACL"


def test_cache_is_per_legacy_root(counter, monkeypatch, tmp_path) -> None:
    roots = [tmp_path / "a", tmp_path / "b"]
    current = {"index": 0}
    monkeypatch.setattr(hypit_health, "legacy_root",
                        lambda: roots[current["index"]])
    hypit_health.probe()
    current["index"] = 1
    hypit_health.probe()
    assert counter["calls"] == 2


def test_returned_value_is_a_copy(counter) -> None:
    first = hypit_health.probe()
    first["ok"] = False
    first["checks"].append({"id": "tampered", "ok": False})
    second = hypit_health.probe()
    assert second["ok"] is True
    assert len(second["checks"]) == 1


def test_probe_without_patch_returns_structure() -> None:
    """真探测也要能跑通（本机坏环境也必须有结构，不抛异常）。"""
    data = hypit_health.probe()
    assert isinstance(data, dict)
    for key in ("ok", "enabled", "reason", "browser", "checks"):
        assert key in data
    cached = hypit_health.probe()
    assert cached == data
