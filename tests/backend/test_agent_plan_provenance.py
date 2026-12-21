"""Plan provenance follows the server execution path and survives persistence."""
from copy import deepcopy
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from agent_harness import new_session, tool
from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.config import Settings
from jiuri.db import Database
from test_creation_flow_safety import creation
from tests.backend.conftest import make_clip


@pytest.fixture
def provenance(tmp_path):
    db = Database(tmp_path / 'provenance.sqlite')
    settings = Settings(tmp_path / 'settings.json')
    context = SimpleNamespace(db=db, settings=settings, assets=AssetStore(db, settings))
    sessions = AgentSessionService(context)
    sid = sessions.create_session('agent', output_dir=str(tmp_path / 'outputs'))['session']['session_id']
    sessions._store_manifest(sid, {'files': [
        {'asset_id': 'asset-local', 'name': 'local.mp4', 'duration': 8,
         'width': 320, 'height': 256, 'fps': 15, 'has_audio': False}]})
    shots = [{'asset_id': 'asset-local', 'source_start_seconds': 1, 'source_end_seconds': 4}]
    args = {'mode': 'shots', 'options': {'target_duration_seconds': 3}, 'shots': shots}
    try:
        yield SimpleNamespace(ss=sessions, db=db, sid=sid, shots=shots, args=args)
    finally:
        db.close()


def assert_provenance(env, plan, expected):
    assert plan['generated_by'] == expected
    assert plan['source']['generated_by'] == expected
    assert env.ss.current_plan(env.sid) == plan
    assert env.ss.plan_at(env.sid, plan['revision']) == plan
    assert env.ss.plan_history(env.sid)[0]['generated_by'] == expected
    row = env.db.query_one('SELECT generated_by,plan FROM agent_session_plans '
                           'WHERE session_id=? AND plan_revision=?', (env.sid, plan['revision']))
    assert row['generated_by'] == expected
    assert json.loads(row['plan']) == plan
    event = [item for item in env.ss.events(env.sid) if item['type'] == 'plan_proposed'][-1]
    assert event['payload']['generated_by'] == expected
    assert not env.ss.pending_confirmations(env.sid)
    assert not env.db.query('SELECT * FROM tasks')
    assert not env.db.query('SELECT * FROM agent_submission_intents')


def test_direct_shot_table_defaults_to_manual(provenance):
    env = provenance
    original = deepcopy(env.shots)
    plan = env.ss.build_plan(env.sid, 'shots', env.args['options'], proposed_shots=env.shots)
    assert_provenance(env, plan, 'manual')
    assert plan['source']['note'] == '手工提交镜头表；服务端已校验素材 ID、区间与目标时长'
    assert plan['rationale'] == '根据手工提交的镜头表生成方案'
    assert env.shots == original


@pytest.mark.parametrize('origin', ['internal', 'ui', 'script', 'manual'])
def test_tool_shot_table_uses_manual_provenance(provenance, origin):
    env = provenance
    result = env.ss.call_tool(env.sid, 'propose_plan', env.args, origin=origin)
    assert result['ok'], result
    assert result['result']['validation']['ok']
    assert_provenance(env, result['result']['plan'], 'manual')


def test_model_tool_path_records_model_provenance(provenance):
    env = provenance
    env.args['rationale'] = '按清单选择素材第一段'
    intent = {'mode': 'shots', 'options': {}}
    feedback = env.ss._run_model_tools(env.sid, 'run-model', '生成逐镜方案', intent,
                                      [{'tool': 'propose_plan', 'args': env.args}])
    assert feedback['ok'], feedback
    plan = env.ss.current_plan(env.sid)
    assert_provenance(env, plan, 'model')
    assert plan['rationale'] == env.args['rationale']
    assert '模型依据当前素材元数据提出' in plan['source']['note']


@pytest.mark.parametrize('origin', ['manual', 'ui', 'internal', 'model'])
def test_distribution_without_shot_table_is_rules(provenance, origin):
    env = provenance
    result = env.ss.call_tool(env.sid, 'propose_plan',
                              {'mode': 'shots', 'options': env.args['options']}, origin=origin)
    assert result['ok'], result
    assert_provenance(env, result['result']['plan'], 'rules')


