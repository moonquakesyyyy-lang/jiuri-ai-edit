"""真实视频素材与 SQLite 上的故事分镜剪辑适配。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from jiuri.story_draft_service import StoryDraftService
from jiuri.story_edit_plan import prepare_story_edit_plan


@pytest.fixture
def env(tmp_path, media):
    db = Database(tmp_path / 'story-edit.sqlite')
    settings = Settings(tmp_path / 'settings.json')
    assets = AssetStore(db, settings)
    imported = assets.import_paths([str(media['a'])])
    asset = imported['assets'][0]
    sessions = AgentSessionService(SimpleNamespace(db=db, settings=settings, assets=assets))
    sid = sessions.create_session('agent')['session']['session_id']
    sessions._store_manifest(sid, {'files': [asset]})
    content = {
        'title': '亲子共读', 'synopsis': '陪孩子读完一页',
        'episodes': [{'episode_id': 'ep', 'order': 0, 'title': '第一章'}],
        'characters': [{'character_id': 'parent', 'name': '家长'}],
        'scenes': [{'scene_id': 'desk', 'name': '书桌'}],
        'shots': [{'shot_id': f'shot-{i}', 'episode_id': 'ep', 'order': i,
                   'character_ids': ['parent'], 'scene_id': 'desk', 'duration_seconds': 1,
                   'source_asset_ids': [asset['asset_id']]} for i in range(3)],
    }
    drafts = StoryDraftService(sessions)
    drafts.save(sid, content, 0, 'story-create')
    args = {'base_story_revision': 1, 'base_plan_revision': 0, 'client_request_id': 'edit-create',
            'bindings': [{'shot_id': f'shot-{i}', 'asset_id': asset['asset_id'],
                          'source_start_seconds': i, 'source_end_seconds': i + 1} for i in range(3)]}
    try:
        yield SimpleNamespace(db=db, ss=sessions, sid=sid, asset=asset, drafts=drafts, content=content, args=args)
        assert db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0
        assert db.query_one('SELECT COUNT(*) AS n FROM agent_submission_intents')['n'] == 0
    finally:
        db.close()


def prepare(env, args=None):
    return prepare_story_edit_plan(env.ss, env.sid, args if args is not None else env.args, 'run-edit')


def test_three_shots_save_existing_plan_shape_and_story_binding(env):
    result = prepare(env)
    assert result['ready'] is True
    plan = result['plan']
    assert plan['revision'] == 1 and plan['generated_by'] == 'story_binding'
    assert plan['options']['target_duration_seconds'] == 3
    assert plan['options']['output_count'] == 1
    assert plan['options']['golden_three_seconds'] is False
    assert plan['options']['shuffle_shots'] is False
    assert plan['options']['micro_zoom'] is False
    assert [shot['timeline_start_seconds'] for shot in plan['shots']] == [0, 1, 2]
    assert env.ss.validate_plan(env.sid)['ok'] is True
    binding = plan['source']['story_binding']
    assert binding['story_revision'] == 1
    assert binding['story_id'] == env.drafts.get(env.sid)['story_id']
    assert [item['story_shot_id'] for item in binding['bindings']] == ['shot-0', 'shot-1', 'shot-2']
    assert env.ss.pending_confirmations(env.sid) == []


def test_missing_bindings_preserve_existing_plan_and_return_all_missing_shots(env):
    env.args['bindings'] = []
    result = prepare(env)
    assert result['ready'] is False and result['plan_unchanged'] is True
    assert {item['shot_id'] for item in result['requirements']} == {'shot-0', 'shot-1', 'shot-2'}
    assert env.ss.current_plan(env.sid) is None
    assert env.db.query_one('SELECT COUNT(*) AS n FROM agent_session_idempotency')['n'] == 0


def test_replace_requires_explicit_option_and_matching_plan_revision(env):
    first = prepare(env)['plan']
    args = {**env.args, 'client_request_id': 'replace', 'base_plan_revision': 1}
    result = prepare(env, args)
    assert result['ready'] is False
    assert result['requirements'][0]['code'] == 'PLAN_REPLACE_CONFIRMATION'
    assert env.ss.current_plan(env.sid) == first
    args['replace_existing_plan'] = True
    result = prepare(env, args)
    assert result['plan']['revision'] == 2
    assert result['plan']['plan_id'] == first['plan_id']


def test_idempotent_replay_returns_original_result_after_later_revisions(env):
    first = prepare(env)
    args = {**env.args, 'client_request_id': 'second', 'base_plan_revision': 1, 'replace_existing_plan': True}
    assert prepare(env, args)['plan']['revision'] == 2
    assert prepare(env) == first
    assert env.ss.current_plan(env.sid)['revision'] == 2
    assert len([event for event in env.ss.events(env.sid) if event['type'] == 'plan_proposed']) == 2
    args = deepcopy(env.args)
    args['options'] = {'width': 720, 'height': 1280}
    with pytest.raises(SessionError) as error:
        prepare(env, args)
    assert error.value.code == 'E_STORY_EDIT_IDEMPOTENCY' and error.value.status == 409


@pytest.mark.parametrize('version', ['story', 'plan'])
def test_stale_versions_reject_without_new_plan(env, version):
    if version == 'story':
        env.drafts.save(env.sid, {**env.content, 'title': '新故事版本'}, 1, 'story-update')
    else:
        env.ss._save_plan(env.sid, {'mode': 'shots', 'options': {}, 'shots': []}, '手改方案', 'manual')
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.status == 409
    assert env.db.query_one('SELECT COUNT(*) AS n FROM agent_session_idempotency')['n'] == 0


@pytest.mark.parametrize('start,end,code', [(-1, 0, 'STORY_SOURCE_RANGE'), (0, 4.1, 'STORY_SOURCE_RANGE'),
                                         (1, 1, 'STORY_SOURCE_RANGE'), (0, .05, 'STORY_SOURCE_RANGE'),
                                         (0, 1.1, 'STORY_DURATION_MISMATCH')])
def test_invalid_ranges_return_preparation_conditions(env, start, end, code):
    env.args['bindings'][0].update(source_start_seconds=start, source_end_seconds=end)
    result = prepare(env)
    assert result['ready'] is False
    assert any(item['shot_id'] == 'shot-0' and item['code'] == code for item in result['requirements'])
    assert env.ss.current_plan(env.sid) is None


@pytest.mark.parametrize('value', [float('nan'), float('inf'), True, '1'])
def test_nonfinite_or_non_numeric_binding_is_rejected(env, value):
    env.args['bindings'][0]['source_end_seconds'] = value
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.code == 'E_STORY_EDIT_BINDINGS'
    assert env.ss.current_plan(env.sid) is None


def test_source_asset_must_be_explicitly_linked_to_story_shot(env):
    content = deepcopy(env.content)
    content['shots'][0]['source_asset_ids'] = []
    env.drafts.save(env.sid, content, 1, 'unlink')
    env.args['base_story_revision'] = 2
    result = prepare(env)
    assert result['ready'] is False
    assert result['requirements'][0]['code'] == 'STORY_SOURCE_REQUIRED'


def test_source_asset_must_still_belong_to_current_session_manifest(env):
    env.ss._store_manifest(env.sid, {'files': []})
    result = prepare(env)
    assert result['ready'] is False
    assert {item['code'] for item in result['requirements']} == {'STORY_ASSET_SCOPE'}


def test_live_asset_duration_overrides_stale_manifest(env):
    env.db.execute('UPDATE assets SET duration=0.5 WHERE asset_id=?', (env.asset['asset_id'],))
    result = prepare(env)
    assert result['ready'] is False
    assert all(item['code'] == 'STORY_SOURCE_RANGE' for item in result['requirements'])


def test_deleted_or_nonvideo_asset_is_not_ready(env):
    env.db.execute('UPDATE assets SET video_codec=? WHERE asset_id=?', ('', env.asset['asset_id']))
    result = prepare(env)
    assert result['ready'] is False
    assert {item['code'] for item in result['requirements']} == {'STORY_VIDEO_REQUIRED'}


def test_plan_event_failure_rolls_back_plan_head_and_idempotency(env, monkeypatch):
    original = env.ss.append_event

    def fail_event(sid, run_id, event_type, payload):
        original(sid, run_id, event_type, payload)
        if event_type == 'plan_proposed':
            raise RuntimeError('模拟事件写入失败')

    monkeypatch.setattr(env.ss, 'append_event', fail_event)
    with pytest.raises(RuntimeError, match='事件写入'):
        prepare(env)
    assert env.ss.current_plan(env.sid) is None
    assert env.ss._row(env.sid)['plan_revision'] == 0
    assert env.db.query_one('SELECT COUNT(*) AS n FROM agent_session_idempotency')['n'] == 0
    assert not any(event['type'] == 'plan_proposed' for event in env.ss.events(env.sid))


def test_unknown_and_duplicate_bindings_are_rejected(env):
    env.args['bindings'][0]['shot_id'] = 'unknown'
    result = prepare(env)
    assert result['ready'] is False
    assert {item['code'] for item in result['requirements']} >= {'STORY_SHOT_UNKNOWN', 'STORY_BINDING_REQUIRED'}
    env.args['bindings'][0]['shot_id'] = 'shot-1'
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.code == 'E_STORY_EDIT_BINDINGS'


def test_explicit_output_options_only_and_defaults_not_previous_plan(env):
    env.args['options'] = {'width': 720, 'height': 1280, 'fps': 24}
    result = prepare(env)
    assert result['ready'] is True
    assert result['plan']['options']['width'] == 720
    assert result['plan']['options']['fps'] == 24
    invalid = {**env.args, 'options': {'output_count': 2}, 'client_request_id': 'invalid'}
    with pytest.raises(SessionError) as error:
        prepare(env, invalid)
    assert error.value.code == 'E_STORY_EDIT_OPTIONS'


def test_replay_stays_bound_to_original_story_revision(env):
    first = prepare(env)
    env.drafts.save(env.sid, {**env.content, 'title': '下一故事版本'}, 1, 'next-story')
    replay = prepare(env)
    assert replay == first
    assert replay['story_revision'] == 1
    assert env.drafts.get(env.sid)['revision'] == 2
    assert env.ss.current_plan(env.sid)['revision'] == 1


def test_cross_session_uses_its_own_story_and_idempotency_scope(env):
    prepare(env)
    other = env.ss.create_session('agent')['session']['session_id']
    args = {**env.args, 'base_story_revision': 0}
    result = prepare_story_edit_plan(env.ss, other, args)
    assert result['ready'] is False and result['story_id'] == ''
    assert result['requirements'][0]['code'] == 'STORY_REQUIRED'
    assert env.ss.current_plan(other) is None


def test_story_order_drives_plan_independently_of_binding_list_order(env):
    content = deepcopy(env.content)
    content['episodes'].append({'episode_id': 'first', 'order': 1, 'title': '后章'})
    content['shots'][0]['episode_id'] = 'first'
    content['shots'].reverse()
    env.drafts.save(env.sid, content, 1, 'reorder-story')
    env.args['base_story_revision'] = 2
    env.args['bindings'].reverse()
    result = prepare(env)
    assert result['ready'] is True
    assert [item['story_shot_id'] for item in result['story_binding']['bindings']] == ['shot-1', 'shot-2', 'shot-0']


def test_missing_physical_file_returns_conditions_without_plan(env, monkeypatch):
    from jiuri.engine.ffmpeg import EngineError

    def missing(asset_id):
        raise EngineError('E_ASSET_MISSING', '素材文件已删除')

    monkeypatch.setattr(env.ss.ctx.assets, 'require', missing)
    result = prepare(env)
    assert result['ready'] is False
    assert {item['code'] for item in result['requirements']} == {'STORY_ASSET_MISSING'}
    assert env.ss.current_plan(env.sid) is None


def test_story_change_between_initial_read_and_transaction_is_detected(env, monkeypatch):
    original = env.ss._story_drafts
    calls = 0

    def changing_service():
        nonlocal calls
        calls += 1
        if calls == 2:
            env.drafts.save(env.sid, {**env.content, 'title': '并发新版本'}, 1, 'concurrent-story')
        return original()

    monkeypatch.setattr(env.ss, '_story_drafts', changing_service)
    with pytest.raises(SessionError) as error:
        prepare(env)
    assert error.value.code == 'E_STORY_REVISION_CONFLICT'
    assert env.ss.current_plan(env.sid) is None
