"""故事草稿经过真实会话 API、SQLite 与 smolagents 的集成检查。"""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from agent_harness import new_session, tool, wait_run
from jiuri.agent_tool_registry import TOOLS, decision_schema


def family_reading_story():
    return {
        'schema_version': 1, 'title': '一起读一页', 'synopsis': '家长陪孩子读完一页图书。',
        'audience': '小学生家庭', 'purpose': '图书阅读情境', 'style': '温暖日常',
        'script': '孩子遇到难句，家长陪读，孩子独立读完一页。',
        'episodes': [{'episode_id': 'reading', 'order': 0, 'title': '共读', 'content': '从一页开始。'}],
        'characters': [{'character_id': 'parent', 'name': '家长', 'appearance': '蓝色上衣'},
                       {'character_id': 'child', 'name': '孩子', 'appearance': '白色上衣'}],
        'scenes': [{'scene_id': 'desk', 'name': '书桌', 'description': '窗边书桌'}],
        'shots': [dict(shot_id=f'shot-{index}', episode_id='reading', order=index,
                       character_ids=['parent', 'child'], scene_id='desk', duration_seconds=10,
                       visual_prompt=text, video_prompt='镜头缓慢推进', dialogue='一起读这一页。',
                       voiceover='', continuity='同一书桌与衣着', source_asset_ids=[])
                  for index, text in enumerate(['孩子打开图书', '家长陪读难句', '孩子读完一页'])],
    }


def save_args(content=None, base=0, request_id='create-reading'):
    return {'content': content or family_reading_story(), 'base_revision': base,
            'client_request_id': request_id, 'source_text': '家长与孩子共同阅读图书'}


@pytest.fixture
def story_session(service, api, monkeypatch):
    submitted = []

    def reject_render(request):
        submitted.append(request)
        raise AssertionError('文字草稿不应提交渲染')

    monkeypatch.setattr(service.ctx.manager, 'create', reject_render)
    sid = new_session(api)
    yield sid
    assert submitted == []
    assert service.ctx.db.query_one('SELECT COUNT(*) AS n FROM tasks')['n'] == 0
    assert service.ctx.db.query_one('SELECT COUNT(*) AS n FROM agent_submission_intents')['n'] == 0


def test_prepare_snapshot_read_validate_and_session_service_reopen(service, api, story_session):
    sid = story_session
    status, saved, _ = tool(api, sid, 'prepare_story_draft', save_args())
    assert status == 200, saved
    draft = saved['result']['story_draft']
    assert draft['session_id'] == sid and draft['revision'] == 1
    assert sum(shot['duration_seconds'] for shot in draft['content']['shots']) == 30
    status, snapshot, _ = api.get(f'/api/v1/agent/sessions/{sid}')
    assert status == 200 and snapshot['story_draft'] == draft
    status, read, _ = tool(api, sid, 'get_story_draft', {})
    assert status == 200 and read['result']['story_draft'] == draft
    status, checked, _ = tool(api, sid, 'validate_story_draft', {'revision': 1})
    assert status == 200 and checked['result']['valid'] is True
    assert checked['result']['issues'] == []
    from jiuri.agent_session_service import AgentSessionService
    reopened = AgentSessionService(service.ctx)
    assert reopened.get_session(sid)['story_draft'] == draft


def test_revision_conflict_replay_and_history_preserve_current_head(service, api, story_session):
    sid = story_session
    original_args = save_args()
    status, first, _ = tool(api, sid, 'prepare_story_draft', original_args)
    assert status == 200
    revised = family_reading_story()
    revised['shots'][1]['video_prompt'] = '定机拍摄家长指向难句'
    status, second, _ = tool(api, sid, 'update_story_draft', save_args(revised, 1, 'update-reading'))
    assert status == 200 and second['result']['story_draft']['revision'] == 2
    status, stale, _ = tool(api, sid, 'update_story_draft', save_args(revised, 1, 'stale-reading'))
    assert status == 422 and stale['detail']['code'] == 'E_STORY_REVISION_CONFLICT'
    status, replay, _ = tool(api, sid, 'prepare_story_draft', original_args)
    assert status == 200
    assert replay['result']['story_draft']['revision'] == 1
    status, historical, _ = tool(api, sid, 'get_story_draft', {'revision': 1})
    assert status == 200 and historical['result']['story_draft']['content'] == first['result']['story_draft']['content']
    status, current, _ = tool(api, sid, 'get_story_draft', {})
    assert status == 200 and current['result']['story_draft']['revision'] == 2
    assert current['result']['story_draft']['content']['shots'][1]['video_prompt'] == revised['shots'][1]['video_prompt']
    assert service.ctx.db.query_one('SELECT COUNT(*) AS n FROM agent_session_story_revisions WHERE session_id=?', (sid,))['n'] == 2
    events = service.ctx.agent_sessions.events(sid)
    assert len([event for event in events if event['type'] == 'story_draft_updated']) == 2


