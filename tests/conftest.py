"""全量测试的公共 fixture（v2 后端）。

`hypit_health.probe()` 的探测结果带 60 秒进程内缓存（一次自检要跑多次 `icacls`，
实测 232ms，健康检查不能每次都付这个代价）。但单测会 monkeypatch 探测输入后反复调
`probe()`，共享缓存会让后面的用例看到前面构造的环境。这里统一在每个用例前后清缓存，
让用例与执行顺序无关。
"""
from __future__ import annotations

import pytest

from jiuri import hypit_health


@pytest.fixture(autouse=True)
def _reset_hypit_health_cache():
    hypit_health.clear_cache()
    yield
    hypit_health.clear_cache()
