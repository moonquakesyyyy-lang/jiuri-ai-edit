from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import os

import pytest

from jiuri import validation
from jiuri.engine import replicate
from jiuri.engine.base import Ctx
from jiuri.engine.ffmpeg import EngineError
from jiuri.media_fingerprint import create_source_binding
from jiuri.sentence_edit import SentenceEditService
from test_creation_flow_safety import creation


def change_source(path):
    before = path.stat()
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.fixture
def execution(tmp_path, monkeypatch):
    assets = {}
    for index in range(2):
        source = tmp_path / f'source-{index}.mp4'
        source.write_bytes(f'controlled source {index}'.encode())
        asset_id = f'asset-{index}'
        assets[asset_id] = {'asset_id': asset_id, 'path': str(source), 'duration': 6,
                            'name': source.name, 'has_audio': True}
    mapping = [{'shot_id': f'shot-{index}', 'source_asset_id': asset_id,
                'source_start_seconds': 1, 'source_end_seconds': 2,
                'reference_start_seconds': index, 'reference_end_seconds': index + 1}
               for index, asset_id in enumerate(assets)]
    sources = {asset_id: create_source_binding(asset['path']) for asset_id, asset in assets.items()}
    request = validation.normalize_request({
        'type': 'replicate', 'inputs': {'asset_ids': list(assets), 'shot_mapping': mapping},
        'client_request_id': 'execution-test', 'options': {'target_duration_seconds': 2},
        'output_dir': str(tmp_path / 'outputs'),
        'sentence_sources': {'version': 1, 'sources': sources,
                             'mapping_digest': validation.sentence_mapping_digest(mapping)}})
    published, rendered = [], []

    def render(ctx, plan, options, work, temporary, **kwargs):
        rendered.append([ctx.assets.require(shot['asset_id'])['path'] for shot in plan])
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(b'controlled output')
        return {'duration': 2, 'width': 1080, 'height': 1920, 'fps': 30, 'segments': 2}

    def publish(source, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)
        published.append(destination)

    ctx = Ctx(task_id='sentence-test', assets=SimpleNamespace(require=lambda asset_id: deepcopy(assets[asset_id])),
              runner=SimpleNamespace(check_cancel=lambda: None, verify_video=lambda *args, **kwargs: None),
              emit=lambda *args: None, log=lambda *args: None, work_dir=tmp_path / 'work')
    monkeypatch.setattr(replicate, 'render_plan', render)
    monkeypatch.setattr(replicate, 'publish', publish)
    return SimpleNamespace(ctx=ctx, request=request, assets=assets, rendered=rendered, published=published)


@pytest.mark.parametrize('stage', ['queued', 'rendered', 'publish', 'verify'])
@pytest.mark.parametrize('asset_id', ['asset-0', 'asset-1'])
def test_each_source_same_stat_change_blocks_execution_or_publication(execution, monkeypatch, stage, asset_id):
    source = Path(execution.assets[asset_id]['path'])
    if stage == 'queued':
        change_source(source)
    elif stage == 'rendered':
        original = replicate.render_plan

        def render(*args, **kwargs):
            result = original(*args, **kwargs)
            change_source(source)
            return result

        monkeypatch.setattr(replicate, 'render_plan', render)
    elif stage == 'publish':
        original = replicate.publish

        def publish(*args):
            result = original(*args)
            change_source(source)
            return result

        monkeypatch.setattr(replicate, 'publish', publish)
    else:
        execution.ctx.runner.verify_video = lambda *args, **kwargs: change_source(source)
    with pytest.raises(EngineError) as failure:
        replicate.run_replicate(execution.ctx, execution.request)
    assert failure.value.code == 'E_SENTENCE_SOURCE_CHANGED'
    assert not list(Path(execution.request['output_dir']).glob('*.mp4'))
    if stage == 'queued':
        assert not execution.rendered


