import builtins
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("relative", [
    "legacy/app/src/legacy_bootstrap.py", "legacy_compat/legacy_bootstrap.py",
])
def test_server_import_completes_before_sdk_warmup(relative, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("startup_order_probe", ROOT / relative)
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)
    loaded = []
    original_import = builtins.__import__

    def import_module(name, *args, **kwargs):
        if name == "uvicorn":
            loaded.append(name)
            return SimpleNamespace(Server=object)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_module)
    monkeypatch.setitem(sys.modules, "bch_proc_job", SimpleNamespace(attach_self=lambda: None))
    monkeypatch.setitem(sys.modules, "web_server", SimpleNamespace())
    monkeypatch.setattr(bootstrap, "_prepare_env", lambda *_: None)
    monkeypatch.setattr(bootstrap, "_prepare_user_config", lambda *_: None)
    monkeypatch.setattr(bootstrap, "_install_nvenc_warmup", lambda *_: None)

    class WarmupStarted(Exception):
        pass

    def warmup(_):
        assert loaded == ["uvicorn"], "SDK imports may observe a partially initialized server"
        raise WarmupStarted

    monkeypatch.setattr(bootstrap, "_install_agents_sdk_warmup", warmup)
    with pytest.raises(WarmupStarted):
        bootstrap.main(["--data-dir", str(tmp_path)])
