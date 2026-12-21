"""中文 SRT 与真实素材、SQLite 字幕修订测试。"""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
import srt

from jiuri.agent_session_service import AgentSessionService
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.subtitle_document import (
    MAX_CUES, MAX_DOCUMENT_BYTES, SubtitleDocumentError, SubtitleDocumentService,
    compose_srt, normalize_cues, parse_srt,
)


def cues():
    return [{'cue_id': 'reading-1', 'start': 0, 'end': 1, 'text': '一起读一页\n从今天开始。'},
            {'cue_id': 'reading-2', 'start': 1, 'end': 2.5, 'text': '孩子自己读完了。'}]


def test_chinese_multiline_roundtrip_and_custom_ids_preserved():
    raw = cues()
    original = deepcopy(raw)
    composed = compose_srt(raw, 4)
    parsed = parse_srt(composed, 4)
    assert raw == original
    assert [item['text'] for item in parsed] == [item['text'] for item in raw]
    assert [(item['start'], item['end']) for item in parsed] == [(0, 1), (1, 2.5)]
    assert [item['cue_id'] for item in normalize_cues(raw, 4)] == ['reading-1', 'reading-2']
    assert parse_srt(composed, 4) == parsed


def test_library_parser_and_composer_are_used(monkeypatch):
    parsed_calls, composed_calls = [], []
    original_parse, original_compose = srt.parse, srt.compose

    def parse(*args, **kwargs):
        parsed_calls.append(kwargs)
        return original_parse(*args, **kwargs)

    def compose(*args, **kwargs):
        composed_calls.append(kwargs)
        return original_compose(*args, **kwargs)

    monkeypatch.setattr(srt, 'parse', parse)
    monkeypatch.setattr(srt, 'compose', compose)
    assert len(parse_srt(compose_srt(cues(), 4), 4)) == 2
    assert parsed_calls == [{'ignore_errors': False}]
    assert composed_calls[0]['reindex'] is False


def test_bom_crlf_nul_and_adjacent_cues():
    text = '\ufeff1\r\n00:00:00,000 --> 00:00:01,000\r\n共\x00读\r\n\r\n2\r\n00:00:01,000 --> 00:00:02,000\r\n第二行\r\n'
    parsed = parse_srt(text, 2)
    assert [cue['text'] for cue in parsed] == ['共读', '第二行']
    assert normalize_cues([{'start': 0, 'end': 1, 'text': 'a\x00b'}], 1)[0]['text'] == 'ab'
    assert parse_srt('  ', 1) == []
    assert compose_srt([], 1) == ''


@pytest.mark.parametrize('text', ['随便写的字幕', '1\n00:00:aa --> 00:00:02,000\n内容',
                                '文件头损坏\n1\n00:00:00,000 --> 00:00:01,000\n内容',
                                '1\n00:00:00,000 --> 00:00:01,000 X1:1\n内容'])
def test_malformed_srt_reports_clear_error(text):
    with pytest.raises(SubtitleDocumentError) as error:
        parse_srt(text, 4)
    assert error.value.code == 'E_SUBTITLE_SRT'


def test_srt_library_tolerates_missing_index_and_internal_blank_line():
    parsed = parse_srt('00:00:00,000 --> 00:00:01,000\n第一行\n\n第二行', 4)
    assert parsed[0]['text'] == '第一行\n\n第二行'


@pytest.mark.parametrize('field,value', [('start', float('nan')), ('end', float('inf')), ('start', True),
                                      ('end', '1'), ('start', -1), ('end', 0), ('end', 4.051)])
def test_invalid_timestamps_rejected(field, value):
    raw = [cues()[0]]
    raw[0][field] = value
    with pytest.raises(SubtitleDocumentError):
        normalize_cues(raw, 4)


def test_duration_tolerance_and_overlap_order_contract():
    assert normalize_cues([{'start': 0, 'end': 4.05, 'text': '结束'}], 4)[0]['end'] == 4.05
    for raw in ([{'start': 1, 'end': 2, 'text': 'a'}, {'start': 0, 'end': 1, 'text': 'b'}],
                [{'start': 0, 'end': 2, 'text': 'a'}, {'start': 1, 'end': 3, 'text': 'b'}]):
        with pytest.raises(SubtitleDocumentError) as error:
            normalize_cues(raw, 4)
        assert error.value.code == 'E_SUBTITLE_OVERLAP'


