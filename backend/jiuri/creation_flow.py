from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import uuid

from .agent_session_service import SessionError, now_iso
from .creation_canvas_store import CreationCanvasStore


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def parse(value, default=None):
    if not value:
        return default
    return json.loads(value) if isinstance(value, str) else value


class CreationFlowService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db

    def latest_reference(self, sid, asset_id, *, successful=True, require_id=False):
        filters = ["json_extract(payload,'$.tool') IN ('analyze_reference','observe_reference')",
                   "json_extract(payload,'$.result.analysis.reference_asset_id')=?"]
        if successful:
            filters.append("json_extract(payload,'$.ok')=1")
        if require_id:
            filters.append("COALESCE(json_extract(payload,'$.result.analysis.analysis_id'),'')<>''")
        row = self.db.query_one("SELECT payload FROM agent_session_events WHERE session_id=? "
            "AND event_type='tool_result' AND CASE WHEN json_valid(payload) THEN (" +
            ' AND '.join(filters) + ") ELSE 0 END ORDER BY seq DESC LIMIT 1", (sid, asset_id))
        return (parse(row['payload'], {}).get('result') or {}).get('analysis') if row else None

    def source_binding(self, sid):
        with self.db.transaction():
            row = self.ss._row(sid)
            return digest({'brief': self.ss._creation_briefs().get(sid),
                           'manifest': row['asset_manifest'], 'manifest_revision': row['asset_manifest_revision'],
                           'plan': self.ss.current_plan(sid)})

    def validate_chain_dispatch(self, sid, run_id):
        if not run_id.startswith('chain_'):
            return
        if self.ss._cancel_flags.get(sid):
            raise SessionError('E_CREATION_CANCELLED', '连续推进已取消', 409)
        archived = self.db.query_one('SELECT archived FROM project_space_index WHERE session_id=?', (sid,))
        if archived and archived['archived']:
            raise SessionError('E_CREATION_BLOCKED', '请先恢复已归档作品', 409)
        if self.db.query_one("SELECT 1 FROM agent_submission_intents WHERE session_id=? "
                "AND state IN ('pending','unknown') AND task_id='' LIMIT 1", (sid,)):
            raise SessionError('E_CREATION_BLOCKED', '提交结果待核查', 409)
        for row in self.db.query("SELECT result FROM agent_session_idempotency WHERE session_id=? "
                "AND key LIKE 'creation:%' AND json_extract(result,'$.state')='pending'", (sid,)):
            receipt = parse(row['result'], {})
            if receipt.get('run_id') == run_id and receipt.get('pre_binding') != self.source_binding(sid):
                raise SessionError('E_CREATION_STALE', '创作状态已变化，请刷新后继续', 409)

    def advance_to_checkpoint(self, sid, source_version, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}', request_id):
            raise SessionError('E_CREATION_REQUEST', '连续推进请求编号无效', 422)
        if not isinstance(source_version, str) or not re.fullmatch(r'[a-f0-9]{64}', source_version):
            raise SessionError('E_CREATION_VERSION', '请刷新当前创作流程', 422)
        key = 'creation_chain:' + request_id
        fingerprint = digest({'source_version': source_version})
        run_id = 'chain_' + uuid.uuid4().hex[:12]
        with self.ss._lock, self.db.transaction():
            self.ss._row(sid)
            if sid in self.ss._active:
                raise SessionError('E_SESSION_BUSY', '当前创作仍在执行，请稍后继续', 409)
            stored = self.db.query_one('SELECT body_digest,result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
            if stored:
                if stored['body_digest'] != fingerprint:
                    raise SessionError('E_CREATION_IDEMPOTENCY', '连续推进请求的初始版本已变化', 409)
                cursor = parse(stored['result'], {})
                if cursor['state'] == 'done':
                    return {**cursor['response'], 'flow': self.snapshot(sid)}
            else:
                if self.db.query_one("SELECT 1 FROM agent_session_idempotency WHERE session_id=? "
                        "AND key LIKE 'creation_chain:%' AND json_extract(result,'$.state')='pending' LIMIT 1", (sid,)):
                    raise SessionError('E_CREATION_UNKNOWN', '请先恢复上次连续推进结果', 409)
                flow = self.snapshot(sid)
                if flow['source_version'] != source_version:
                    raise SessionError('E_CREATION_STALE', '创作状态已变化，请刷新后继续', 409)
                cursor = {'state': 'pending', 'step': 0, 'source_version': source_version,
                          'initial_source_version': source_version, 'actions': [],
                          'child_namespace': True,
                          'brief_digest': digest(self.ss._creation_briefs().get(sid))}
                self.db.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
                    (sid, key, fingerprint, json.dumps(cursor), now_iso()))
            self.ss._active[sid] = run_id
            self.ss._cancel_flags[sid] = False
        try:
            while cursor['step'] < 6:
                flow = self.snapshot(sid, True)
                action = flow['next_action']
                if self.ss._cancel_flags.get(sid) or self.db.query_one(
                        'SELECT 1 FROM agent_session_idempotency WHERE session_id=? AND key=?',
                        (sid, 'creation_cancel:' + request_id)):
                    stop = 'cancelled'
                    break
                if cursor.get('brief_digest') != digest(self.ss._creation_briefs().get(sid)):
                    stop = 'source_changed'
                    break
                if not cursor.get('child_namespace'):
                    child_key = f"creation:{request_id}_step_{cursor['step']}"
                    with self.ss._lock, self.db.transaction():
                        child = self.db.query_one('SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?',
                                                  (sid, child_key))
                        child_receipt = parse(child['result'], {}) if child else {}
                        tool_call_id = ((child_receipt.get('response') or {}).get('result') or {}).get('tool_call_id', '')
                        chain_owned = child_receipt.get('run_id', '').startswith('chain_') or (tool_call_id and self.db.query_one(
                                    "SELECT 1 FROM agent_session_events WHERE session_id=? AND run_id LIKE 'chain_%' "
                                    "AND event_type='tool_result' AND json_extract(payload,'$.tool_call_id')=?",
                                    (sid, tool_call_id)))
                        if child and chain_owned:
                            self.db.execute('UPDATE agent_session_idempotency SET key=? WHERE session_id=? AND key=?',
                                            ('creation:checkpoint:' + child_key.split(':', 1)[1], sid, child_key))
                        cursor['child_namespace'] = True
                        self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                                        (json.dumps(cursor), sid, key))
                if not cursor.get('dispatching'):
                    if flow['state'] != 'ready' or not action['enabled'] or action['kind'] not in (
                            'inspect_materials', 'propose_plan', 'preview', 'prepare_render'):
                        stop = 'checkpoint'
                        break
                    if flow['source_version'] != cursor['source_version']:
                        stop = 'source_changed'
                        break
                    cursor['dispatching'] = True
                    self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                                    (json.dumps(cursor), sid, key))
                response = self.continue_flow(sid, cursor['source_version'],
                    f"{request_id}_step_{cursor['step']}", run_id)
                if response.get('post_binding') != self.source_binding(sid):
                    stop = 'source_changed'
                    break
                cursor['actions'].append(response['action'])
                cursor['step'] += 1
                cursor['dispatching'] = False
                cursor['source_version'] = response['flow']['source_version']
                cursor['last_result'] = response.get('result')
                self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                                (json.dumps(cursor, ensure_ascii=False), sid, key))
                if (response.get('result') or {}).get('ok') is False:
                    stop = 'tool_failed'
                    break
            else:
                stop = 'step_limit'
            response = {'action': cursor['actions'][-1] if cursor['actions'] else 'none',
                        'actions': cursor['actions'], 'stop_reason': stop,
                        'result': cursor.get('last_result'), 'flow': self.snapshot(sid, True)}
            self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                (json.dumps({'state': 'done', 'response': response}, ensure_ascii=False), sid, key))
            return {**response, 'flow': self.snapshot(sid, True)}
        finally:
            with self.ss._lock:
                if self.ss._active.get(sid) == run_id:
                    self.ss._active.pop(sid, None)
                    self.ss._cancel_flags.pop(sid, None)

    def snapshot(self, sid, ignore_run=False):
        with self.db.transaction():
            return self._snapshot(sid, ignore_run)

    def _snapshot(self, sid, ignore_run=False):
        row = self.ss._row(sid)
        brief = self.ss._creation_briefs().get(sid)
        content = brief['content']
        manifest = row['asset_manifest'] or {}
        plan = self.ss.current_plan(sid)
        pending = [dict(item) for item in self.db.query(
            "SELECT confirmation_id,action,state FROM agent_session_confirmations WHERE session_id=? "
            "AND state IN ('pending','submitting','unknown') ORDER BY created_at", (sid,))]
        intents = [dict(item) for item in self.db.query(
            'SELECT i.*,t.state AS task_state,t.result,t.error FROM agent_submission_intents i '
            'LEFT JOIN tasks t ON t.task_id=i.task_id WHERE i.session_id=? ORDER BY i.created_at,i.rowid', (sid,))]
        steps = []

        def step(identifier, label, state='pending', detail='', task=None):
            result = {'id': identifier, 'label': label, 'state': state, 'detail': detail}
            if task:
                result['task_id'] = task['task_id']
                result['artifacts'] = []
                for item in (parse(task.get('result'), {}) or {}).get('output_files', []):
                    path = item.get('path', '') if isinstance(item, dict) else str(item)
                    if path:
                        result['artifacts'].append({'name': Path(path).name, 'path': path, 'exists': Path(path).is_file()})
            steps.append(result)
            return result

        configured = bool(brief['revision'] and content.get('objective', '').strip())
        step('brief', '创作需求', 'complete' if configured else 'ready',
             f"档案 v{brief['revision']}" if configured else '保存本项目的目标和要求')
        materials = bool(manifest.get('assets'))
        step('materials', '读取素材', 'complete' if materials else 'ready' if configured else 'pending',
             f"{len(manifest.get('assets') or [])} 项素材" if materials else '选择素材目录并读取')
        reference = None
        if content['workflow'] == 'replicate':
            reference = self.latest_reference(sid, content.get('reference_asset_id'))
            analysis_service = getattr(self.ss.ctx, 'analysis', None)
            if reference and analysis_service and reference.get('analysis_id'):
                try:
                    latest = analysis_service.snapshot(reference['analysis_id'])
                    if latest.get('reference_asset_id') == content.get('reference_asset_id'):
                        reference = latest
                    else:
                        reference = {**reference, 'state': 'failed'}
                except Exception:
                    reference = {**reference, 'state': 'failed'}
            reference_state = (reference or {}).get('state', '')
            step('reference', '参考片拆解', 'complete' if reference_state == 'succeeded' else
                 'blocked' if reference_state in ('failed', 'cancelled', 'partial') else
                 'running' if reference_state in ('running', 'queued') else 'pending',
                 '拆解部分完成，请核对缺项' if reference_state == 'partial' else
                 '请在参考片工作区确认镜头与映射' if reference else '选择本项目参考视频')
        binding = ((plan or {}).get('source') or {}).get('creation_brief_binding') or {}
        plan_current = bool(plan and (not brief['revision'] or (
            binding.get('brief_id') == brief['brief_id'] and binding.get('revision') == brief['revision']))
            and plan.get('asset_manifest_revision') == row['asset_manifest_revision'])
        if content['workflow'] == 'replicate':
            reference_binding = ((plan or {}).get('source') or {}).get('reference_binding') or {}
            plan_current = bool(plan_current and reference_binding.get('reference_asset_id') == content.get('reference_asset_id')
                and reference and reference_binding.get('analysis_id') == reference.get('analysis_id')
                and reference.get('state') in ('succeeded', 'partial'))
            if plan_current:
                from .creation_reference_plan import validate_binding
                try:
                    validate_binding(self.ss, sid, plan)
                except SessionError:
                    plan_current = False
        step('plan', '剪辑方案', 'complete' if plan_current else 'blocked' if plan else 'pending',
             f"方案 v{plan['revision']}" if plan_current else '档案或素材已更新，请重新核对方案' if plan else '根据当前素材形成可编辑方案')
        current_intents = [item for item in intents if plan_current and item['plan_revision'] == plan['revision']]
        preview = next((item for item in reversed(current_intents) if item['kind'] == 'preview'), None)
        rendered = next((item for item in reversed(current_intents) if item['kind'] == 'render'), None)

        def task_step(identifier, label, task):
            state = (task or {}).get('task_state')
            display = 'complete' if state == 'succeeded' else 'running' if state in ('queued', 'running', 'cancelling') else (
                'blocked' if state in ('failed', 'cancelled') or task else 'pending')
            detail = '成片待核对' if identifier == 'render' and state == 'succeeded' else (
                '查看现有任务状态' if task else '等待当前方案')
            result = step(identifier, label, display, detail, task)
            if state == 'succeeded' and (not result.get('artifacts')
                    or not all(item['exists'] for item in result['artifacts'])):
                result.update(state='blocked', detail='产物文件缺失，请查看任务记录')
            if state in ('failed', 'cancelled'):
                error = parse(task.get('error'), {}) or {}
                result['detail'] = self.ss._model_safe_text(error.get('message') or '任务未完成，请查看恢复选项', limit=240)
            return result

        preview_step = task_step('preview', '预览检查', preview)
        render_step = task_step('render', '制作成片', rendered)
        next_action = {'kind': 'none', 'label': '刷新进度', 'enabled': False}
        state = 'ready'

        def next_step(kind, label, enabled=True, reason=''):
            next_action.update(kind=kind, label=label, enabled=enabled, reason=reason)

        if not configured:
            next_step('save_brief', '完善创作档案')
        elif not materials:
            next_step('inspect_materials', '读取项目素材', bool(row['material_root']), '请先选择素材目录' if not row['material_root'] else '')
        elif content['workflow'] == 'replicate' and not plan_current:
            if not content.get('reference_asset_id'):
                next_step('save_brief', '选择参考视频')
            elif reference and reference.get('state') in ('queued', 'running'):
                state = 'running'
                next_step('observe', '查询拆解进度')
            elif reference:
                next_step('open_reference', '核对镜头与映射')
            else:
                next_step('analyze_reference', '拆解参考视频')
        elif not plan_current:
            next_step('propose_plan', '按最新档案重新生成方案' if plan else '生成剪辑方案')
        elif rendered:
            state = 'complete' if render_step['state'] == 'complete' else render_step['state']
            next_step('review_outputs', '核对成片' if state == 'complete' else '查看任务与恢复选项')
        elif preview and preview_step['state'] == 'complete':
            next_step('prepare_render', '核对并准备制作')
        elif preview:
            state = preview_step['state']
            next_step('observe' if state == 'running' else 'review_outputs', '查询预览进度' if state == 'running' else '查看预览与恢复选项')
        else:
            next_step('preview', '准备预览')

        unresolved = any(item['state'] in ('pending', 'unknown') and not item.get('task_id') for item in intents)
        pending_step = self.db.query_one("SELECT 1 FROM agent_session_idempotency WHERE session_id=? "
            "AND key LIKE 'creation:%' AND json_extract(result,'$.state')='pending' LIMIT 1", (sid,))
        if pending:
            state = 'waiting_confirmation' if all(item['state'] == 'pending' for item in pending) else 'blocked'
            next_step('confirm', '核对待确认操作' if state == 'waiting_confirmation' else '核查原提交结果')
            waiting_steps = {'preview' if item['action'] == 'render_preview' else 'render'
                             for item in pending if item['action'] in ('render_preview', 'start_render', 'retry_execution')}
            for item in steps:
                if item['id'] in waiting_steps and item['state'] == 'pending':
                    item['state'] = 'waiting_confirmation'
        elif unresolved:
            state = 'blocked'
            next_step('observe', '核查原任务', False, '提交结果待核查，请从任务恢复入口查询')
        elif not ignore_run and sid in self.ss._active:
            state = 'running'
            next_step('none', '正在处理本轮请求', False)
        elif pending_step:
            state = 'blocked'
            next_step('recover', '核查上次续做结果', True, '查询原工具结果和任务记录')
        archived = self.db.query_one('SELECT archived FROM project_space_index WHERE session_id=?', (sid,))
        if archived and archived['archived']:
            state = 'blocked'
            next_step('none', '请先恢复已归档作品', False)
        flow = {'session_id': sid, 'workflow': content['workflow'], 'state': state, 'steps': steps,
                'next_action': next_action, 'pending_confirmation_ids': [item['confirmation_id'] for item in pending],
                'brief_revision': brief['revision'], 'plan_revision': row['plan_revision'],
                'manifest_revision': row['asset_manifest_revision']}
        flow['source_version'] = digest({'flow': flow, 'latest_seq': self.ss.latest_seq(sid),
                                         'brief': brief, 'plan': plan, 'intents': intents})
        checkpoint = self.db.query_one("SELECT key,result FROM agent_session_idempotency WHERE session_id=? "
            "AND key LIKE 'creation_chain:%' AND json_extract(result,'$.state')='pending' ORDER BY rowid LIMIT 1", (sid,))
        if checkpoint:
            cursor = parse(checkpoint['result'], {})
            flow['checkpoint_resume'] = {'client_request_id': checkpoint['key'].split(':', 1)[1],
                                         'source_version': cursor.get('initial_source_version', '')}
        return flow

    def _canvas_receipt(self, sid, request_id, stored):
        return {**stored['canvas_binding'], 'client_request_id': request_id, 'run_id': stored['run_id'],
                'receipt_state': stored['state'], 'result': stored.get('response'), 'flow': self.snapshot(sid)}

    def canvas_execution(self, sid, canvas_id, project_id, request_id, *, recover=False):
        key = 'creation:' + request_id
        with self.ss._lock, self.db.transaction():
            CreationCanvasStore(self.db, self.ss.ctx).require_execution_scope(sid, canvas_id, project_id)
            row = self.db.query_one('SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
            stored = parse(row['result'], {}) if row else {}
            if (stored.get('canvas_binding') or {}).get('canvas_id') != canvas_id:
                raise SessionError('E_CANVAS_EXECUTION_NOT_FOUND', '画布执行请求不存在', 404)
            if recover and stored['state'] == 'pending' and sid not in self.ss._active:
                self.recover(sid, receipt_key=key)
                row = self.db.query_one('SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
                stored = parse(row['result'], {})
            return self._canvas_receipt(sid, request_id, stored)

    def continue_flow(self, sid, source_version, request_id, run_id='', *, canvas_binding=None):
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            raise SessionError('E_CREATION_REQUEST', '续做请求编号无效', 422)
        if not isinstance(source_version, str) or not re.fullmatch(r'[a-f0-9]{64}', source_version):
            raise SessionError('E_CREATION_VERSION', '请刷新当前创作流程', 422)
        key = ('creation:checkpoint:' if run_id.startswith('chain_') else 'creation:') + request_id
        body = {'source_version': source_version}
        if canvas_binding is not None:
            body['canvas_binding'] = canvas_binding
        body_digest = digest(body)
        own_run = ''
        with self.ss._lock:
            with self.db.transaction():
                self.ss._row(sid)
                if canvas_binding is not None:
                    canvas_store = CreationCanvasStore(self.db, self.ss.ctx)
                    canvas_store.require_execution_scope(sid, canvas_binding['canvas_id'], sid)
                if run_id.startswith('chain_') and self.ss._cancel_flags.get(sid):
                    raise SessionError('E_CREATION_CANCELLED', '连续推进已取消', 409)
                receipt = self.db.query_one('SELECT * FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
                if receipt:
                    if receipt['body_digest'] != body_digest:
                        raise SessionError('E_CREATION_IDEMPOTENCY', '同一续做请求的版本或执行目标已变化', 409)
                    stored = parse(receipt['result'], {})
                    if canvas_binding is not None:
                        return self._canvas_receipt(sid, request_id, stored)
                    if stored.get('state') != 'done':
                        raise SessionError('E_CREATION_UNKNOWN', '上次续做尚未返回，请刷新流程核对原结果', 409)
                    return {**stored['response'], 'flow': self.snapshot(sid, bool(run_id))}
                if canvas_binding is not None:
                    canvas_store.validate_execution(sid, canvas_binding)
                flow = self.snapshot(sid, bool(run_id))
                action = flow['next_action']
                if canvas_binding is not None and (flow['source_version'] != source_version
                        or action['kind'] != canvas_binding['action'] or not action['enabled']):
                    raise SessionError('E_CANVAS_ACTION_STALE', '当前创作步骤已变化，请刷新后重试', 409)
                if flow['source_version'] != source_version:
                    raise SessionError('E_CREATION_STALE', '创作状态已变化，请刷新后继续', 409)
                if not action['enabled']:
                    raise SessionError('E_CREATION_BLOCKED', action.get('reason') or action['label'], 409)
                if sid in self.ss._active and self.ss._active[sid] != run_id:
                    raise SessionError('E_SESSION_BUSY', '当前创作仍在执行，请稍后继续', 409)
                kind = action['kind']
                if kind == 'recover':
                    result = self.recover(sid)
                    return {'action': kind, 'result': result, 'flow': self.snapshot(sid, bool(run_id))}
                if kind not in ('inspect_materials', 'analyze_reference', 'observe', 'propose_plan', 'preview', 'prepare_render'):
                    return {'action': kind, 'flow': flow}
                if not run_id:
                    own_run = 'flow_' + uuid.uuid4().hex[:12]
                stored = {'state': 'pending', 'action': kind, 'run_id': run_id or own_run,
                          'atomic_effect': kind in ('inspect_materials', 'propose_plan'),
                          'pre_binding': self.source_binding(sid),
                          'confirmation_only': kind in ('preview', 'prepare_render'),
                          'reference_asset_id': self.ss._creation_briefs().get(sid)['content'].get('reference_asset_id', '')}
                if canvas_binding is not None:
                    stored['canvas_binding'] = canvas_binding
                self.db.execute('INSERT INTO agent_session_idempotency VALUES(?,?,?,?,?)',
                                (sid, key, body_digest, json.dumps(stored), now_iso()))
            if own_run:
                self.ss._active[sid] = own_run
        try:
            brief = self.ss._creation_briefs().get(sid)['content']
            tool, arguments = {
                'inspect_materials': ('inspect_materials', {}),
                'analyze_reference': ('analyze_reference', {'reference_asset_id': brief.get('reference_asset_id', '')}),
                'propose_plan': ('propose_plan', {'mode': 'strategy', 'options': self.ss._creation_brief_options(sid)}),
                'preview': ('render_preview', {'plan_revision': flow['plan_revision'], 'seconds': 10, 'explicit': False}),
                'prepare_render': ('start_render', {'plan_revision': flow['plan_revision']}),
                'observe': ('observe_execution', {}),
            }[kind]
            reference_running = any(item['id'] == 'reference' and item['state'] == 'running' for item in flow['steps'])
            if kind == 'observe' and flow['workflow'] == 'replicate' and reference_running:
                analysis = self.latest_reference(sid, brief.get('reference_asset_id'), successful=False, require_id=True)
                if analysis:
                    tool, arguments = 'observe_reference', {'analysis_id': analysis['analysis_id']}
            if kind == 'observe' and tool == 'observe_execution':
                current_task = next((item.get('task_id') for item in reversed(flow['steps'])
                                     if item.get('task_id') and item['state'] == 'running'), '')
                arguments = {'task_id': current_task} if current_task else {}
            result = self.ss.call_tool(sid, tool, arguments, run_id=run_id or own_run, origin='ui')
            receipt = self.db.query_one('SELECT result FROM agent_session_idempotency WHERE session_id=? AND key=?', (sid, key))
            stored = parse(receipt['result'], {})
            effect_binding = stored.get('effect_binding', '')
            if not result.get('ok'):
                effect_binding = stored.get('pre_binding', '')
            elif kind in ('analyze_reference', 'observe'):
                effect_binding = self.source_binding(sid)
            response = {'action': kind, 'result': result, 'post_binding': effect_binding}
            completed = self._complete_receipt(sid, key, stored, response)
        finally:
            with self.ss._lock:
                if own_run and self.ss._active.get(sid) == own_run:
                    self.ss._active.pop(sid, None)
        if canvas_binding is not None:
            return self._canvas_receipt(sid, request_id, completed)
        return {**response, 'flow': self.snapshot(sid, bool(run_id))}

    def _complete_receipt(self, sid, key, receipt, response):
        completed = {'state': 'done', 'response': response, 'run_id': receipt['run_id']}
        if 'canvas_binding' in receipt:
            completed['canvas_binding'] = receipt['canvas_binding']
        self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                        (json.dumps(completed, ensure_ascii=False), sid, key))
        return completed

    def recover(self, sid, *, receipt_key=None):
        recovered = 0
        with self.ss._lock:
            key_filter = 'AND key=?' if receipt_key is not None else ''
            for row in self.db.query("SELECT key,result FROM agent_session_idempotency WHERE session_id=? "
                    "AND key LIKE 'creation:%' AND json_extract(result,'$.state')='pending' " + key_filter,
                    (sid, receipt_key) if receipt_key is not None else (sid,)):
                receipt = parse(row['result'], {})
                run_id = receipt.get('run_id')
                if not run_id:
                    continue
                event = self.db.query_one("SELECT payload FROM agent_session_events WHERE session_id=? "
                    "AND run_id=? AND event_type='tool_result' ORDER BY seq DESC LIMIT 1", (sid, run_id))
                result = parse(event['payload'], {}) if event else None
                expected = {'inspect_materials': 'inspect_materials', 'analyze_reference': 'analyze_reference',
                            'propose_plan': 'propose_plan', 'preview': 'render_preview',
                            'prepare_render': 'start_render'}
                if result and receipt.get('action') in expected and result.get('tool') != expected[receipt['action']]:
                    result = None
                if not result and receipt.get('effect'):
                    result = receipt['effect']
                    if result.get('tool') != expected.get(receipt.get('action')):
                        result = None
                if not result and receipt.get('action') in ('preview', 'prepare_render'):
                    action = 'render_preview' if receipt['action'] == 'preview' else 'start_render'
                    confirmations = self.db.query('SELECT * FROM agent_session_confirmations WHERE '
                        'session_id=? AND run_id=? AND action=?', (sid, run_id, action))
                    if len(confirmations) == 1:
                        confirmation = dict(confirmations[0])
                        confirmation['args'] = parse(confirmation['args'], {})
                        result = {'tool': action, 'ok': True, 'result': {
                            'requires_confirmation': confirmation['state'] == 'pending',
                            'confirmation': {field: confirmation[field] for field in (
                                'confirmation_id', 'action', 'args', 'digest', 'state', 'created_at', 'expires_at')}}}
                if not result and receipt.get('action') == 'analyze_reference':
                    from .analysis import store
                    reference_id = receipt.get('reference_asset_id')
                    meta = store.find_by_client_request('agent:%s:%s:%s' % (sid, run_id, reference_id))
                    analysis = getattr(self.ss.ctx, 'analysis', None)
                    if meta and analysis and meta.get('reference_asset_id') == reference_id:
                        result = {'tool': 'analyze_reference', 'ok': True,
                                  'result': {'analysis': analysis._public(meta), 'offline_only': True}}
                        self.ss.append_event(sid, run_id, 'tool_result', result)
                if not result and (receipt.get('atomic_effect') or receipt.get('confirmation_only')
                                   or receipt.get('action') == 'observe'):
                    result = {'tool': expected.get(receipt.get('action'), 'observe_execution'), 'ok': False,
                              'result': {'code': 'E_CREATION_INTERRUPTED',
                                         'message': '本次步骤未完成保存，可以按当前流程重新执行'}}
                if result:
                    response = {'action': receipt.get('action'), 'result': result,
                                'post_binding': receipt.get('effect_binding', '')}
                    self._complete_receipt(sid, row['key'], receipt, response)
                    recovered += 1
        return {'ok': bool(recovered), 'result': {'recovered': recovered} if recovered else {
            'code': 'E_CREATION_UNKNOWN', 'message': '尚未找到原操作的完成记录，请稍后再次核查'}}

    def record_effect(self, sid, run_id, tool, result):
        if not run_id:
            return
        for row in self.db.query("SELECT key,result FROM agent_session_idempotency WHERE session_id=? "
                "AND key LIKE 'creation:%' AND json_extract(result,'$.state')='pending'", (sid,)):
            receipt = parse(row['result'], {})
            if receipt.get('run_id') == run_id:
                expected = {'inspect_materials': 'inspect_materials', 'propose_plan': 'propose_plan',
                            'preview': 'render_preview', 'prepare_render': 'start_render'}
                if tool != expected.get(receipt.get('action')):
                    continue
                if tool in ('inspect_materials', 'propose_plan'):
                    receipt['effect'] = {'tool': tool, 'ok': True, 'result': result}
                receipt['effect_binding'] = self.source_binding(sid)
                self.db.execute('UPDATE agent_session_idempotency SET result=? WHERE session_id=? AND key=?',
                    (json.dumps(receipt, ensure_ascii=False), sid, row['key']))