def test_idempotency_content_change_is_rejected_without_new_revision(api, story_session):
    sid = story_session
    status, _, _ = tool(api, sid, 'prepare_story_draft', save_args())
    assert status == 200
    changed = family_reading_story()
    changed['title'] = '另一标题'
    status, conflict, _ = tool(api, sid, 'prepare_story_draft', save_args(changed))
    assert status == 422 and conflict['detail']['code'] == 'E_STORY_IDEMPOTENCY'
    _, current, _ = tool(api, sid, 'get_story_draft', {})
    assert current['result']['story_draft']['content']['title'] == '一起读一页'


def test_cross_session_cannot_read_another_story_or_choose_session_in_args(api, story_session):
    sid = story_session
    assert tool(api, sid, 'prepare_story_draft', save_args())[0] == 200
    other = new_session(api)
    status, empty, _ = tool(api, other, 'get_story_draft', {})
    assert status == 200 and empty['result']['story_draft'] is None
    status, missing, _ = tool(api, other, 'get_story_draft', {'revision': 1})
    assert status == 422 and missing['detail']['code'] == 'E_STORY_NOT_FOUND'
    status, rejected, _ = tool(api, other, 'get_story_draft', {'session_id': sid, 'revision': 1})
    assert status == 422 and rejected['detail']['code'] == 'E_TOOL_ARGS'


def test_invalid_reference_and_foreign_asset_preserve_saved_document(api, story_session):
    sid = story_session
    assert tool(api, sid, 'prepare_story_draft', save_args())[0] == 200
    for error_code, field, value in [('E_STORY_REFERENCE', 'scene_id', 'foreign-scene'),
                                      ('E_STORY_ASSET', 'source_asset_ids', ['foreign-asset'])]:
        content = family_reading_story()
        content['shots'][0][field] = value
        status, failed, _ = tool(api, sid, 'update_story_draft', save_args(content, 1, field))
        assert status == 422 and failed['detail']['code'] == error_code
    _, current, _ = tool(api, sid, 'get_story_draft', {})
    assert current['result']['story_draft']['revision'] == 1


def test_story_tools_keep_existing_mix_plan_and_confirmations_unchanged(service, api, story_session):
    sid = story_session
    sessions = service.ctx.agent_sessions
    before_plan = sessions._save_plan(sid, {'mode': 'shots', 'options': {}, 'shots': []}, '原方案', 'fixture')
    before_session = sessions._row(sid)
    assert tool(api, sid, 'prepare_story_draft', save_args())[0] == 200
    changed = family_reading_story()
    changed['synopsis'] = '共同阅读后，孩子愿意再读一页。'
    assert tool(api, sid, 'update_story_draft', save_args(changed, 1, 'update-story'))[0] == 200
    assert sessions.current_plan(sid) == before_plan
    after_session = sessions._row(sid)
    for key in ('plan_id', 'plan_revision', 'task_binding', 'operation_ref', 'asset_manifest_revision'):
        assert after_session[key] == before_session[key]
    assert sessions.pending_confirmations(sid) == []


def test_decision_schema_inlines_story_fields_and_capabilities():
    schema = decision_schema()
    Draft202012Validator.check_schema(schema)

    def check_refs(value):
        if isinstance(value, dict):
            assert '$ref' not in value and '$defs' not in value
            for child in value.values():
                check_refs(child)
        elif isinstance(value, list):
            for child in value:
                check_refs(child)

    check_refs(schema)
    decision = {'tool_calls': [{'tool': 'prepare_story_draft', 'args': {**save_args(), '_tool': 'prepare_story_draft'}}]}
    validator = Draft202012Validator(schema)
    assert list(validator.iter_errors(decision)) == []
    for group, field, bad_value in [('shots', 'duration_seconds', 0), ('characters', 'token', 'secret')]:
        bad = deepcopy(decision)
        bad['tool_calls'][0]['args']['content'][group][0][field] = bad_value
        assert list(validator.iter_errors(bad))
    for name in ('prepare_story_draft', 'update_story_draft'):
        assert TOOLS[name]['capability'] == 'plan'
        assert TOOLS[name]['read_only'] is False
        assert TOOLS[name]['requires_confirmation'] is False
    for name in ('get_story_draft', 'validate_story_draft'):
        assert TOOLS[name]['capability'] == 'read'
        assert TOOLS[name]['read_only'] is True


