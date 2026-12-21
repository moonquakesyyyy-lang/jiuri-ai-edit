"""`scripts/patch_legacy_hypit_wiring.py` 的行为测试。

这个脚本的意义是：原引擎源码（`legacy/`）不入库，但「谁把 `bch_hypit_replicate`
注册进 `web_server`」必须可审计、可重放。所以它必须证明三件事：

1. 从零能打上（不是只会识别「已经打过了」）
2. 打第二次不重复插（幂等）
3. 锚点找不到时**明确失败**，不静默跳过
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "patch_legacy_hypit_wiring",
        ROOT / "scripts" / "patch_legacy_hypit_wiring.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


wiring = _load_script()

#: 精简版「未打补丁」的 web_server 片段：只保留补丁锚点所在的那几行。
WEB_SERVER_TAIL = '''\
try:
    import bch_hypit_execution_api as _hypit_exec_api
    _HYPIT_EXECUTION_API = _hypit_exec_api.register_routes(
        app, store_provider=_get_orch_store, token=_ACCESS_TOKEN)
except Exception as _e:
    _HYPIT_EXECUTION_API = None
    print("[Hypit] 本地执行 API 注册失败（其它链路不受影响）:", repr(_e))


if __name__ == "__main__":
    pass
'''

BOOTSTRAP_SNIPPET = '''\
    probes = {}
    for name, mod in (
        ("hypit_api", "bch_hypit_api"), ("hypit_execution", "bch_hypit_execution_api"),
        ("hypit_settings", "bch_hypit_settings_api"),
    ):
        pass
'''


@pytest.fixture()
def fake_legacy(tmp_path: Path) -> Path:
    src = tmp_path / "legacy" / "app" / "src"
    src.mkdir(parents=True)
    (src / "web_server.py").write_text(WEB_SERVER_TAIL, encoding="utf-8")
    (src / "legacy_bootstrap.py").write_text(BOOTSTRAP_SNIPPET, encoding="utf-8")
    return src


def test_patches_apply_from_scratch(fake_legacy: Path) -> None:
    assert wiring.main(["--legacy-src", str(fake_legacy)]) == 0
    server = (fake_legacy / "web_server.py").read_text(encoding="utf-8")
    assert "_HYPIT_REPLICATE_API = _hypit_replicate.register_routes" in server
    # 必须插在 execution API 之后：编排口依赖那七个路由已注册
    assert server.index("_HYPIT_EXECUTION_API = None") < \
        server.index("_hypit_replicate")
    bootstrap = (fake_legacy / "legacy_bootstrap.py").read_text(encoding="utf-8")
    assert '"bch_hypit_replicate"' in bootstrap


def test_second_run_is_idempotent(fake_legacy: Path) -> None:
    assert wiring.main(["--legacy-src", str(fake_legacy)]) == 0
    first = (fake_legacy / "web_server.py").read_text(encoding="utf-8")
    assert wiring.main(["--legacy-src", str(fake_legacy)]) == 0
    second = (fake_legacy / "web_server.py").read_text(encoding="utf-8")
    assert first == second
    assert second.count("_hypit_replicate.register_routes") == 1


def test_check_mode_does_not_write(fake_legacy: Path) -> None:
    before = (fake_legacy / "web_server.py").read_text(encoding="utf-8")
    assert wiring.main(["--legacy-src", str(fake_legacy), "--check"]) == 0
    assert (fake_legacy / "web_server.py").read_text(encoding="utf-8") == before


def test_missing_anchor_fails_loudly(tmp_path: Path) -> None:
    src = tmp_path / "legacy" / "app" / "src"
    src.mkdir(parents=True)
    (src / "web_server.py").write_text("# 完全不相干的文件\n", encoding="utf-8")
    (src / "legacy_bootstrap.py").write_text("# 也没有锚点\n", encoding="utf-8")
    assert wiring.main(["--legacy-src", str(src)]) == 1


def test_missing_legacy_dir_returns_2(tmp_path: Path) -> None:
    assert wiring.main(["--legacy-src", str(tmp_path / "nope")]) == 2


def test_backup_is_created_once(fake_legacy: Path) -> None:
    assert wiring.main(["--legacy-src", str(fake_legacy)]) == 0
    backup = fake_legacy / "web_server.py.bak"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == WEB_SERVER_TAIL