@pytest.mark.parametrize('field,value', [
    ('generated_by', 'model'), ('origin', 'model'), ('source', {'generated_by': 'model'}),
])
def test_tool_rejects_client_provenance_fields(provenance, field, value):
    env = provenance
    with pytest.raises(SessionError) as caught:
        env.ss.call_tool(env.sid, 'propose_plan', {**env.args, field: value}, origin='ui')
    assert caught.value.code == 'E_TOOL_ARGS'
    assert env.ss.current_plan(env.sid) is None


def test_shot_metadata_cannot_override_server_provenance(provenance):
    env = provenance
    env.shots[0].update(generated_by='model', origin='model', source={'generated_by': 'model'})
    result = env.ss.call_tool(env.sid, 'propose_plan', env.args, origin='ui')
    assert result['ok'], result
    plan = result['result']['plan']
    assert_provenance(env, plan, 'manual')
    assert not {'generated_by', 'origin', 'source'} & plan['shots'][0].keys()


@pytest.mark.parametrize('origin,code', [('ui', 'E_PLAN_INVALID'), ('model', 'E_MODEL_PLAN')])
@pytest.mark.parametrize('shots', [[], [None], [{'asset_id': 'foreign'}],
    [{'asset_id': 'asset-local', 'start': 'invalid', 'end': 3}],
    [{'asset_id': 'asset-local', 'start': 0, 'end': 20}]])
def test_invalid_shots_keep_source_appropriate_errors(provenance, origin, code, shots):
    env = provenance
    result = env.ss.call_tool(env.sid, 'propose_plan', {**env.args, 'shots': shots}, origin=origin)
    assert not result['ok']
    assert result['result']['code'] == code
    assert env.ss.current_plan(env.sid) is None
    assert not env.ss.plan_history(env.sid)


@pytest.mark.parametrize('name,patch', [
    ('apply_plan_patch', {'options_patch': {'fps': 15}}),
    ('edit_shots', {'operations': [{'op': 'retime', 'shot_index': 0,
                                   'source_start_seconds': 2, 'source_end_seconds': 5}]}),
])
def test_manual_revision_updates_both_provenance_fields(provenance, name, patch):
    env = provenance
    original = env.ss.build_plan(env.sid, 'shots', env.args['options'],
                                 proposed_shots=env.shots, origin='model')
    result = env.ss.call_tool(env.sid, name, {'base_plan_revision': 1, **patch}, origin='ui')
    assert result['ok'], result
    plan = result['result']['plan']
    assert plan['revision'] == 2
    assert plan['generated_by'] == plan['source']['generated_by'] == 'manual'
    assert env.ss.plan_at(env.sid, 1) == original
    assert original['source']['generated_by'] == 'model'


@pytest.mark.parametrize('generated_by,binding_name', [
    ('reference_binding', 'reference_binding'), ('precut', 'precut_binding'),
    ('story_binding', 'story_binding'),
])
def test_save_preserves_specialized_plan_sources(provenance, generated_by, binding_name):
    env = provenance
    plan = env.ss.build_plan(env.sid, 'shots', env.args['options'], proposed_shots=env.shots)
    plan['source'] = {'generated_by': generated_by, binding_name: {'revision': 1}}
    original = deepcopy(plan)
    saved = env.ss._save_plan(env.sid, plan, '绑定已核对', generated_by)
    assert saved['generated_by'] == saved['source']['generated_by'] == generated_by
    assert saved['source'][binding_name] == {'revision': 1}
    assert plan == original


