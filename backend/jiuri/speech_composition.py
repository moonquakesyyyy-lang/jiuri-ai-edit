"""Prepare and confirm local speech composition through the existing task ledger."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from . import validation
from .engine.ffmpeg import FFmpegRunner, find_tools
from .speech_generation import _digest as text_digest, _file, _request_id

ACTION = 'speech_render'
TOOLS = ('prepare_speech_render', 'observe_speech_render', 'retry_speech_render')


def _error(code, message, status=409):
    from .agent_session_service import SessionError
    return SessionError('E_SPEECH_RENDER_' + code, message, status)


def _digest(value):
    from .agent_session_service import _digest as digest
    return digest(value)


def _json(value):
    from .agent_session_service import _dumps
    return _dumps(value)


def _now():
    from .agent_session_service import now_iso
    return now_iso()


def _fingerprint(path):
    path = _file(Path(path))
    before = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise _error('INPUT_CHANGED', '素材核验时发生变化，请重新准备')
    return {'path': str(path), 'size_bytes': after.st_size,
            'mtime_ns': after.st_mtime_ns, 'sha256': digest.hexdigest()}


def _stat_matches(fingerprint):
    path = _file(Path(fingerprint['path']))
    stat = path.stat()
    if (str(path), stat.st_size, stat.st_mtime_ns) != (
            fingerprint['path'], fingerprint['size_bytes'], fingerprint['mtime_ns']):
        raise _error('INPUT_CHANGED', '素材在核对后发生变化，请重新准备')


class SpeechCompositionService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db

    def _args(self, raw):
        base = raw.get('base_revision')
        if type(base) is not int or not 1 <= base <= 2**53 - 1:
            raise _error('ARGS', 'base_revision 须为正安全整数', 422)
        ids, video = raw.get('audio_asset_ids'), raw.get('video_asset_id')
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 240
                or any(not isinstance(item, str) or not item for item in ids)
                or len(set(ids)) != len(ids) or not isinstance(video, str) or not video
                or type(raw.get('burn_subtitles')) is not bool):
            raise _error('ARGS', '请选择本会话视频、逐段音轨和字幕方式', 422)
        return {'base_revision': base, 'video_asset_id': video,
                'audio_asset_ids': sorted(ids), 'burn_subtitles': raw['burn_subtitles'],
                'client_request_id': _request_id(raw.get('client_request_id'))}

    def _key(self, request_id):
        return 'speech_render_prepare:' + request_id

    def _saved(self, sid, request_id):
        return self.db.query_one('SELECT * FROM agent_session_idempotency WHERE session_id=? AND key=?',
                                 (sid, self._key(request_id)))

    def _row(self, sid, request_id):
        self.ss._row(sid)
        saved = self._saved(sid, _request_id(request_id))
        if not saved:
            raise _error('SCOPE', '当前会话没有该口播制作请求', 404)
        cid = json.loads(saved['result'])['confirmation_id']
        return self.ss._confirmation_row(sid, cid)

    def _materials(self, sid, args):
        data = self.ss._row(sid)
        document = self.ss._speech_drafts().get(sid)
        if not document or document['revision'] != args['base_revision']:
            raise _error('REVISION_CONFLICT', '口播文稿已更新，请重新准备制作')
        listed = next((item for item in (data.get('asset_manifest') or {}).get('assets', [])
                       if item.get('asset_id') == args['video_asset_id']), None)
        asset = self.ss.ctx.assets.get(args['video_asset_id'])
        if not listed or not asset:
            raise _error('VIDEO_SCOPE', '请选择当前会话素材清单中的视频')
        path = _file(Path(str(asset.get('path') or '')))
        if listed.get('path') and _file(Path(listed['path'])) != path:
            raise _error('VIDEO_SCOPE', '视频素材路径与会话清单不一致')
        if not asset.get('width') or not asset.get('height'):
            raise _error('VIDEO_SCOPE', '所选素材须为可解析的视频', 422)
        by_segment, records = {}, []
        for asset_id in args['audio_asset_ids']:
            row = self.db.query_one('SELECT record_json FROM agent_speech_audio_assets WHERE session_id=? AND asset_id=?',
                                     (sid, asset_id))
            if not row:
                raise _error('AUDIO_SCOPE', '音轨须为当前会话已采纳资产')
            audio = json.loads(row['record_json'])
            if (audio.get('asset_id') != asset_id or audio.get('session_id') != sid
                    or audio.get('speech_id') != document['speech_id']
                    or audio.get('speech_revision') != document['revision']
                    or audio.get('adopted_speech_revision') != document['revision']
                    or audio.get('media_kind') != 'audio' or audio.get('asset_role') != 'voice_track'
                    or audio.get('segment_id') in by_segment):
                raise _error('AUDIO_SCOPE', '每个当前分段须恰好选择一条已采纳音轨')
            by_segment[audio['segment_id']] = audio
            records.append({'asset_id': asset_id, 'digest': _digest(audio)})
        if len(by_segment) != len(document['segments']):
            raise _error('AUDIO_SCOPE', '所选音轨须覆盖当前文稿全部分段')
        segments = []
        for segment in document['segments']:
            audio = by_segment.get(segment['segment_id'])
            if (not audio or audio.get('order') != segment['order']
                    or audio.get('source_segment_text_digest') != text_digest(segment['text'])):
                raise _error('AUDIO_SCOPE', '音轨文字或顺序与当前文稿不一致，请重新采纳')
            segments.append({**segment, 'asset_id': audio['asset_id'],
                'path': str(_file(Path(audio['path']))), 'fingerprint': audio['fingerprint'],
                'duration_seconds': audio['duration_seconds']})
        return data, document, asset, path, segments, records

    def _inspect(self, sid, args):
        from .engine.speech import inspect_speech_segments
        data, document, asset, path, segments, records = self._materials(sid, args)
        runner = FFmpegRunner(*find_tools(self.ss.ctx.settings.ffmpeg_dir() or None))
        fingerprint = _fingerprint(path)
        info = runner.probe(path)
        if not info.has_video or not math.isfinite(info.duration) or info.duration <= 0:
            raise _error('VIDEO_SCOPE', '视频时长无效，请选择可解析的视频', 422)
        timeline = inspect_speech_segments(segments, runner=runner,
            work_dir=Path(self.db.path).parent / 'work' / 'speech-render-probe')
        if timeline['total_samples'] > round(info.duration * timeline['sample_rate']):
            raise _error('TOO_LONG', '配音总时长 %.3f 秒超过视频 %.3f 秒，请选择更长的视频' % (
                         timeline['total_duration_seconds'], info.duration), 422)
        audio_checks = [_fingerprint(item['path']) for item in segments]
        for segment, check in zip(segments, audio_checks):
            if check['sha256'] != segment['fingerprint']:
                raise _error('AUDIO_CHANGED', '已采纳音轨内容发生变化，请重新采纳')
        if _fingerprint(path) != fingerprint:
            raise _error('INPUT_CHANGED', '视频在准备期间发生变化，请重新准备')
        actual = {item['segment_id']: item for item in timeline['segments']}
        segments = [{**item, 'duration_seconds': actual[item['segment_id']]['duration_seconds']} for item in segments]
        cues = [{key: item[key] for key in ('segment_id', 'order', 'text', 'asset_id', 'start', 'end',
                                          'duration_seconds', 'sample_count')} for item in timeline['segments']]
        summary = {'cues': cues, 'segment_count': len(cues), 'video_asset_id': args['video_asset_id'],
            'video_name': asset.get('name') or path.name,
            'total_audio_duration': timeline['total_duration_seconds'], 'video_duration': info.duration,
            'voice_mode': 'replace', 'voice_description': '原视频音轨替换为分段配音；配音结束后保留静音画面',
            'burn_subtitles': args['burn_subtitles'],
            'subtitle_description': '按分段音轨真实时长生成 SRT，并烧录到视频' if args['burn_subtitles'] else '按分段音轨真实时长生成独立 SRT',
            'estimated_cost': {'amount': 0, 'currency': 'CNY', 'source': 'local'}}
        raw = {'schema_version': 1, 'type': ACTION,
            'client_request_id': 'speech-render:' + _digest({'session_id': sid, 'client_request_id': args['client_request_id']})[:40],
            'inputs': {'asset_ids': [args['video_asset_id']]},
            'options': {'output_count': 1, 'target_duration_seconds': info.duration},
            'output_dir': data['output_dir'],
            'speech': {'session_id': sid, 'speech_id': document['speech_id'], 'revision': document['revision'],
                'segments': segments, 'video_fingerprint': fingerprint, 'burn_subtitles': args['burn_subtitles']}}
        request = validation.normalize_request(raw, self.ss.settings.get('limits') or {})
        return {'request': request, 'summary': summary, 'records': records,
                'checks': [fingerprint, *audio_checks]}

    def _validate_current(self, sid, args, proof):
        data, _doc, _asset, _path, _segments, records = self._materials(sid, args)
        if data['output_dir'] != proof['request']['output_dir']:
            raise _error('INPUT_CHANGED', '输出目录已变化，请重新准备')
        if records != proof['records']:
            raise _error('INPUT_CHANGED', '已采纳音轨记录已变化，请重新准备')
        for check in proof['checks']:
            _stat_matches(check)

    def _public_confirmation(self, row):
        return {key: json.loads(row[key]) if key == 'args' and isinstance(row[key], str) else row[key]
                for key in ('confirmation_id', 'action', 'args', 'digest', 'state', 'created_at', 'expires_at')}

    def _retry_source(self, sid, source_task_id):
        self.ss._row(sid)
        task = self.ss.ctx.manager.store.get(source_task_id)
        request = (task or {}).get('request') or {}
        intent = self.db.query_one('SELECT * FROM agent_submission_intents WHERE session_id=? AND client_request_id=?',
                                   (sid, request.get('client_request_id', '')))
        if not intent or not task:
            raise _error('RETRY_SCOPE', '原口播任务不属于当前会话', 404)
        intent = dict(intent)
        row = self.ss._confirmation_row(sid, intent['confirmation_id'])
        args = json.loads(row['args'])
        if (intent['kind'] != ACTION or task.get('type') != ACTION
                or row['action'] != ACTION or row['state'] not in ('approved', 'unknown', 'submitting')
                or intent['state'] not in ('pending', 'unknown', 'submitted', 'resolved')
                or intent['task_id'] not in ('', source_task_id)
                or not intent['request_digest'] or not row['request_digest']
                or not self.ss._intent_matches_task(intent, task)
                or _digest(request) != row['request_digest']
                or _digest(json.loads(row['request_body'])) != row['request_digest']
                or args.get('request_digest') != row['request_digest']
                or row['client_request_id'] != request.get('client_request_id')
                or row['digest'] != self.ss._digest_of(self.ss._row(sid), ACTION, args, row['expires_at'])
                or request.get('type') != ACTION or (request.get('speech') or {}).get('session_id') != sid):
            raise _error('RETRY_SCOPE', '原任务、确认与提交摘要不一致')
        if (task.get('state') != 'failed' or task.get('stage') != 'interrupted'
                or (task.get('error') or {}).get('code') != 'E_INTERRUPTED'):
            raise _error('RETRY_UNAVAILABLE', '仅可重试服务重启中断的口播任务')
        return self._args(args), request

    def _proof(self, sid, args, source_task_id=''):
        proof = self._inspect(sid, args)
        if source_task_id:
            original_args, original_request = self._retry_source(sid, source_task_id)
            if ({**args, 'client_request_id': original_args['client_request_id']} != original_args
                    or {**proof['request'], 'client_request_id': original_request['client_request_id']} != original_request):
                raise _error('INPUT_CHANGED', '原口播稿、音轨、视频或输出目录已变化，请重新准备制作')
            proof['summary']['source_task_id'] = source_task_id
        return proof

    def _retry_saved(self, sid, raw):
        row = self.db.query_one('SELECT * FROM agent_session_idempotency WHERE session_id=? AND key=?',
                                (sid, 'speech_render_retry:' + raw['client_request_id']))
        if row and row['body_digest'] != _digest(raw):
            raise _error('IDEMPOTENCY', '同一重试请求编号参数已变化')
        return row

    def _retry_result(self, sid, confirmation_id, source_task_id):
        row = self.ss._confirmation_row(sid, confirmation_id)
        args = json.loads(row['args'])
        if row['action'] != ACTION or args.get('source_task_id') != source_task_id:
            raise _error('RETRY_SCOPE', '重试确认与原口播任务不一致')
        return {'requires_confirmation': True, 'confirmation': self._public_confirmation(row),
                'summary': args['summary'], 'source_task_id': source_task_id}

    def retry(self, sid, raw, run_id=''):
        raw = {key: _request_id(raw.get(key)) for key in ('source_task_id', 'client_request_id')}
        self.ss._row(sid)
        saved = self._retry_saved(sid, raw)
        if saved:
            return self._retry_result(sid, json.loads(saved['result'])['confirmation_id'], raw['source_task_id'])
        original_args, _request = self._retry_source(sid, raw['source_task_id'])
        child_id = 'speech-retry-' + _digest({'session_id': sid, 'source_task_id': raw['source_task_id']})[:40]
        return self.prepare(sid, {**original_args, 'client_request_id': child_id}, run_id,
                            source_task_id=raw['source_task_id'], retry_args=raw)

    def prepare(self, sid, raw, run_id='', *, source_task_id='', retry_args=None):
        args = self._args(raw)
        digest = _digest({**args, **({'source_task_id': source_task_id} if source_task_id else {})})
        saved = self._saved(sid, args['client_request_id'])
        if saved:
            if saved['body_digest'] != digest:
                raise _error('IDEMPOTENCY', '同一制作请求编号参数已变化')
            row = self._row(sid, args['client_request_id'])
            if retry_args:
                with self.ss._lock, self.db.transaction():
                    self._remember_retry(sid, retry_args, row['confirmation_id'])
                return self._retry_result(sid, row['confirmation_id'], source_task_id)
            return {'requires_confirmation': True, 'confirmation': self._public_confirmation(row),
                    'summary': json.loads(row['args'])['summary']}
        proof = self._proof(sid, args, source_task_id)
        with self.ss._lock, self.db.transaction():
            if retry_args:
                saved_retry = self._retry_saved(sid, retry_args)
                if saved_retry:
                    return self._retry_result(sid, json.loads(saved_retry['result'])['confirmation_id'], source_task_id)
            if self._saved(sid, args['client_request_id']):
                return self.prepare(sid, args, run_id, source_task_id=source_task_id, retry_args=retry_args)
            self._validate_current(sid, args, proof)
            public_args = {**args, 'type': ACTION, 'summary': proof['summary'],
                           'request_digest': _digest(proof['request'])}
            if source_task_id:
                public_args['source_task_id'] = source_task_id
            confirmation = self.ss._create_confirmation(sid, run_id, ACTION, public_args)
            self.db.execute('UPDATE agent_session_confirmations SET request_body=?,request_digest=? WHERE session_id=? AND confirmation_id=?',
                (_json(proof['request']), _digest(proof['request']), sid, confirmation['confirmation_id']))
            self.db.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)',
                (sid, self._key(args['client_request_id']), digest,
                 _json({'confirmation_id': confirmation['confirmation_id']}), confirmation['created_at']))
            if retry_args:
                self._remember_retry(sid, retry_args, confirmation['confirmation_id'])
        if source_task_id:
            return self._retry_result(sid, confirmation['confirmation_id'], source_task_id)
        return {'requires_confirmation': True, 'confirmation': confirmation, 'summary': proof['summary']}

    def _remember_retry(self, sid, raw, confirmation_id):
        saved = self._retry_saved(sid, raw)
        if saved:
            if json.loads(saved['result'])['confirmation_id'] != confirmation_id:
                raise _error('IDEMPOTENCY', '重试请求已绑定其它确认')
            return
        self.db.execute('INSERT INTO agent_session_idempotency(session_id,key,body_digest,result,created_at) VALUES(?,?,?,?,?)',
            (sid, 'speech_render_retry:' + raw['client_request_id'], _digest(raw),
             _json({'confirmation_id': confirmation_id}), _now()))

    def preflight(self, sid, row):
        public_args = json.loads(row['args'])
        args = self._args(public_args)
        proof = self._proof(sid, args, public_args.get('source_task_id', ''))
        if (_digest(proof['request']) != row['request_digest']
                or _digest(json.loads(row['request_body'])) != row['request_digest']):
            raise _error('INPUT_CHANGED', '视频、音轨或制作参数在核对后变化，请重新准备')
        return proof

    def claim(self, sid, row, args, proof):
        if not proof or _digest(proof['request']) != row['request_digest']:
            raise _error('INPUT_CHANGED', '制作输入核对已失效，请重新准备')
        self._validate_current(sid, self._args(args), proof)
        if args.get('request_digest') != row['request_digest']:
            raise _error('INPUT_CHANGED', '制作请求与确认摘要不一致')
        request = proof['request']
        stamp = _now()
        snapshot = {'schema': 1, 'session_id': sid, 'action': ACTION, 'task_kind': ACTION,
                    'speech_id': request['speech']['speech_id'], 'speech_revision': args['base_revision'],
                    'request_digest': _digest(request), 'summary': proof['summary'], 'frozen_at': stamp}
        if args.get('source_task_id'):
            self._retry_source(sid, args['source_task_id'])
            snapshot['source_task_id'] = args['source_task_id']
        cur = self.db.execute("UPDATE agent_session_confirmations SET state='submitting',decided_at=?,client_request_id=?,snapshot=?,updated_at=? WHERE session_id=? AND confirmation_id=? AND state='pending'",
            (stamp, request['client_request_id'], _json(snapshot), stamp, sid, row['confirmation_id']))
        if cur.rowcount != 1:
            raise _error('STALE', '制作确认已被处理')
        return {'kind': 'claimed', 'action': ACTION, 'task_kind': ACTION, 'plan_revision': 0,
                'request': request, 'snapshot': snapshot, 'client_request_id': request['client_request_id']}

    def _public(self, sid, row):
        from .agent_session_service import _is_expired
        args = json.loads(row['args'])
        state = row['state']
        if state == 'pending' and _is_expired(row['expires_at']):
            state = 'expired'
        result = {'confirmation_id': row['confirmation_id'], 'state': state,
                  **{key: args[key] for key in ('client_request_id', 'base_revision', 'video_asset_id',
                       'audio_asset_ids', 'burn_subtitles', 'summary')}, 'task_id': '',
                  'expires_at': row['expires_at'], 'created_at': row['created_at']}
        if args.get('source_task_id'):
            result['source_task_id'] = args['source_task_id']
        intent = self.db.query_one('SELECT * FROM agent_submission_intents WHERE session_id=? AND confirmation_id=?',
                                  (sid, row['confirmation_id']))
        if intent:
            task = self.ss.ctx.manager.find_by_client_request(intent['client_request_id'])
            if task:
                if not self.ss._intent_matches_task(intent, task):
                    raise _error('INPUT_CHANGED', '任务账本与本会话请求摘要不一致')
                result.update(task_id=task['task_id'], state='approved',
                    task={key: task.get(key) for key in ('task_id', 'state', 'stage', 'progress', 'message', 'result', 'error')})
            elif intent['state'] in ('pending', 'unknown'):
                result['state'] = 'unknown'
        elif state == 'submitting':
            result['state'] = 'unknown'
        return self.ss._redact(result)

    def list(self, sid, limit=60):
        rows = self.db.query('SELECT * FROM agent_session_confirmations WHERE session_id=? AND action=? ORDER BY rowid DESC LIMIT ?',
                             (sid, ACTION, limit))
        return [self._public(sid, dict(row)) for row in rows]

    def observe(self, sid, args, run_id=''):
        row = self._row(sid, args.get('client_request_id'))
        intent = self.db.query_one('SELECT * FROM agent_submission_intents WHERE session_id=? AND confirmation_id=?',
                                  (sid, row['confirmation_id']))
        if intent:
            task = self.ss.ctx.manager.find_by_client_request(intent['client_request_id'])
            if task:
                if not self.ss._intent_matches_task(intent, task):
                    raise _error('INPUT_CHANGED', '任务账本与本会话请求摘要不一致')
                submitted = self.ss._submitted_result(sid, task['request'], task, False, ACTION, 0, row['confirmation_id'])
                self.db.execute("UPDATE agent_session_confirmations SET state='approved',result=?,updated_at=? WHERE session_id=? AND confirmation_id=?",
                                (_json(submitted), _now(), sid, row['confirmation_id']))
                row = self.ss._confirmation_row(sid, row['confirmation_id'])
        return {'speech_render': self._public(sid, row)}

    def run_tool(self, sid, name, args, run_id=''):
        return {'prepare_speech_render': self.prepare, 'observe_speech_render': self.observe,
                'retry_speech_render': self.retry}[name](sid, args, run_id)
