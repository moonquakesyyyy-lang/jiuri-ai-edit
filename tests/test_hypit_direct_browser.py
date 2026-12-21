"""可信清单的直接 Headless Shell 模式必须显式、同路径同哈希。"""
import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('hypit_direct_test', Path(__file__).resolve().parents[1]/'legacy/app/src/bch_hypit_local_video.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_direct_browser_requires_explicit_same_file_and_hash(tmp_path):
    chrome = tmp_path/'chrome-headless-shell.exe'
    chrome.write_bytes(b'test-fixture')
    ffmpeg = tmp_path/'ffmpeg.exe'
    ffmpeg.write_bytes(b'fixture')
    digest = 'a'*64
    entry = dict(path=str(chrome), real_path=str(chrome), sha256=digest, real_sha256=digest, version='156.0.8078.47')
    tools = dict(chrome=entry, ffmpeg=dict(path=str(ffmpeg), sha256=digest, version='9.0.1'), ffprobe=dict(path=str(ffmpeg), sha256=digest, version='9.0.1'))
    with pytest.raises(m.LocalVideoRejected):
        m.LocalVideoPolicy._manifest_tools(tools)
    entry['direct'] = True
    assert m.LocalVideoPolicy._manifest_tools(tools)['chrome']['real_path'] == str(chrome)
    entry['real_sha256'] = 'b'*64
    with pytest.raises(m.LocalVideoRejected):
        m.LocalVideoPolicy._manifest_tools(tools)