@pytest.mark.parametrize('value', [0, -1, float('nan'), float('inf'), '4', True])
def test_invalid_asset_duration_rejected(value):
    with pytest.raises(SubtitleDocumentError) as error:
        normalize_cues([], value)
    assert error.value.code == 'E_SUBTITLE_DURATION'


@pytest.mark.parametrize('change', [{'cue_id': ''}, {'cue_id': 'a b'}, {'cue_id': 'x' * 129},
                                   {'text': '\x00'}, {'text': 1}, {'token': 'secret'}])
def test_cue_shape_and_text_limits(change):
    raw = [{**cues()[0], **change}]
    with pytest.raises(SubtitleDocumentError):
        normalize_cues(raw, 4)


def test_duplicate_ids_and_limits():
    raw = cues()
    raw[1]['cue_id'] = raw[0]['cue_id']
    with pytest.raises(SubtitleDocumentError):
        normalize_cues(raw, 4)
    with pytest.raises(SubtitleDocumentError):
        normalize_cues([{'start': i, 'end': i + 1, 'text': 'a'} for i in range(MAX_CUES + 1)], MAX_CUES + 1)
    with pytest.raises(SubtitleDocumentError) as error:
        parse_srt('长' * (MAX_DOCUMENT_BYTES // 3 + 1), 4)
    assert error.value.code == 'E_SUBTITLE_SIZE'
    with pytest.raises(SubtitleDocumentError):
        normalize_cues([{'start': 0, 'end': 1, 'text': 'a' * 32001}], 4)


def test_ass_markup_is_preserved_as_text_and_never_executed():
    text = r'{\pos(10,10)}<b>阅读</b>'
    raw = [{'cue_id': 'markup', 'start': 0, 'end': 1, 'text': text}]
    assert normalize_cues(raw, 4)[0]['text'] == text
    assert parse_srt(compose_srt(raw, 4), 4)[0]['text'] == text


def test_dialogue_with_arrow_keeps_plain_text():
    raw = [{'start': 0, 'end': 1, 'text': '阅读 --> 思考'}]
    assert parse_srt(compose_srt(raw, 4), 4)[0]['text'] == raw[0]['text']


def test_submillisecond_cue_does_not_silently_export_invalid_range():
    with pytest.raises(SubtitleDocumentError) as error:
        compose_srt([{'start': 0, 'end': .0001, 'text': '字'}], 1)
    assert error.value.code == 'E_SUBTITLE_PRECISION'


@pytest.fixture
def env(tmp_path, media):
    db = Database(tmp_path / 'subtitles.sqlite')
    settings = Settings(tmp_path / 'settings.json')
    assets = AssetStore(db, settings)
    imported = assets.import_paths([str(media['a']), str(media['b'])])['assets']
    ss = AgentSessionService(SimpleNamespace(db=db, settings=settings, assets=assets))
    sid = ss.create_session('agent')['session']['session_id']
    ss._store_manifest(sid, {'files': imported})
    try:
        yield SimpleNamespace(db=db, ss=ss, sid=sid, assets=imported, service=SubtitleDocumentService(ss))
        assert db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0
    finally:
        db.close()


def save(env, raw=None, base=0, request='first', asset_id=None):
    return env.service.save(env.sid, asset_id or env.assets[0]['asset_id'], raw if raw is not None else cues(),
                            base, request, run_id='subtitle-run')


def test_save_read_reopen_event_summary_and_original_media_untouched(env):
    from pathlib import Path
    path = Path(env.assets[0]['path'])
    before = path.read_bytes()
    assert env.service.get(env.sid) is None
    first = save(env)
    assert first['revision'] == 1 and first['asset_id'] == env.assets[0]['asset_id']
    assert env.service.get(env.sid) == first
    assert SubtitleDocumentService(AgentSessionService(env.ss.ctx)).get(env.sid) == first
    event = [event for event in env.ss.events(env.sid) if event['type'] == 'subtitle_draft_updated'][0]
    assert event['payload']['cue_count'] == 2
    assert 'cues' not in event['payload'] and '一起读' not in json.dumps(event, ensure_ascii=False)
    assert path.read_bytes() == before


def test_revision_history_conflict_and_idempotent_replay(env):
    first = save(env)
    modified = cues()
    modified[0]['text'] = '更新字幕'
    second = save(env, modified, 1, 'second')
    assert second['revision'] == 2 and second['document_id'] == first['document_id']
    assert env.service.get(env.sid, 1) == first
    assert save(env) == first
    assert env.service.get(env.sid) == second
    with pytest.raises(SubtitleDocumentError) as error:
        save(env, modified, 1, 'stale')
    assert error.value.code == 'E_SUBTITLE_REVISION_CONFLICT'
    with pytest.raises(SubtitleDocumentError) as error:
        save(env, modified, 0, 'first')
    assert error.value.code == 'E_SUBTITLE_IDEMPOTENCY'
    assert len([event for event in env.ss.events(env.sid) if event['type'] == 'subtitle_draft_updated']) == 2


def test_asset_scope_lock_and_other_session_history(env):
    save(env)
    with pytest.raises(SubtitleDocumentError) as error:
        save(env, base=1, request='change-asset', asset_id=env.assets[1]['asset_id'])
    assert error.value.code == 'E_SUBTITLE_ASSET_LOCKED'
    other = env.ss.create_session('agent')['session']['session_id']
    assert env.service.get(other) is None
    with pytest.raises(SubtitleDocumentError) as error:
        env.service.get(other, 1)
    assert error.value.code == 'E_SUBTITLE_NOT_FOUND'
    with pytest.raises(SubtitleDocumentError) as error:
        env.service.save(other, env.assets[0]['asset_id'], cues(), 0, 'outside')
    assert error.value.code == 'E_SUBTITLE_ASSET'


def test_current_live_asset_duration_checked_and_failed_save_preserves_head(env):
    first = save(env)
    env.db.execute('UPDATE assets SET duration=0.5 WHERE asset_id=?', (env.assets[0]['asset_id'],))
    with pytest.raises(SubtitleDocumentError) as error:
        save(env, cues(), 1, 'too-long')
    assert error.value.code == 'E_SUBTITLE_RANGE'
    assert env.service.get(env.sid) == first
    assert save(env) == first


def test_event_failure_rolls_back_revision_head_and_idempotency(env, monkeypatch):
    original = env.ss.append_event

    def fail(sid, run_id, event_type, payload):
        original(sid, run_id, event_type, payload)
        if event_type == 'subtitle_draft_updated':
            raise RuntimeError('事件写入失败')

    monkeypatch.setattr(env.ss, 'append_event', fail)
    with pytest.raises(RuntimeError, match='事件写入'):
        save(env)
    assert env.service.get(env.sid) is None
    assert env.db.query_one('SELECT COUNT(*) AS n FROM agent_session_subtitle_revisions')['n'] == 0
    assert not any(event['type'] == 'subtitle_draft_updated' for event in env.ss.events(env.sid))


def test_read_does_not_acquire_database_write_transaction(env, monkeypatch):
    first = save(env)

    def forbidden():
        raise AssertionError('读取不应开始写事务')

    monkeypatch.setattr(env.db, 'transaction', forbidden)
    assert env.service.get(env.sid) == first
    assert env.service.get(env.sid, 1) == first


def test_concurrent_save_with_same_base_has_one_winner(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)

    def attempt(index):
        barrier.wait(timeout=5)
        try:
            return save(env, request=f'parallel-{index}')
        except SubtitleDocumentError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [0, 1]))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert [result.code for result in results if isinstance(result, SubtitleDocumentError)] == ['E_SUBTITLE_REVISION_CONFLICT']
    assert env.service.get(env.sid)['revision'] == 1
    assert env.db.query_one('SELECT COUNT(*) AS n FROM agent_session_subtitle_revisions')['n'] == 1


@pytest.mark.parametrize('base,request_id', [(True, 'x'), (-1, 'x'), ('0', 'x'), (0, ''), (0, 'a b')])
def test_save_request_shape_is_strict(env, base, request_id):
    with pytest.raises(SubtitleDocumentError):
        save(env, base=base, request=request_id)
