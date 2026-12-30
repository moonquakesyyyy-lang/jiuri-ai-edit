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

from pathlib import Path as _Path

# 开源检出不含 legacy/（.gitignore 排除原引擎源码）：依赖它的用例在收集阶段
# 就会因模块级加载 legacy/app/src/*.py 报错中断全量收集。legacy 不在时
# 整文件忽略；本机有 legacy 时照常全跑。
collect_ignore = []
if not (_Path(__file__).resolve().parent.parent / "legacy" / "app" / "src").is_dir():
    collect_ignore = [
        "legacy",
        "backend/test_crun_tts_e2e.py",
        "backend/test_model_probe.py",
        "backend/test_story_draft_integration.py",
        "test_hypit_bootstrap.py",
        "test_hypit_direct_browser.py",
        "test_hypit_native_draft_gate.py",
        "test_hypit_native_policy.py",
        "test_hypit_replicate_orchestrator.py",
        "test_hypit_result_limits.py",
    ]
