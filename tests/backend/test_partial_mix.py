from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path

import pytest

from jiuri.partial_mix import (
    PartialMixError, capture_resume_proof, normalize_resume, resume_from_task, validate_resume_request,
    verified_resume_sources,
)
from jiuri.media_fingerprint import create_source_binding


@pytest.fixture
def partial_mix(tmp_path):
    outputs = []
    snapshots = []
    completed = []
    for index in range(2):
        path = tmp_path / f'output-{index}.mp4'
        path.write_bytes(f'controlled decoded video {index}'.encode())
        shots = [{'index': 0, 'asset_id': 'asset-one', 'source_start_seconds': float(index),
                  'source_end_seconds': float(index + 2)}]
        seed = f'batch-seed:{index}'
        output = {'output_index': index, 'path': str(path), 'name': path.name, 'duration': 2.0,
                  'width': 320, 'height': 256, 'fps': 15.0, 'size_bytes': path.stat().st_size,
                  'segments': 1, 'seed': seed, 'plan': shots}
        snapshot = {'output_index': index, 'seed': seed, 'shots': deepcopy(shots), 'planned_duration': 2.0}
        outputs.append(output)
        snapshots.append(snapshot)
        completed.append({'output_index': index, 'output': output, 'plan_snapshot': snapshot,
                          'source_binding': create_source_binding(path)})
    request = {'schema_version': 1, 'client_request_id': 'parent-request', 'type': 'mix',
               'inputs': {'asset_ids': ['asset-one'], 'reference_asset_id': None, 'shot_mapping': []},
               'options': {'output_count': 3, 'target_duration_seconds': 2, 'width': 320,
                           'height': 256, 'fps': 15, 'golden_three_seconds': False,
                           'shuffle_shots': False, 'micro_zoom': False},
               'output_dir': str(tmp_path), 'seed': 'batch-seed'}
    resume = {'version': 1, 'source_task_id': 'task_parent', 'requested_outputs': 3,
              'remaining_output_indices': [2], 'completed_outputs': deepcopy(completed)}
    task = {'task_id': 'task_parent', 'type': 'mix', 'state': 'failed', 'error': {'code': 'E_INTERRUPTED'},
            'request': request, 'output_dir': str(tmp_path), 'outputs': outputs, 'snapshots': snapshots,
            'result': {'output_files': [item['path'] for item in outputs], 'outputs': outputs,
                       'plan_snapshot': snapshots, 'partial': True,
                       'summary': {'outputs': 2, 'requested_outputs': 3}, 'partial_resume': resume}}
    return task, completed


def test_resume_from_interrupted_mix_preserves_first_two_outputs_and_original_order(partial_mix):
    task, completed = partial_mix
    resume = resume_from_task(task)
    assert resume['remaining_output_indices'] == [2]
    validate_resume_request(resume, task['request'])
    assert [item['output_index'] for item in resume['completed_outputs']] == [0, 1]
    with verified_resume_sources(resume):
        assert all(Path(item['output']['path']).is_file() for item in resume['completed_outputs'])
    assert [item['output']['path'] for item in resume['completed_outputs']] == [
        item['output']['path'] for item in completed]


def test_first_partial_result_uses_original_request_and_captures_immutable_proof(partial_mix):
    task, completed = partial_mix
    task['result'].pop('partial_resume')
    assert resume_from_task(task) is None
    task['result']['partial_resume'] = capture_resume_proof(task, task['result'])
    resume = resume_from_task(task)
    assert [item['output_index'] for item in resume['completed_outputs']] == [0, 1]
    validate_resume_request(resume, task['request'])
    assert len(resume['completed_outputs']) == len(completed)


@pytest.mark.parametrize('mutation', ['same_size_same_mtime', 'missing', 'symlink'])
def test_resume_source_change_or_path_alias_is_rejected(partial_mix, mutation, tmp_path):
    task, _ = partial_mix
    target = Path(task['result']['output_files'][0])
    if mutation == 'same_size_same_mtime':
        before = target.stat()
        target.write_bytes(b'changed video content!!!')
        if target.stat().st_size != before.st_size:
            target.write_bytes(b'x' * before.st_size)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif mutation == 'missing':
        target.unlink()
    else:
        real = target.with_name('real-output.mp4')
        target.replace(real)
        try:
            target.symlink_to(real)
        except OSError as exc:
            pytest.skip(f'symlink creation unavailable: {exc}')
    assert resume_from_task(task) is None


@pytest.mark.parametrize('mutate', [
    lambda proof: proof.update(remaining_output_indices=[2, 2]),
    lambda proof: proof['completed_outputs'][0].update(output_index=2),
    lambda proof: proof['completed_outputs'][0]['plan_snapshot'].update(seed='other-seed'),
])
def test_malformed_resume_proof_is_rejected(partial_mix, mutate):
    task, completed = partial_mix
    proof = {'version': 1, 'source_task_id': task['task_id'], 'requested_outputs': 3,
             'remaining_output_indices': [2], 'completed_outputs': completed}
    mutate(proof)
    with pytest.raises(PartialMixError):
        normalize_resume(proof, 3)
