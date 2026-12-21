"""本地供给显式 opt-in、关闭优先、已有配置不覆盖。"""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hypit_bootstrap_test', ROOT/'legacy/app/src/bch_hypit_bootstrap.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_bootstrap_opt_in_and_preserves_existing_config(tmp_path, monkeypatch):
    config = tmp_path/'config.ini'
    calls = []
    monkeypatch.setitem(sys.modules, 'bch_portable', SimpleNamespace(CONFIG_PATH=config, store_dir=lambda: tmp_path))
    monkeypatch.setitem(sys.modules, 'bch_hypit_provisioning', SimpleNamespace(apply_settings=lambda **kw: calls.append(kw) or {}))
    config.write_text('[Hypit]\nauthoring_enabled=true\n', encoding='utf-8')
    assert module.provision_local_defaults()['reason'] == 'not_requested'
    base = '[Hypit]\nbootstrap_local=true\nauthoring_enabled=true\nexecution_enabled=true\nlocal_video_enabled=true\n'
    config.write_text(base+'local_video_tools=existing.json\n', encoding='utf-8')
    assert module.provision_local_defaults()['reason'] == 'already_configured'
    config.write_text(base.replace('execution_enabled=true', 'execution_enabled=false'), encoding='utf-8')
    assert module.provision_local_defaults()['reason'] == 'disabled'
    assert not calls
    config.write_text(base, encoding='utf-8')
    assert module.provision_local_defaults()['changed'] is True
    assert calls[0]['candidate_id'] == 'bundled-node-hypit-headless'
    assert calls[0]['confirm_project_access'] is True
    assert calls[0]['state_root'] == tmp_path/'hypit-local'
