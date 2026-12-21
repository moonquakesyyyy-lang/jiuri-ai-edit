import hashlib

import pytest

from scripts.verify_creation_evidence import verify


def sample(root):
    files = []
    for role in ('material', 'execution', 'output', 'review'):
        path = root / f'{role}.txt'
        path.write_text(f'controlled {role}', encoding='utf-8')
        files.append({'id': role, 'role': role, 'path': path.name,
                      'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    return {'schema_version': 1, 'files': files, 'runs': [{
        'run_id': 'run-1', 'completed': True, 'evidence_kind': 'controlled_fixture',
        'materials': ['material'], 'execution': ['execution'], 'outputs': ['output'], 'reviews': ['review']}]}


def test_fixture_integrity_does_not_establish_real_quality(tmp_path):
    result = verify(sample(tmp_path), tmp_path)
    assert result['ok']
    assert result['runs'][0]['eligible_for_real_metrics'] is False
    assert result['runs'][0]['quality_acceptance_verified'] is False


@pytest.mark.parametrize('role', ['material', 'execution', 'output', 'review'])
def test_changed_or_missing_evidence_prevents_acceptance(tmp_path, role):
    manifest = sample(tmp_path)
    manifest['runs'][0]['evidence_kind'] = 'real_user_run'
    (tmp_path / f'{role}.txt').write_text('changed')
    result = verify(manifest, tmp_path)
    assert not result['ok']
    assert not result['runs'][0]['eligible_for_real_metrics']
    (tmp_path / f'{role}.txt').unlink()
    assert not verify(manifest, tmp_path)['ok']


def test_completed_requires_review_and_output(tmp_path):
    manifest = sample(tmp_path)
    manifest['runs'][0]['reviews'] = []
    manifest['runs'][0]['outputs'] = []
    assert verify(manifest, tmp_path)['runs'][0]['issues'] == ['missing_outputs', 'missing_reviews']


def test_wrong_role_reference_rejected(tmp_path):
    manifest = sample(tmp_path)
    manifest['runs'][0]['reviews'] = ['output']
    assert not verify(manifest, tmp_path)['ok']


@pytest.mark.parametrize('path', ['../outside.txt', 'C:/outside.txt', '..\\outside.txt', '\\outside.txt'])
def test_path_escape_rejected(tmp_path, path):
    manifest = sample(tmp_path)
    manifest['files'][0]['path'] = path
    with pytest.raises(ValueError, match='root'):
        verify(manifest, tmp_path)


def test_duplicate_file_identity_rejected(tmp_path):
    manifest = sample(tmp_path)
    manifest['files'].append(dict(manifest['files'][0]))
    with pytest.raises(ValueError, match='unique'):
        verify(manifest, tmp_path)


def test_absent_reference_is_not_evidence(tmp_path):
    manifest = sample(tmp_path)
    manifest['runs'][0]['execution'] = ['missing-id']
    assert not verify(manifest, tmp_path)['ok']


def test_empty_manifest_cannot_pass(tmp_path):
    with pytest.raises(ValueError, match='at least'):
        verify({'schema_version': 1, 'files': [], 'runs': []}, tmp_path)