def test_smolagents_creates_three_shot_draft_and_context_survives_next_turn(service, api, story_session, monkeypatch):
    sid = story_session
    contexts = []
    decisions = [
        {'tool_calls': [{'tool': 'prepare_story_draft', 'args': {**save_args(), '_tool': 'prepare_story_draft'}}]},
        {'reply': '三镜阅读情境草稿已保存，等待审阅。'},
        {'reply': '继续修改已保存的第二镜。'},
    ]

    class LocalGateway:
        def agent_status(self):
            return {'ready': True, 'configured': True}

        def request(self, path, method='POST', body=None, **kwargs):
            assert path == '/api/ai/chat' and method == 'POST'
            assert body['json_schema'] == decision_schema()
            contexts.append(json.loads(body['system'].split('当前会话真实状态：', 1)[1]))
            return {'reply': json.dumps(decisions[min(len(contexts) - 1, len(decisions) - 1)], ensure_ascii=False)}

    monkeypatch.setattr(service.ctx.agent_sessions, '_intent_gateway', lambda: LocalGateway())
    for index, text in enumerate(['写一个30秒亲子阅读情境故事草稿，分成三个镜头。', '第二镜继续采用同一书桌。']):
        status, posted, _ = api.post(f'/api/v1/agent/sessions/{sid}/messages',
                                   {'text': text, 'client_message_id': f'story-message-{index}'})
        assert status == 200, posted
        events = wait_run(api, sid, timeout=10, run_id=posted['run_id'])
        current = [event for event in events if event['run_id'] == posted['run_id']]
        assert not any(event['type'] == 'run_failed' for event in current), current
        if index == 0:
            assert any(event['type'] == 'agent_runtime' and event['payload']['framework'] == 'smolagents' for event in current)
            assert any(event['type'] == 'tool_result' and event['payload'].get('tool') == 'prepare_story_draft'
                       and event['payload'].get('ok') for event in current)
    assert contexts[0]['current_story_draft'] is None
    assert len(contexts[1]['current_story_draft']['content']['shots']) == 3
    assert contexts[-1]['current_story_draft']['revision'] == 1
    assert contexts[-1]['current_story_draft']['content']['shots'][1]['scene_id'] == 'desk'
    assert service.ctx.agent_sessions.current_plan(sid) is None


def test_model_context_bounds_large_story_without_truncating_saved_document(service, api, story_session):
    sid = story_session
    content = family_reading_story()
    content['script'] = '共读一页。' * 1000
    first_shot = content['shots'][0]
    content['shots'] = [{**first_shot, 'shot_id': f'shot-{i}', 'order': i,
                         'visual_prompt': '窗边共读。' * 200} for i in range(35)]
    args = save_args(content)
    args['source_text'] = '原始来源正文，逐字保留。\n' * 500
    status, saved, _ = tool(api, sid, 'prepare_story_draft', args)
    assert status == 200, saved
    sessions = service.ctx.agent_sessions
    _, context = sessions._model_context(sid, '继续修改', 'next-run')
    summary = context['current_story_draft']
    assert summary['shots_count'] == 35 and summary['shots_truncated'] is True
    assert 0 < len(summary['content']['shots']) <= 30
    assert summary['context_truncated'] is True
    assert len(json.dumps(summary, ensure_ascii=False, sort_keys=True)) <= 17_000
    assert len(summary['content']['script']) <= 900
    assert len(summary['content']['shots'][0]['visual_prompt']) <= 220
    feedback = sessions._safe_model_tool_feedback('prepare_story_draft', saved)
    assert len(json.dumps(feedback, ensure_ascii=False, sort_keys=True)) <= 17_000
    assert feedback['result']['story_draft']['shots_count'] == 35
    assert feedback['result']['story_draft']['context_truncated'] is True
    assert len(sessions.get_session(sid)['story_draft']['content']['shots']) == 35
    assert sessions.get_session(sid)['story_draft']['content']['script'] == content['script']
    assert saved['result']['story_draft']['content']['shots'][0]['visual_prompt'] == content['shots'][0]['visual_prompt']
    started = next(event for event in sessions.events(sid)
                   if event['type'] == 'tool_started' and event['payload']['tool'] == 'prepare_story_draft')
    started_args = started['payload']['args']
    assert 'source_text' not in started_args and 'content' not in started_args
    assert args['source_text'] not in json.dumps(started, ensure_ascii=False)
    assert started_args['source_text_chars'] == len(args['source_text'])
    assert started_args['content_summary']['shots_count'] == 35
    row = service.ctx.db.query_one('SELECT source_text, document_json FROM agent_session_story_revisions'
                                  ' WHERE session_id=? AND revision=1', (sid,))
    assert row['source_text'] == args['source_text']
    assert json.loads(row['document_json']) == saved['result']['story_draft']['content']