@pytest.mark.parametrize('damage', ['none', 'missing_asset', 'extra_asset', 'digest', 'mapping', 'proof', 'extra_field', 'version'])
def test_sentence_contract_rejects_invalid_field_at_validation_and_engine(execution, damage):
    request = deepcopy(execution.request)
    field = request['sentence_sources']
    if damage == 'none':
        request['sentence_sources'] = None
    elif damage == 'missing_asset':
        del field['sources']['asset-1']
    elif damage == 'extra_asset':
        field['sources']['other'] = deepcopy(field['sources']['asset-0'])
    elif damage == 'digest':
        field['mapping_digest'] = '0' * 64
    elif damage == 'mapping':
        request['inputs']['shot_mapping'][0]['source_start_seconds'] = .5
    elif damage == 'proof':
        field['sources']['asset-0'] = None
    elif damage == 'extra_field':
        field['unrecognized'] = True
    else:
        field['version'] = True
    with pytest.raises(EngineError):
        validation.normalize_request(request)
    with pytest.raises(EngineError):
        replicate.run_replicate(execution.ctx, request)
    assert not execution.rendered


def test_source_contract_is_deep_copied_and_non_replicate_rejected(execution):
    normalized = validation.normalize_request(execution.request)
    normalized['sentence_sources']['sources']['asset-0']['media']['sha256'] = '0' * 64
    assert normalized != execution.request
    request = deepcopy(execution.request)
    request['type'] = 'mix'
    with pytest.raises(EngineError):
        validation.normalize_request(request)


def test_ordinary_replicate_without_sentence_sources_retains_behavior(execution):
    request = deepcopy(execution.request)
    del request['sentence_sources']
    normalized = validation.normalize_request(request)
    assert 'sentence_sources' not in normalized
    change_source(Path(execution.assets['asset-0']['path']))
    result = replicate.run_replicate(execution.ctx, normalized)
    assert Path(result['output_files'][0]).is_file()


def test_queue_asset_path_rebinding_is_rejected(execution):
    execution.assets['asset-0']['path'] = execution.assets['asset-1']['path']
    with pytest.raises(EngineError):
        replicate.run_replicate(execution.ctx, execution.request)
    assert not execution.rendered


def test_render_uses_verified_frozen_asset_paths(execution, monkeypatch):
    original_paths = [asset['path'] for asset in execution.assets.values()]
    original = replicate.prepare

    def prepare(ctx, request):
        execution.assets['asset-0']['path'] = execution.assets['asset-1']['path']
        return original(ctx, request)

    monkeypatch.setattr(replicate, 'prepare', prepare)
    result = replicate.run_replicate(execution.ctx, execution.request)
    assert execution.rendered == [original_paths]
    assert Path(result['output_files'][0]).is_file()


def test_failed_output_verification_removes_published_result(execution):
    def invalid(*args, **kwargs):
        raise EngineError('E_OUTPUT_INVALID', 'controlled invalid output')

    execution.ctx.runner.verify_video = invalid
    with pytest.raises(EngineError):
        replicate.run_replicate(execution.ctx, execution.request)
    assert execution.published and not execution.published[0].exists()


def test_partial_publish_failure_cleans_owned_destination(execution, monkeypatch):
    destinations = []

    def partial(source, destination):
        destinations.append(destination)
        destination.write_bytes(b'partial copy')
        raise OSError('controlled cross-volume copy failure')

    monkeypatch.setattr(replicate, 'publish', partial)
    with pytest.raises((OSError, EngineError)):
        replicate.run_replicate(execution.ctx, execution.request)
    assert destinations and not destinations[0].exists()


def test_reserved_destination_never_overwrites_existing_file(execution, monkeypatch):
    destination = Path(execution.request['output_dir']) / 'existing.mp4'
    destination.parent.mkdir()
    destination.write_bytes(b'preserve existing result')
    monkeypatch.setattr(replicate, 'unique_output', lambda *args: destination)
    with pytest.raises(FileExistsError):
        replicate.run_replicate(execution.ctx, execution.request)
    assert destination.read_bytes() == b'preserve existing result'
    assert not execution.published