@pytest.mark.parametrize('valid', [True, False])
def test_sentence_binding_validation_becomes_plan_check(provenance, monkeypatch, valid):
    env = provenance
    plan = env.ss.build_plan(env.sid, 'shots', env.args['options'], proposed_shots=env.shots)
    plan['source']['sentence_binding'] = {'revision': 1}
    calls = []
    module = ModuleType('jiuri.sentence_edit')

    def validate_binding(sessions, sid, candidate):
        calls.append((sessions, sid, candidate))
        if not valid:
            raise SessionError('E_SENTENCE_BINDING', '选段文档已更新', 409)

    module.validate_binding = validate_binding
    monkeypatch.setitem(sys.modules, 'jiuri.sentence_edit', module)
    checked = env.ss.validate_plan(env.sid, plan)
    assert calls == [(env.ss, env.sid, plan)]
    check = next(item for item in checked['checks'] if item['name'] == 'sentence_binding')
    assert check['ok'] is valid
    assert checked['ok'] is valid
    if not valid:
        assert '选段文档已更新' in checked['blockers']


def test_http_origin_is_server_owned(service, api, tmp_path):
    source = make_clip(tmp_path / 'materials' / 'clip.mp4', 3, '320x256', audio=False)
    sid = new_session(api, material_root=str(source.parent))
    status, scan, _ = tool(api, sid, 'inspect_materials')
    assert status == 200, scan
    args = {'mode': 'shots', 'options': {'target_duration_seconds': 2}, 'shots': [
        {'asset_id': scan['result']['assets'][0]['asset_id'], 'start': 0, 'end': 2}]}
    status, response, _ = api.post(f'/api/v1/agent/sessions/{sid}/tools/propose_plan',
                                  {'args': args, 'origin': 'model', 'generated_by': 'model'})
    assert status == 200, response
    plan = response['result']['plan']
    assert plan['generated_by'] == plan['source']['generated_by'] == 'manual'
    for field in ('origin', 'generated_by', 'source'):
        status, rejected, _ = tool(api, sid, 'propose_plan', {**args, field: 'model'})
        assert status == 422, rejected
        assert rejected['detail']['code'] == 'E_TOOL_ARGS'
    assert service.ctx.agent_sessions.current_plan(sid)['revision'] == 1


@pytest.mark.parametrize('change', ['revision', 'file', 'shots', 'session'])
def test_real_sentence_binding_blocks_stale_execution(creation, change):
    from jiuri.sentence_edit import SentenceEditService

    sessions, sid = creation.sessions, creation.sid
    sentences = SentenceEditService(sessions)
    text = '1\n00:00:01,000 --> 00:00:03,000\n翻页阅读\n'
    document = sentences.save(sid, 'asset-safety',
                               {'text': text, 'base_revision': 0, 'client_request_id': 'save-source'})
    result = sentences.plan(sid, {
        'selection_version': sentences.snapshot(sid)['selection_version'],
        'base_plan_revision': 0, 'client_request_id': 'sentence-plan',
        'selections': [{'asset_id': 'asset-safety', 'revision': document['revision'],
                        'cue_id': document['cues'][0]['cue_id']}]})
    plan = result['plan']
    assert plan['generated_by'] == plan['source']['generated_by'] == 'manual'
    assert sessions.validate_plan(sid)['ok']
    if change == 'revision':
        sentences.save(sid, 'asset-safety',
                       {'text': text, 'base_revision': 1, 'client_request_id': 'update-source'})
    elif change == 'file':
        creation.root.joinpath('synthetic-source.mp4').write_bytes(b'updated source')
    else:
        if change == 'shots':
            plan['shots'][0]['source_start_seconds'] = 1.5
        else:
            plan['source']['sentence_binding']['session_id'] = 'foreign-session'
        sessions.db.execute('UPDATE agent_session_plans SET plan=? '
                            'WHERE session_id=? AND plan_revision=?',
                            (json.dumps(plan), sid, plan['revision']))
    checked = sessions.validate_plan(sid)
    assert not checked['ok']
    assert any(item['name'] == 'sentence_binding' and not item['ok'] for item in checked['checks'])
    for name in ('render_preview', 'start_render'):
        blocked = sessions.call_tool(sid, name, {'explicit': True} if name == 'render_preview' else {},
                                     origin='ui')
        assert not blocked['ok'], blocked
        assert blocked['result']['code'] == 'E_PLAN_INVALID'
    assert not sessions.pending_confirmations(sid)
    assert not sessions.db.query('SELECT * FROM tasks')
    assert not sessions.db.query('SELECT * FROM agent_submission_intents')
