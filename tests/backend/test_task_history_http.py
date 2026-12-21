def seed(service, task_id, state='succeeded'):
    service.ctx.manager.store.create({'task_id': task_id, 'client_request_id': 'id-' + task_id,
        'type': 'mix', 'state': state, 'request': {}, 'result': {'output_files': []},
        'created_at': '2026-11-14T01:00:00+08:00'})


def test_category_endpoints_and_task_detail_metadata(service, api):
    seed(service, 'task_category_http')
    status, category, _headers = api.post('/api/v1/task-categories',
                                         {'name': '直播图书', 'client_request_id': 'create-http'})
    assert status == 200
    category_id = category['category_id']
    status, assigned, _headers = api.put('/api/v1/tasks/category',
        {'task_ids': ['task_category_http'], 'category_id': category_id})
    assert status == 200 and assigned['updated'] == ['task_category_http']
    status, detail, _headers = api.get('/api/v1/tasks/task_category_http')
    assert status == 200 and detail['category_name'] == '直播图书'
    status, listing, _headers = api.get('/api/v1/tasks?category_id=' + category_id)
    assert status == 200 and listing['total'] == 1 and listing['has_more'] is False
    status, renamed, _headers = api.put('/api/v1/task-categories/' + category_id,
                                       {'name': '绘本项目', 'revision': 1})
    assert status == 200 and renamed['task_count'] == 1
    status, _body, _headers = api.delete('/api/v1/task-categories/' + category_id + '?revision=1')
    assert status == 409
    status, _body, _headers = api.delete('/api/v1/task-categories/' + category_id + '?revision=2')
    assert status == 200
    assert api.get('/api/v1/tasks?category_id=__uncategorized__')[1]['total'] == 1


def test_batch_reports_busy_and_missing_without_losing_execution_ledger(service, api):
    seed(service, 'task_batch_done')
    seed(service, 'task_batch_running', 'running')
    status, result, _headers = api.post('/api/v1/tasks/delete',
        {'task_ids': ['task_batch_done', 'task_batch_running', 'task_missing'], 'remove_outputs': False})
    assert status == 200
    assert result['deleted'] == ['task_batch_done']
    assert {item['task_id'] for item in result['failed']} == {'task_batch_running', 'task_missing'}
    assert service.ctx.manager.store.get_by_client_request('id-task_batch_done')['task_id'] == 'task_batch_done'
    assert api.get('/api/v1/tasks')[1]['total'] == 1
    assert api.get('/api/v1/tasks/task_batch_done')[1]['history_hidden'] is True
    repeated = api.delete('/api/v1/tasks/task_batch_done')[1]
    assert repeated['deleted'] is True
    assert len(api.get('/api/v1/task-categories')[1]['categories']) == 0


def test_batch_validation_and_unauthenticated_changes_fail(api):
    assert api.post('/api/v1/tasks/delete', {'task_ids': [], 'remove_outputs': False})[0] == 422
    assert api.post('/api/v1/tasks/delete', {'task_ids': ['task_a'], 'remove_outputs': 'false'})[0] == 422
    assert api.post('/api/v1/task-categories', {'name': 'A', 'client_request_id': 'test'}, token='wrong')[0] == 401
    assert api.get('/api/v1/tasks?limit=0')[0] == 422


def test_hidden_terminal_task_sse_resyncs_and_closes(service, api):
    seed(service, 'task_removed_stream')
    service.ctx.manager.store.update('task_removed_stream', seq=32)
    assert api.delete('/api/v1/tasks/task_removed_stream')[0] == 200
    events = list(api.events('task_removed_stream', after_seq=0, timeout=3))
    assert len(events) == 1
    assert events[0]['event_type'] == 'resync'
    assert events[0]['result']['history_hidden'] is True
    assert events[0]['seq'] == 32
    assert 'task_removed_stream' not in service.ctx.manager.events._subs
