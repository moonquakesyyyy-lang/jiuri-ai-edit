import importlib.util
from pathlib import Path
import sys

import pytest


def test_configuration_failure_blocks_transcription_and_cache(monkeypatch, tmp_path):
    source = Path(__file__).resolve().parents[2] / 'legacy/app/src'
    monkeypatch.syspath_prepend(str(source))
    spec = importlib.util.spec_from_file_location('whisper_isolation_test', source / 'bch_whisper.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('BCH_WHISPER_CONFIGURATION_ERROR', 'bad configuration')
    monkeypatch.setattr(module, '_cache_key', lambda *args: pytest.fail('must not reuse cache'))
    monkeypatch.setattr(module, '_external_request', lambda *args: pytest.fail('must not spawn'))
    capability = module.local_capability()
    assert capability['available'] is False
    assert 'local-whisper.json' in capability['error']
    media = tmp_path / 'media.wav'
    media.write_bytes(b'fixture')
    with pytest.raises(RuntimeError, match='local-whisper.json'):
        module.transcribe_audio(media)
