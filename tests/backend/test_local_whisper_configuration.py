import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'desktop'))
from legacy_supervisor import LegacySupervisor, LegacyStartError
import legacy_supervisor


def test_explicit_local_runtime_passed_to_child(tmp_path, monkeypatch):
    runtime = tmp_path / 'python.exe'
    runtime.write_bytes(b'fixture')
    model = tmp_path / 'model'
    model.mkdir()
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'local-whisper.json').write_text(json.dumps({'python': str(runtime), 'model_dir': str(model)}))
    supervisor = LegacySupervisor(data, root=tmp_path)
    monkeypatch.setattr(supervisor, 'availability', lambda: (True, ''))
    captured = []

    def stop_before_spawn(*args, **kwargs):
        captured.append(kwargs['env'])
        raise OSError('test stops before starting child')

    monkeypatch.setattr(legacy_supervisor.subprocess, 'Popen', stop_before_spawn)
    with pytest.raises((OSError, LegacyStartError)):
        supervisor.start()
    assert captured[0]['BCH_WHISPER_PYTHON'] == str(runtime)
    assert captured[0]['BCH_WHISPER_MODEL_DIR'] == str(model)


def test_bad_local_runtime_is_isolated_from_engine_startup(tmp_path, monkeypatch):
    (tmp_path / 'local-whisper.json').write_text(json.dumps({'python': 'python.exe', 'model_dir': 'model'}))
    supervisor = LegacySupervisor(tmp_path, root=tmp_path)
    monkeypatch.setattr(supervisor, 'availability', lambda: (True, ''))
    captured = []
    def intercept(*args, **kwargs):
        captured.append(kwargs['env'])
        raise OSError('fixture intercepted engine startup')
    monkeypatch.setattr(legacy_supervisor.subprocess, 'Popen', intercept)
    with pytest.raises(OSError, match='fixture intercepted'):
        supervisor.start()
    assert captured and 'BCH_WHISPER_CONFIGURATION_ERROR' in captured[0]
    assert 'BCH_WHISPER_PYTHON' not in captured[0]
    assert 'BCH_WHISPER_MODEL_DIR' not in captured[0]
