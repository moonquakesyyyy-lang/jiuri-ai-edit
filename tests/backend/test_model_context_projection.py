from test_creation_context_isolation import harness


def test_context_fetches_eight_events_and_preserves_older_research(harness, monkeypatch):
    sessions = harness.service
    sid = sessions.create_session('agent')['session']['session_id']
    sessions.append_event(sid, 'prior', 'tool_result', {'tool': 'research_web', 'ok': True,
        'result': {'sources': [{'url': 'https://example.org/reference', 'title': '阅读资料'}]}})
    with sessions.db.transaction():
        for index in range(1000):
            sessions.append_event(sid, 'prior', 'execution_result', {
                'task_id': f'task_{index}', 'state': 'succeeded', 'kind': 'render'})
    sessions.append_event(sid, 'current', 'execution_result', {'task_id': 'current-hidden', 'state': 'failed'})
    original = sessions.db.query
    returned_rows = []
    def query(sql, params=()):
        rows = original(sql, params)
        if "event_type IN ('tool_result','execution_result')" in sql:
            returned_rows.append(len(rows))
        return rows
    monkeypatch.setattr(sessions.db, 'query', query)
    _, context = sessions._model_context(sid, '继续', 'current')
    assert returned_rows == [8]
    outcomes = context['recent_tool_outcomes']
    assert len(outcomes) == 8
    assert outcomes[0]['result']['sources'][0]['url'] == 'https://example.org/reference'
    assert [item['task_id'] for item in outcomes[1:]] == [f'task_{index}' for index in range(993, 1000)]


def test_research_within_recent_events_is_not_duplicated(harness):
    sessions = harness.service
    sid = sessions.create_session('agent')['session']['session_id']
    for index in range(8):
        sessions.append_event(sid, 'prior', 'execution_result', {'task_id': f'task_{index}', 'state': 'succeeded'})
    sessions.append_event(sid, 'prior', 'tool_result', {'tool': 'research_web', 'ok': True,
        'result': {'sources': [{'url': 'https://example.org/current', 'title': '资料'}]}})
    outcomes = sessions._model_context(sid, '继续', 'current')[1]['recent_tool_outcomes']
    assert len(outcomes) == 8
    assert sum(item.get('tool') == 'research_web' for item in outcomes) == 1
    assert outcomes[0]['task_id'] == 'task_1'
    assert outcomes[-1]['tool'] == 'research_web'
