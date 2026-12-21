from copy import deepcopy
import os
from types import MappingProxyType

import pytest

from jiuri import media_fingerprint as media
from jiuri.db import Database


@pytest.fixture
def sample(tmp_path):
    source = tmp_path / '来源 视频.mp4'
    source.write_bytes(b'local media fixture' * 100)
    binding = media.create_source_binding(source)
    return source, binding


@pytest.fixture
def hashes(monkeypatch):
    calls = []
    original = media._hash

    def count(stream):
        calls.append(stream)
        return original(stream)

    monkeypatch.setattr(media, '_hash', count)
    return calls


def changed_same_stat(source):
    before = source.stat()
    content = source.read_bytes()
    source.write_bytes(bytes(value ^ 255 for value in content))
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert source.stat().st_size == before.st_size
    assert source.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize('count', [1, 2, 7])
def test_valid_group_shares_two_hashes_and_retains_kinds(sample, hashes, count):
    source, binding = sample
    hashes.clear()
    group = {f'source-{index}': {**deepcopy(binding), 'kind': 'transcription' if index % 2 else 'user_declared'}
             for index in range(count)}
    with media.verified_source_bindings(source, MappingProxyType(group)) as result:
        assert result == group
        assert len(hashes) == 1
    assert len(hashes) == 2
    assert hashes[0] is hashes[1]
    assert hashes[0].closed


@pytest.mark.parametrize('invalid', [None, {}, [], {'version': True}, {'version': 1, 'kind': 'invalid'}])
@pytest.mark.parametrize('position', ['second', 'last'])
def test_all_member_shapes_checked_before_io(sample, hashes, invalid, position):
    source, binding = sample
    hashes.clear()
    group = {'first': binding, 'second': deepcopy(binding), 'last': deepcopy(binding)}
    group[position] = invalid
    with pytest.raises(media.MediaFingerprintError):
        with media.verified_source_bindings(source, group):
            pytest.fail('invalid member entered body')
    assert hashes == []


@pytest.mark.parametrize('group', [None, [], {}, {'': {}}, {1: {}}, {' ': {}}])
def test_invalid_group_rejected(sample, hashes, group):
    source, _ = sample
    hashes.clear()
    with pytest.raises(media.MediaFingerprintError) as error:
        with media.verified_source_bindings(source, group):
            pytest.fail('invalid group entered body')
    assert error.value.code == 'E_MEDIA_SOURCE_BINDING'
    assert hashes == []


@pytest.mark.parametrize('field', ['path', 'sha256', 'device', 'inode', 'size_bytes', 'mtime_ns'])
def test_each_later_media_field_must_match_real_file(sample, hashes, field):
    source, binding = sample
    hashes.clear()
    altered = deepcopy(binding)
    if field == 'path':
        altered['media'][field] = str(source.with_name('other.mp4'))
    elif field == 'sha256':
        altered['media'][field] = '0' * 64
    else:
        altered['media'][field] += 1
    with pytest.raises(media.MediaFingerprintError) as error:
        with media.verified_source_bindings(source, {'first': binding, 'last': altered}):
            pytest.fail('mismatch entered body')
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'
    assert len(hashes) == 2


def test_all_equal_but_stale_bindings_rejected(sample):
    source, binding = sample
    changed_same_stat(source)
    with pytest.raises(media.MediaFingerprintError) as error:
        with media.verified_source_bindings(source, {'first': binding, 'second': binding}):
            pytest.fail('stale file entered body')
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'


def test_input_and_returned_copies_are_isolated(sample):
    source, binding = sample
    original = deepcopy(binding)
    group = {'first': binding, 'second': binding}
    with media.verified_source_bindings(source, group) as result:
        binding['media']['sha256'] = '0' * 64
        group.clear()
        assert result['first'] == original
        result['first']['media']['sha256'] = '1' * 64
        assert result['second'] == original
    assert binding['media']['sha256'] == '0' * 64


def test_return_mutation_cannot_disable_exit_check(sample):
    source, binding = sample
    with pytest.raises(media.MediaFingerprintError) as error:
        with media.verified_source_bindings(source, {'first': binding}) as result:
            changed_same_stat(source)
            result['first'] = media.create_source_binding(source)
    assert error.value.code == 'E_MEDIA_SOURCE_CHANGED'


def test_body_error_propagates_and_exit_hash_runs(sample, hashes):
    source, binding = sample
    hashes.clear()
    failure = RuntimeError('body failure')
    with pytest.raises(RuntimeError) as error:
        with media.verified_source_bindings(source, {'first': binding}):
            raise failure
    assert error.value is failure
    assert len(hashes) == 2
    assert hashes[0].closed


def test_exit_hash_error_propagates(sample, monkeypatch):
    source, binding = sample
    original = media._hash
    calls = []

    def fail_on_exit(stream):
        calls.append(stream)
        if len(calls) == 2:
            raise media.MediaFingerprintError('E_MEDIA_SOURCE_TIMEOUT', '核验超时')
        return original(stream)

    monkeypatch.setattr(media, '_hash', fail_on_exit)
    with pytest.raises(media.MediaFingerprintError) as error:
        with media.verified_source_bindings(source, {'first': binding}):
            pass
    assert error.value.code == 'E_MEDIA_SOURCE_TIMEOUT'
    assert calls[0].closed


def test_exit_change_rolls_back_real_database_transaction(sample, tmp_path):
    source, binding = sample
    database = Database(tmp_path / 'group.sqlite')
    try:
        with pytest.raises(media.MediaFingerprintError):
            with database.transaction() as transaction, media.verified_source_bindings(source, {'first': binding}):
                transaction.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
                                    ('session-group', 'receipt-group', 'digest', '{}', 'stamp'))
                changed_same_stat(source)
        assert database.query('SELECT * FROM agent_session_idempotency') == []
        assert not database.in_transaction
    finally:
        database.close()


def test_each_request_hashes_again(sample, hashes):
    source, binding = sample
    hashes.clear()
    for _ in range(2):
        with media.verified_source_bindings(source, {'first': binding}):
            pass
    assert len(hashes) == 4
    assert hashes[0] is not hashes[2]
    changed_same_stat(source)
    with pytest.raises(media.MediaFingerprintError):
        with media.verified_source_bindings(source, {'first': binding}):
            pytest.fail('new request reused stale result')
    assert len(hashes) == 5
