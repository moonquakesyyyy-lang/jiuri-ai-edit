from test_creation_flow_safety import creation, save_brief

import pytest


def test_reference_query_returns_one_relevant_row_from_long_history(creation, monkeypatch):
    sessions, sid = creation.sessions, creation.sid
    save_brief(creation, workflow='replicate', reference_asset_id='asset-safety')
    expected = {'analysis_id': 'wanted', 'reference_asset_id': 'asset-safety', 'state': 'running'}
    sessions.append_event(sid, '', 'tool_result', {'tool': 'analyze_reference', 'ok': True,
                          'result': {'analysis': expected}})
    with sessions.db.transaction():
        for index in range(1000):
            sessions.append_event(sid, '', 'tool_result', {'tool': 'validate_plan', 'ok': True,
                                  'result': {'padding': 'x' * 300}})
    sessions.append_event(sid, '', 'tool_result', {'tool': 'observe_reference', 'ok': False,
        'result': {'analysis': {**expected, 'analysis_id': 'failed'}}})
    sessions.append_event(sid, '', 'tool_result', {'tool': 'observe_reference', 'ok': True,
        'result': {'analysis': {**expected, 'reference_asset_id': 'foreign'}}})
    original = sessions.db.query_one
    queries = []
    def record(sql, values=()):
        result = original(sql, values)
        queries.append((sql, result))
        return result
    monkeypatch.setattr(sessions.db, 'query_one', record)
    assert creation.flow.latest_reference(sid, 'asset-safety') == expected
    assert len(queries) == 1 and 'LIMIT 1' in queries[0][0]
    assert creation.flow.latest_reference(sid, 'asset-safety', successful=False, require_id=True)['analysis_id'] == 'failed'


def test_reference_queries_ignore_other_sessions_and_invalid_payload(creation):
    sessions, sid = creation.sessions, creation.sid
    other = sessions.create_session('agent')['session']['session_id']
    sessions.append_event(other, '', 'tool_result', {'tool': 'analyze_reference', 'ok': True,
        'result': {'analysis': {'analysis_id': 'foreign', 'reference_asset_id': 'asset-safety'}}})
    sessions.db.execute('INSERT INTO agent_session_events VALUES(?,?,?,?,?,?)',
                        (sid, sessions.latest_seq(sid) + 1, '', 'tool_result', '{bad-json', 'stamp'))
    assert creation.flow.latest_reference(sid, 'asset-safety') is None


@pytest.mark.parametrize('payload', [None, [], 'text', {}, {'result': []},
    {'tool': 'analyze_reference', 'ok': True, 'result': {'analysis': []}},
    {'tool': 'observe_reference', 'ok': True, 'result': {'analysis': None}}])
def test_reference_query_skips_unrelated_json_shapes(creation, payload):
    creation.sessions.append_event(creation.sid, '', 'tool_result', payload)
    assert creation.flow.latest_reference(creation.sid, 'asset-safety') is None


def test_observe_reference_skips_missing_id_and_preserves_latest_failure(creation):
    sessions, sid = creation.sessions, creation.sid
    expected = {'reference_asset_id': 'asset-safety', 'analysis_id': 'last-failed', 'state': 'failed'}
    sessions.append_event(sid, '', 'tool_result', {'tool': 'observe_reference', 'ok': False,
        'result': {'analysis': expected}})
    sessions.append_event(sid, '', 'tool_result', {'tool': 'observe_reference', 'ok': True,
        'result': {'analysis': {'reference_asset_id': 'asset-safety'}}})
    assert creation.flow.latest_reference(sid, 'asset-safety', successful=False, require_id=True) == expected
    assert creation.flow.latest_reference(sid, 'asset-safety') == {'reference_asset_id': 'asset-safety'}
