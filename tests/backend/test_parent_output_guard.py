from pathlib import Path

import pytest

from jiuri import validation
from jiuri.engine import replicate
from jiuri.engine.ffmpeg import EngineError
from jiuri.media_fingerprint import create_source_binding
from test_sentence_execution_sources import execution, change_source


@pytest.mark.parametrize('stage', ['queued', 'rendered', 'published'])
def test_parent_output_change_rejects_new_output(execution, monkeypatch, tmp_path, stage):
    parent = tmp_path / 'parent.mp4'
    parent.write_bytes(b'original parent output')
    execution.request['protected_outputs'] = {'0': create_source_binding(parent)}
    if stage == 'queued':
        change_source(parent)
    else:
        name = 'render_plan' if stage == 'rendered' else 'publish'
        original = getattr(replicate, name)
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            change_source(parent)
            return result
        monkeypatch.setattr(replicate, name, changed)
    with pytest.raises(EngineError):
        replicate.run_replicate(execution.ctx, execution.request)
    assert parent.exists()
    assert not list(Path(execution.request['output_dir']).glob('*.mp4'))
    if stage == 'queued':
        assert not execution.rendered


def test_protected_parent_stays_unchanged_on_success(execution, tmp_path):
    parent = tmp_path / 'parent.mp4'
    parent.write_bytes(b'original parent output')
    proof = create_source_binding(parent)
    execution.request['protected_outputs'] = {'0': proof}
    normalized = validation.normalize_request(execution.request)
    assert normalized['protected_outputs'] == {'0': proof}
    result = replicate.run_replicate(execution.ctx, normalized)
    assert parent.read_bytes() == b'original parent output'
    assert Path(result['output_files'][0]) != parent


@pytest.mark.parametrize('protected', [None, {}, {'1': {}}, {'0': {}}, []])
def test_invalid_parent_manifest_is_rejected(execution, protected):
    execution.request['protected_outputs'] = protected
    with pytest.raises(EngineError):
        validation.normalize_request(execution.request)