def test_validation_feedback_bounds_missing_item_issues_and_keeps_user_results_complete(service, api, story_session):
    sid = story_session
    content = family_reading_story()
    content['episodes'] = [{'episode_id': f'ep-{i}', 'order': i, 'title': f'章节{i}'} for i in range(50)]
    first_shot = content['shots'][0]
    content['shots'] = [{**first_shot, 'shot_id': f'shot-{i}', 'episode_id': 'ep-0',
                         'order': i, 'visual_prompt': ''} for i in range(240)]
    status, result, _ = tool(api, sid, 'validate_story_draft', {'content': content})
    assert status == 200, result
    full_issues = result['result']['issues']
    assert len(full_issues) > 250
    brief = service.ctx.agent_sessions._safe_model_tool_feedback('validate_story_draft', result)
    assert len(json.dumps(brief, ensure_ascii=False, sort_keys=True)) <= 17_000
    assert len(brief['result']['issues']) < len(full_issues)
    assert brief['result']['issues_count'] == len(full_issues)
    assert brief['result']['issues_truncated'] is True
    assert len(result['result']['issues']) == len(full_issues)


def test_story_edit_plan_api_three_shots_and_model_cannot_replace_existing_plan(service, api, story_session, media, monkeypatch):
    sid = story_session
    asset = api.import_assets([str(media['a'])])['assets'][0]
    sessions = service.ctx.agent_sessions
    sessions._store_manifest(sid, {'files': [asset]})
    content = family_reading_story()
    for shot in content['shots']:
        shot['duration_seconds'] = 1
        shot['source_asset_ids'] = [asset['asset_id']]
    assert tool(api, sid, 'prepare_story_draft', save_args(content))[0] == 200
    args = {'base_story_revision': 1, 'base_plan_revision': 0, 'client_request_id': 'api-edit-plan',
            'bindings': [{'shot_id': f'shot-{i}', 'asset_id': asset['asset_id'],
                          'source_start_seconds': i, 'source_end_seconds': i + 1} for i in range(3)]}
    assert TOOLS['prepare_story_edit_plan']['capability'] == 'plan'
    status, response, _ = tool(api, sid, 'prepare_story_edit_plan', args)
    assert status == 200 and response['result']['ready'] is True, response
    plan = response['result']['plan']
    assert plan['generated_by'] == 'story_binding' and len(plan['shots']) == 3
    assert plan['source']['story_binding']['story_revision'] == 1
    replacement = {**args, 'client_request_id': 'model-replace', 'base_plan_revision': 1,
                   'replace_existing_plan': True}

    class ReplaceGateway:
        def agent_status(self):
            return {'ready': True, 'configured': True}

        def request(self, path, method='POST', body=None, **kwargs):
            assert path == '/api/ai/chat'
            return {'reply': json.dumps({'tool_calls': [{'tool': 'prepare_story_edit_plan',
                            'args': {**replacement, '_tool': 'prepare_story_edit_plan'}}]})}

    monkeypatch.setattr(sessions, '_intent_gateway', lambda: ReplaceGateway())
    status, posted, _ = api.post(f'/api/v1/agent/sessions/{sid}/messages',
                               {'text': '继续按故事内容调整方案', 'client_message_id': 'request-model-replace'})
    assert status == 200
    events = wait_run(api, sid, timeout=10, run_id=posted['run_id'])
    assert not any(event['type'] == 'tool_started' and event['run_id'] == posted['run_id']
                   and event['payload'].get('tool') == 'prepare_story_edit_plan' for event in events)
    assert sessions.current_plan(sid) == plan
    assert any('工作区' in message['text'] for message in sessions.messages(sid) if message['role'] == 'assistant')
    stale = {**replacement, 'client_request_id': 'stale-user', 'base_plan_revision': 0}
    status, conflict, _ = tool(api, sid, 'prepare_story_edit_plan', stale)
    assert status == 422 and conflict['detail']['code'] == 'E_REVISION_CONFLICT'
    status, direct, _ = tool(api, sid, 'prepare_story_edit_plan', {**replacement, 'client_request_id': 'user-replace'})
    assert status == 200 and direct['result']['plan']['revision'] == 2