def test_cleanup_preserves_foreign_replacement_destination(execution, monkeypatch, tmp_path):
    foreign = tmp_path / 'foreign.mp4'
    foreign.write_bytes(b'foreign output')
    targets = []

    def replaced(source, destination):
        foreign.replace(destination)
        targets.append(destination)
        raise OSError('foreign replacement injected')

    monkeypatch.setattr(replicate, 'publish', replaced)
    with pytest.raises((OSError, EngineError)):
        replicate.run_replicate(execution.ctx, execution.request)
    assert targets[0].read_bytes() == b'foreign output'


def test_two_asset_ids_same_file_share_phase_hash_reads(execution, monkeypatch):
    import jiuri.media_fingerprint as fingerprint

    execution.assets['asset-1']['path'] = execution.assets['asset-0']['path']
    execution.request['sentence_sources']['sources']['asset-1'] = deepcopy(
        execution.request['sentence_sources']['sources']['asset-0'])
    execution.request['sentence_sources']['sources']['asset-1']['kind'] = 'transcription'
    reads = []
    original = fingerprint._hash

    def counted(stream):
        reads.append(stream.name)
        return original(stream)

    monkeypatch.setattr(fingerprint, '_hash', counted)
    replicate.run_replicate(execution.ctx, execution.request)
    assert len(reads) == 4


def test_sentence_range_exceeding_duration_rejects_instead_of_clamping(execution):
    request = deepcopy(execution.request)
    request['inputs']['shot_mapping'][0]['source_end_seconds'] = 6.01
    request['sentence_sources']['mapping_digest'] = validation.sentence_mapping_digest(request['inputs']['shot_mapping'])
    with pytest.raises(EngineError):
        replicate.run_replicate(execution.ctx, request)
    assert not execution.rendered


def test_preview_sources_match_actual_clipped_mapping_and_survive_persistence(creation):
    sessions = creation.sessions
    second = creation.root / 'second.mp4'
    second.write_bytes(b'other controlled material')
    sessions.db.execute('INSERT INTO assets(asset_id,path,name,duration,width,height,fps,has_audio,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        ('asset-second', str(second), second.name, 60, 1920, 1080, 30, 1, 'stamp'))
    sessions._store_manifest(creation.sid, {'files': [sessions.ctx.assets.require(asset_id)
                                                   for asset_id in ('asset-safety', 'asset-second')]})
    service = SentenceEditService(sessions)
    selected = []
    for asset_id in ('asset-safety', 'asset-second'):
        document = service.save(creation.sid, asset_id, {'text': '1\n00:00:01,000 --> 00:00:03,000\n句段\n',
                    'base_revision': 0, 'client_request_id': 'save-' + asset_id})
        selected.append({'asset_id': asset_id, 'revision': document['revision'], 'cue_id': document['cues'][0]['cue_id']})
    plan = service.plan(creation.sid, {'selection_version': service.snapshot(creation.sid)['selection_version'],
                 'base_plan_revision': 0, 'client_request_id': 'plan', 'selections': selected})['plan']
    preview = sessions._task_request(sessions._row(creation.sid), plan, 'preview', 1)
    assert set(preview['sentence_sources']['sources']) == {'asset-safety'}
    assert preview['inputs']['shot_mapping'][0]['source_end_seconds'] == 2
    assert preview['sentence_sources']['mapping_digest'] == validation.sentence_mapping_digest(preview['inputs']['shot_mapping'])
    rendered = sessions._task_request(sessions._row(creation.sid), plan, 'render')
    assert set(rendered['sentence_sources']['sources']) == {'asset-safety', 'asset-second'}
    from jiuri.tasks.store import TaskStore
    TaskStore(sessions.db).create({'task_id': 'source-persisted', 'client_request_id': rendered['client_request_id'],
        'type': 'replicate', 'state': 'queued', 'request': rendered, 'result': None,
        'output_dir': rendered['output_dir'], 'created_at': 'stamp'})
    assert TaskStore(sessions.db).get('source-persisted')['request'] == rendered
    sessions.db.execute("DELETE FROM tasks WHERE task_id='source-persisted'")
