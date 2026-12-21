"""Frozen session TTS requests and independent audio assets."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import urllib.parse
import uuid

from . import paths
from .engine.ffmpeg import FFmpegRunner
from .legacy_api import LegacyAPIError, LegacyGateway

TOOLS = ('prepare_speech_generation', 'confirm_speech_generation', 'observe_speech_generation',
         'resume_speech_generation', 'adopt_speech_generation')
ACTION = 'speech_tts_generation'
ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
ESTIMATE = {'amount': None, 'currency': None, 'source': 'unavailable', 'status': 'unavailable'}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _now():
    from .agent_session_service import now_iso
    return now_iso()


def _error(code, message, status=409):
    from .agent_session_service import SessionError
    return SessionError('E_SPEECH_' + code, message, status)


def _request_id(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise _error('ARGS', '请求编号须为 1 到 128 个字母、数字、下划线或连字符', 422)
    return value


def _base(value):
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise _error('ARGS', 'base_revision 须为正安全整数', 422)
    return value


def _identity(cap):
    return _digest({key: cap.get(key) for key in ('provider_signature', 'provider', 'protocol', 'model', 'profile', 'voice')})


def _no_reparse(path):
    path = path.absolute()
    if path.drive.startswith('\\\\'):
        raise _error('OUTPUT_SCOPE', '口播媒体须为本地路径')
    for parent in (path, *path.parents):
        try:
            stat = parent.lstat()
        except FileNotFoundError:
            continue
        if parent.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
            raise _error('OUTPUT_SCOPE', '口播文件及父目录不能使用符号链接或重解析点')
    return path


def _file(path):
    try:
        path = _no_reparse(path)
        path = path.resolve(strict=True)
        if not path.is_file():
            raise _error('OUTPUT_SCOPE', '音轨产物不是文件')
        return path
    except OSError as exc:
        raise _error('OUTPUT_NOT_READY', '音轨文件尚不可用', 404) from exc


def audio_info(path):
    path = _file(path)
    before = path.stat()
    if not 0 < before.st_size <= 100 * 1024 * 1024:
        raise _error('AUDIO_INVALID', '单段音轨须为 100 MiB 以内的文件', 422)
    runner = FFmpegRunner()
    if not runner.ffprobe:
        raise _error('AUDIO_INVALID', '缺少 ffprobe，无法核验音轨', 422)
    result = subprocess.run([runner.ffprobe, '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)],
        capture_output=True, timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        data = json.loads(result.stdout.decode())
        streams = data.get('streams') or []
        audio = next(stream for stream in streams if stream.get('codec_type') == 'audio')
        duration = float((data.get('format') or {}).get('duration') or audio.get('duration') or 0)
        fmt = str((data.get('format') or {}).get('format_name') or '').split(',')[0]
        mime = {'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'flac': 'audio/flac', 'ogg': 'audio/ogg',
                'aac': 'audio/aac', 'mov': 'audio/mp4', 'asf': 'audio/x-ms-wma'}.get(fmt)
        if result.returncode or not mime or not math.isfinite(duration) or not .05 < duration <= 900:
            raise ValueError('invalid audio metadata')
        if any(stream.get('codec_type') == 'video' for stream in streams):
            raise ValueError('video stream in speech output')
    except (ValueError, StopIteration, TypeError) as exc:
        raise _error('AUDIO_INVALID', '产物无法解析为有效音轨', 422) from exc
    fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise _error('AUDIO_CHANGED', '音轨在核验时发生变化')
    return {'mime_type': mime, 'duration_seconds': duration, 'size_bytes': before.st_size,
        'fingerprint': fingerprint, 'audio_codec': audio.get('codec_name', ''),
        'sample_rate': int(audio.get('sample_rate') or 0), 'channels': int(audio.get('channels') or 0)}


class SpeechGenerationService:
    def __init__(self, sessions):
        self.ss, self.db = sessions, sessions.db
        self.gateway = LegacyGateway(sessions.ctx)

    def _get(self, sid, gid):
        self.ss._row(sid)
        if not isinstance(gid, str) or not ID_RE.fullmatch(gid):
            raise _error('GENERATION_SCOPE', '口播生成编号无效', 404)
        row = self.db.query_one('SELECT record_json FROM agent_speech_generations WHERE session_id=? AND generation_id=?', (sid, gid))
        if not row:
            raise _error('GENERATION_SCOPE', '当前会话没有该口播生成记录', 404)
        return json.loads(row['record_json'])

    def _write(self, record):
        record['updated_at'] = _now()
        self.db.execute('UPDATE agent_speech_generations SET status=?,record_json=?,updated_at=? WHERE session_id=? AND generation_id=?',
            (record['status'], _json(record), record['updated_at'], record['session_id'], record['generation_id']))

    def _public(self, record, summary=False):
        data = {key: value for key, value in record.items() if key not in {'request', 'text_dir', 'output_dir', 'capability_identity'}}
        data['segments'] = [{key: item[key] for key in ('segment_id', 'order', 'text_digest') + (() if summary else ('text',))} for item in record['segments']]
        return self.ss._redact(data)

    def list(self, sid, limit=60):
        rows = self.db.query('SELECT record_json FROM agent_speech_generations WHERE session_id=? ORDER BY rowid DESC LIMIT ?', (sid, limit))
        return [self._public(json.loads(row['record_json']), True) for row in rows]

    def assets(self, sid, limit=120):
        rows = self.db.query('SELECT record_json FROM agent_speech_audio_assets WHERE session_id=? ORDER BY rowid DESC LIMIT ?', (sid, limit))
        return [self.ss._redact({key: value for key, value in json.loads(row['record_json']).items() if key != 'path'}) for row in rows]

    def _capability(self):
        try:
            raw = self.gateway.request('/api/tts/capability')
        except LegacyAPIError as exc:
            return {'ready': False, 'reason': exc.message, 'idempotent_submission': False}
        return raw if isinstance(raw, dict) else {'ready': False, 'reason': 'TTS 能力返回格式无效'}

    def _target(self, record, base=None):
        current = self.ss._speech_drafts().get(record['session_id'])
        if not current or current['speech_id'] != record['speech_id'] or current['revision'] != (base if base is not None else record['draft_revision']):
            raise _error('REVISION_CONFLICT', '口播文稿已更新，请重新准备或采纳')
        by_id = {item['segment_id']: item for item in current['segments']}
        for segment in record['segments']:
            actual = by_id.get(segment['segment_id'])
            if not actual or actual['order'] != segment['order'] or _digest(actual['text']) != segment['text_digest']:
                raise _error('SEGMENT_SCOPE', '分段内容或顺序已变化，请重新核对')
        return current

    def _inputs(self, record):
        root = _no_reparse(Path(record['text_dir'])).resolve(strict=True)
        checks = []
        for segment in record['segments']:
            path = _file(root / segment['text_filename'])
            if path.parent != root or _digest(path.read_bytes().decode('utf-8')) != segment['text_digest']:
                raise _error('INPUT_CHANGED', '待合成文本已变化，请重新准备')
            stat = path.stat()
            checks.append((str(path), stat.st_size, stat.st_mtime_ns))
        if {path.name for path in root.iterdir()} != {x['text_filename'] for x in record['segments']}:
            raise _error('INPUT_CHANGED', '待合成文本目录内容已变化')
        return checks

    def prepare(self, sid, args, run_id=''):
        request_id, base = _request_id(args.get('client_request_id')), _base(args.get('base_revision'))
        scope, ids = args.get('scope'), args.get('segment_ids', [])
        if scope not in ('segments', 'whole_script') or not isinstance(ids, list) or any(not isinstance(x, str) for x in ids) or len(ids) != len(set(ids)):
            raise _error('ARGS', 'scope 和 segment_ids 无效', 422)
        if scope == 'whole_script' and ids:
            raise _error('ARGS', 'whole_script 使用全部已保存分段，请省略 segment_ids', 422)
        digest = _digest(args)
        with self.ss._lock:
            replay = self.db.query_one('SELECT prepare_digest,record_json FROM agent_speech_generations WHERE session_id=? AND prepare_request_id=?', (sid, request_id))
            if replay:
                if replay['prepare_digest'] != digest:
                    raise _error('IDEMPOTENCY', '同一准备请求编号参数已变化')
                record = json.loads(replay['record_json'])
                return {'ready': not record['requirements'], 'requirements': record['requirements'], 'generation_draft': self._public(record)}
            draft = self.ss._speech_drafts().get(sid)
            if not draft or draft['revision'] != base:
                raise _error('REVISION_CONFLICT', '请先保存或重新读取当前口播文稿')
            selected = sorted([item for item in draft['segments'] if scope == 'whole_script' or item['segment_id'] in ids], key=lambda x: x['order'])
            if not selected or (scope == 'segments' and len(selected) != len(ids)):
                raise _error('SEGMENT_SCOPE', '请选择当前文稿中的有效分段', 422)
        cap = self._capability()
        requirements = [] if cap.get('ready') is True and cap.get('provider_signature') else [
            {'code': 'TTS_CAPABILITY', 'message': cap.get('reason') or '请配置可用 TTS 档案'}]
        gid, stamp = 'spg_' + uuid.uuid4().hex[:20], _now()
        text_dir = paths.work_dir() / 'speech' / sid / gid / 'texts'
        output_dir = Path(self.ss._row(sid)['output_dir']) / ('speech-' + gid + '-audio')
        _no_reparse(text_dir)
        _no_reparse(output_dir)
        text_dir.mkdir(parents=True, exist_ok=False)
        segments = []
        for index, item in enumerate(selected):
            name = '%04d_%s' % (index, _digest(item['segment_id'])[:12])
            (text_dir / (name + '.txt')).write_bytes(item['text'].encode('utf-8'))
            segments.append({**item, 'text_digest': _digest(item['text']), 'text_filename': name + '.txt', 'filename': name + '.mp3'})
        request = {'text_dir': str(text_dir), 'out_dir': str(output_dir),
            'client_request_id': 'speech-tts-' + uuid.uuid4().hex, 'provider_signature': cap.get('provider_signature', '')}
        record = {'schema_version': 1, 'generation_id': gid, 'session_id': sid, 'speech_id': draft['speech_id'],
            'draft_revision': base, 'scope': scope, 'segment_ids': [x['segment_id'] for x in segments], 'segments': segments,
            'stage': 'audio', 'kind': 'tts', 'artifact_role': 'voice_track',
            **{key: cap.get(key, '') for key in ('profile', 'provider', 'model', 'voice', 'protocol', 'provider_signature')},
            'capability_identity': _identity(cap), 'estimate': dict(ESTIMATE), 'requirements': requirements,
            'status': 'draft', 'request_state': 'not_submitted', 'job_id': '', 'outputs': [], 'error': '',
            'fee_confirmed': False, 'confirmation_id': '', 'client_request_id': request['client_request_id'],
            'request': request, 'text_dir': str(text_dir), 'output_dir': str(output_dir), 'created_at': stamp, 'updated_at': stamp}
        record['draft_digest'] = _digest({key: record[key] for key in ('session_id', 'speech_id', 'draft_revision', 'segments', 'capability_identity', 'request')})
        with self.ss._lock, self.db.transaction():
            self._target(record)
            replay = self.db.query_one('SELECT prepare_digest,record_json FROM agent_speech_generations WHERE session_id=? AND prepare_request_id=?', (sid, request_id))
            if replay:
                if replay['prepare_digest'] != digest:
                    raise _error('IDEMPOTENCY', '同一准备请求编号参数已变化')
                existing = json.loads(replay['record_json'])
                return {'ready': not existing['requirements'], 'requirements': existing['requirements'], 'generation_draft': self._public(existing)}
            self.db.execute('INSERT INTO agent_speech_generations(generation_id,session_id,prepare_request_id,prepare_digest,status,record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                (gid, sid, request_id, digest, 'draft', _json(record), stamp, stamp))
            self.ss.append_event(sid, run_id, 'speech_generation_prepared', {'generation_id': gid, 'speech_id': record['speech_id'], 'draft_revision': base, 'segment_count': len(segments)})
        return {'ready': not requirements, 'requirements': requirements, 'generation_draft': self._public(record)}

    def confirmation(self, sid, args, run_id=''):
        _request_id(args.get('client_request_id'))
        if args.get('cost_confirmed') is not True:
            raise _error('USER_ACTION', '请先核对服务商费用并勾选确认', 422)
        record = self._get(sid, args.get('generation_id'))
        cap = self._capability()
        self._inputs(record)
        with self.ss._lock, self.db.transaction():
            record = self._get(sid, record['generation_id'])
            self._target(record)
            if record['status'] != 'draft' or record['draft_digest'] != args.get('draft_digest') or _identity(cap) != record['capability_identity']:
                raise _error('STALE', '文稿或 TTS 档案已变化，请重新准备')
            if record['requirements'] or cap.get('ready') is not True:
                raise _error('CAPABILITY', '请先补齐 TTS 准备条件')
            if record['confirmation_id']:
                old = self.ss._confirmation_row(sid, record['confirmation_id'])
                from .agent_session_service import _is_expired
                if old['state'] == 'pending' and not _is_expired(old['expires_at']):
                    return {'requires_confirmation': True, 'confirmation': self.confirmation_public(old)}
            payload = {key: record[key] for key in ('generation_id', 'draft_digest', 'speech_id', 'draft_revision',
                'segment_ids', 'profile', 'provider', 'model', 'voice', 'provider_signature', 'estimate', 'stage', 'kind', 'artifact_role')}
            payload.update(segment_count=len(record['segments']), cost_confirmed=True, fee_confirmed=False,
                message='请到服务商核对实际费用，当前接口未提供可强制执行的金额上限。')
            confirmation = self.ss._create_confirmation(sid, run_id, ACTION, payload)
            record['confirmation_id'] = confirmation['confirmation_id']
            self._write(record)
            return {'requires_confirmation': True, 'confirmation': self.confirmation_public(confirmation)}

    @staticmethod
    def confirmation_public(row):
        row = dict(row)
        args = json.loads(row['args']) if isinstance(row.get('args'), str) else row.get('args', {})
        return {**{key: row.get(key) for key in ('confirmation_id', 'action', 'digest', 'state', 'created_at', 'expires_at')},
            'args': args, 'payload': args, 'type': 'tts_generation'}

    def confirmation_capability(self, sid, row):
        args = json.loads(row['args']) if isinstance(row.get('args'), str) else row['args']
        cap = self._capability()
        cap['_input_checks'] = self._inputs(self._get(sid, args['generation_id']))
        return cap

    def claim(self, sid, row, args, cap):
        record = self._get(sid, args.get('generation_id'))
        self._target(record)
        if record['status'] != 'draft' or record['confirmation_id'] != row['confirmation_id'] or record['draft_digest'] != args.get('draft_digest'):
            raise _error('STALE', '口播生成确认已失效')
        if not cap or cap.get('ready') is not True or _identity(cap) != record['capability_identity']:
            raise _error('STALE', 'TTS 档案已变化，请重新准备')
        for filename, size, mtime in cap.get('_input_checks', []):
            stat = Path(filename).stat()
            if (stat.st_size, stat.st_mtime_ns) != (size, mtime):
                raise _error('INPUT_CHANGED', '待合成文本在确认时发生变化')
        if len(cap.get('_input_checks', [])) != len(record['segments']):
            raise _error('INPUT_CHANGED', '待合成文本校验不完整')
        pending = self.db.query_one("SELECT 1 FROM agent_speech_generations WHERE session_id=? AND generation_id<>? AND status IN ('unknown','submitting')", (sid, record['generation_id']))
        if pending:
            raise _error('SUBMIT_UNKNOWN', '当前会话还有待恢复的 TTS 提交')
        stamp = _now()
        record.update(status='submitting', request_state='unknown', fee_confirmed=True)
        self._write(record)
        changed = self.db.execute("UPDATE agent_session_confirmations SET state='submitting',decided_at=?,updated_at=?,client_request_id=?,request_body=?,request_digest=?,snapshot=? WHERE session_id=? AND confirmation_id=? AND state='pending'",
            (stamp, stamp, record['client_request_id'], _json(record['request']), _digest(record['request']),
             _json({'generation_id': record['generation_id'], 'draft_revision': record['draft_revision'], 'fee_confirmed': True}), sid, row['confirmation_id']))
        if changed.rowcount != 1:
            raise _error('STALE', '确认已被其他请求处理')
        return {'kind': 'claimed', 'action': ACTION, 'generation_id': record['generation_id']}

    def reject(self, sid, args):
        record = self._get(sid, args['generation_id'])
        record.update(status='rejected', fee_confirmed=False)
        self._write(record)

    def submit(self, sid, gid):
        record = self._get(sid, gid)
        try:
            self._inputs(record)
            response = self.gateway.request('/api/tts/jobs', 'POST', record['request'], timeout=600)
            job = response.get('job_id') if isinstance(response, dict) else ''
            if not isinstance(job, str) or not ID_RE.fullmatch(job):
                raise _error('SUBMIT_UNKNOWN', 'TTS 响应缺少有效 job_id')
        except Exception as exc:
            rejected = isinstance(exc, LegacyAPIError) and exc.status in (400, 403, 409, 410, 422)
            with self.ss._lock, self.db.transaction():
                record = self._get(sid, gid)
                record.update(status='error' if rejected else 'unknown', request_state='resolved' if rejected else 'unknown',
                    error=self.ss._redact_text(str(getattr(exc, 'message', '') or exc))[:500])
                self._write(record)
                self.ss.append_event(sid, '', 'speech_generation_submission', {'generation_id': gid, 'status': record['status']})
            return {'generation': self._public(record), 'code': 'E_SPEECH_SUBMIT_REJECTED' if rejected else 'E_SPEECH_SUBMIT_UNKNOWN', 'message': record['error']}
        with self.ss._lock, self.db.transaction():
            record = self._get(sid, gid)
            record.update(status='queued', request_state='submitted', job_id=job, error='')
            self._write(record)
            self.ss.append_event(sid, '', 'speech_generation_submitted', {'generation_id': gid, 'job_id': job})
        return {'generation': self._public(record)}

    def _job(self, record):
        if not record['job_id']:
            raise _error('OUTPUT_NOT_READY', 'TTS 作业尚未登记')
        try:
            raw = self.gateway.request('/api/jobs/' + urllib.parse.quote(record['job_id'], safe=''))
        except LegacyAPIError as exc:
            raise _error('JOB_EXPIRED' if exc.status in (404, 410) else 'JOB_UNAVAILABLE', 'TTS 作业不可查询', 410 if exc.status in (404, 410) else 503) from exc
        if not isinstance(raw, dict) or str(raw.get('id') or '') != record['job_id'] or raw.get('module') != 'tts_batch':
            raise _error('OUTPUT_SCOPE', 'TTS 作业归属不符')
        submission = raw.get('submission') if isinstance(raw.get('submission'), dict) else {}
        for key in ('client_request_id', 'provider_signature'):
            if (raw.get(key) or submission.get(key)) != record[key]:
                raise _error('OUTPUT_SCOPE', 'TTS 作业请求或档案签名与冻结记录不符')
        return raw

    def _paths(self, record, raw):
        outputs = raw.get('outputs') if isinstance(raw.get('outputs'), list) else []
        found = {}
        expected = {segment['filename'] for segment in record['segments']}
        root = _no_reparse(Path(record['output_dir'])).resolve(strict=False)
        for value in outputs:
            if not isinstance(value, str):
                raise _error('OUTPUT_SCOPE', '音频输出路径格式无效')
            path = _file(Path(value))
            if path.parent != root or path.name not in expected or path.name in found:
                raise _error('OUTPUT_SCOPE', 'TTS 输出不属于冻结目录或分段')
            found[path.name] = path
        if raw.get('status') == 'done' and len(found) != len(expected):
            raise _error('OUTPUT_SCOPE', 'TTS 成功作业的输出数量与冻结分段不符')
        return found

    def _output(self, record, raw, index):
        if type(index) is not int or not 0 <= index < len(record['segments']):
            raise _error('OUTPUT_SCOPE', '音轨输出索引无效', 422)
        segment = record['segments'][index]
        path = self._paths(record, raw).get(segment['filename'])
        if path is None:
            raise _error('OUTPUT_NOT_READY', '本分段音轨尚未生成', 404)
        return segment, path

    @staticmethod
    def _url(sid, gid, index):
        return f'/api/v1/agent/sessions/{sid}/speech-generations/{gid}/outputs/{index}/media'

    def observe(self, sid, args, run_id=''):
        record = self._get(sid, args.get('generation_id'))
        if record.get('copy_origin'):
            return {'generation': self._public(record)}
        if not record['job_id']:
            return {'generation': self._public(record)}
        raw = self._job(record)
        found, outputs = self._paths(record, raw), []
        for index, segment in enumerate(record['segments']):
            adopted = record.get('adopted_assets', {})
            item = {'index': index, 'segment_id': segment['segment_id'], 'order': segment['order'], 'name': segment['filename'],
                'media_kind': 'audio', 'available': False, 'duration_seconds': None, 'mime_type': '',
                'media_url': self._url(sid, record['generation_id'], index), 'asset_id': adopted.get(str(index), ''), 'imported': str(index) in adopted}
            path = found.get(segment['filename'])
            if path is not None:
                item.update(audio_info(path), available=True)
            outputs.append(item)
        with self.ss._lock, self.db.transaction():
            record = self._get(sid, record['generation_id'])
            record.update(status='adopted' if len(record.get('adopted_assets', {})) == len(record['segments']) else str(raw.get('status') or 'unknown'),
                request_state='resolved' if raw.get('status') in ('done', 'error', 'cancelled', 'interrupted') else 'submitted',
                outputs=outputs, error=self.ss._redact_text(str(raw.get('error') or ''))[:500])
            self._write(record)
        return {'generation': self._public(record)}

    def media(self, sid, gid, index):
        record = self._get(sid, gid)
        if record.get('copy_origin'):
            asset = self.db.query_one('SELECT record_json FROM agent_speech_audio_assets WHERE session_id=? AND generation_id=? AND output_index=?',
                                      (sid, gid, index))
            if asset:
                record_asset = json.loads(asset['record_json'])
                path = _file(Path(record_asset['path']))
                info = audio_info(path)
                if info['fingerprint'] != record_asset.get('fingerprint'):
                    raise _error('AUDIO_CHANGED', '副本音轨内容已变化，请重新核对')
                return path, info['mime_type']
            proof = (record.get('copied_local_outputs') or {}).get(str(index))
            if not isinstance(proof, dict) or not proof.get('path'):
                raise _error('OUTPUT_SCOPE', '副本未采纳此分段音轨', 404)
            path = _file(Path(proof['path']))
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns) != (proof.get('size'), proof.get('mtime_ns')):
                raise _error('AUDIO_CHANGED', '副本音轨内容已变化，请重新核对')
            return path, audio_info(path)['mime_type']
        _segment, path = self._output(record, self._job(record), index)
        info = audio_info(path)
        adopted = self.db.query_one('SELECT record_json FROM agent_speech_audio_assets WHERE session_id=? AND generation_id=? AND output_index=?', (sid, gid, index))
        if adopted:
            asset = json.loads(adopted['record_json'])
            if info['fingerprint'] != asset['fingerprint']:
                raise _error('AUDIO_CHANGED', '已采纳音轨文件内容发生变化，请核对原产物')
        return path, info['mime_type']

    def resume(self, sid, args, run_id=''):
        record = self._get(sid, args.get('generation_id'))
        if args.get('client_request_id') != record['client_request_id']:
            raise _error('ARGS', '恢复必须使用原 TTS 请求编号', 422)
        if record['job_id']:
            return self.observe(sid, args)
        if record['status'] != 'unknown' or record.get('fee_confirmed') is not True:
            raise _error('STALE', '该 TTS 记录不能恢复提交')
        cap = self._capability()
        if cap.get('idempotent_submission') is not True:
            raise _error('RESUME_UNSUPPORTED', 'TTS 服务未声明提交幂等')
        if _identity(cap) != record['capability_identity']:
            raise _error('STALE', 'TTS 档案已变化，请恢复原配置后再恢复')
        self._inputs(record)
        with self.ss._lock, self.db.transaction():
            record = self._get(sid, record['generation_id'])
            if record['status'] != 'unknown':
                raise _error('STALE', '原请求正在处理，请查询原记录')
            record['status'] = 'submitting'
            self._write(record)
        result = self.submit(sid, record['generation_id'])
        self.db.execute('UPDATE agent_session_confirmations SET state=?,result=?,updated_at=? WHERE session_id=? AND confirmation_id=?',
            ('approved' if result['generation']['job_id'] else 'unknown', _json(result), _now(), sid, record['confirmation_id']))
        return result

    def adopt(self, sid, args, run_id=''):
        request_id, base = _request_id(args.get('client_request_id')), _base(args.get('base_revision'))
        digest = _digest(args)

        def replay():
            row = self.db.query_one('SELECT * FROM agent_speech_generation_adoptions WHERE session_id=? AND client_request_id=?', (sid, request_id))
            if not row:
                return None
            if row['body_digest'] != digest:
                raise _error('ADOPT_IDEMPOTENCY', '同一采纳请求编号参数已变化')
            return json.loads(row['result_json'])

        with self.ss._lock:
            existing = replay()
            if existing:
                return existing
            record = self._get(sid, args.get('generation_id'))
            self._target(record, base)
        raw = self._job(record)
        if raw.get('status') != 'done':
            raise _error('OUTPUT_NOT_READY', 'TTS 作业尚未成功完成')
        index = args.get('output_index')
        segment, path = self._output(record, raw, index)
        if args.get('segment_id') != segment['segment_id']:
            raise _error('SEGMENT_SCOPE', '采纳目标与冻结分段不符', 422)
        info, stat = audio_info(path), path.stat()
        with self.ss._lock, self.db.transaction():
            existing = replay()
            if existing:
                return existing
            record = self._get(sid, record['generation_id'])
            document = self._target(record, base)
            if str(index) in record.get('adopted_assets', {}):
                raise _error('ADOPT_IDEMPOTENCY', '该音轨已采纳，请读取原结果')
            current = path.stat()
            if path.is_symlink() or (stat.st_size, stat.st_mtime_ns) != (current.st_size, current.st_mtime_ns):
                raise _error('AUDIO_CHANGED', '音轨在采纳时发生变化')
            asset_id, stamp = 'speech_audio_' + uuid.uuid4().hex[:20], _now()
            asset = {'asset_id': asset_id, 'session_id': sid, 'speech_id': record['speech_id'], 'generation_id': record['generation_id'],
                'segment_id': segment['segment_id'], 'order': segment['order'], 'asset_role': 'voice_track', 'media_kind': 'audio',
                **info, 'source_segment_text_digest': segment['text_digest'], 'speech_revision': record['draft_revision'],
                'adopted_speech_revision': base, 'path': str(path), 'created_at': stamp, 'media_url': self._url(sid, record['generation_id'], index)}
            self.db.execute('INSERT INTO agent_speech_audio_assets(asset_id,session_id,speech_id,generation_id,segment_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (asset_id, sid, record['speech_id'], record['generation_id'], segment['segment_id'], index, _json(asset), stamp))
            record.setdefault('adopted_assets', {})[str(index)] = asset_id
            record['status'] = 'adopted' if len(record['adopted_assets']) == len(record['segments']) else 'done'
            for output in record['outputs']:
                if output['index'] == index:
                    output.update(asset_id=asset_id, imported=True)
            self._write(record)
            public_asset = {key: value for key, value in asset.items() if key != 'path'}
            binding = {key: public_asset[key] for key in ('speech_id', 'segment_id', 'order', 'asset_id', 'asset_role', 'duration_seconds', 'speech_revision', 'adopted_speech_revision')}
            binding['source_generation_id'] = record['generation_id']
            result = {'session_id': sid, 'speech_draft': document, 'speech_audio_assets': self.assets(sid), 'generation': self._public(record), 'asset': public_asset, 'binding': binding}
            self.db.execute('INSERT INTO agent_speech_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,speech_revision) VALUES(?,?,?,?,?,?,?)',
                (sid, request_id, record['generation_id'], index, digest, _json(result), base))
            self.ss.append_event(sid, run_id, 'speech_generation_adopted', {'generation_id': record['generation_id'], 'segment_id': segment['segment_id'], 'asset_id': asset_id})
            return result

    def recover_submissions(self):
        rows = self.db.query("SELECT record_json FROM agent_speech_generations WHERE status='submitting'")
        for row in rows:
            with self.ss._lock, self.db.transaction():
                record = json.loads(row['record_json'])
                record.update(status='unknown', request_state='unknown', error='进程重启，原 TTS 提交结果待恢复')
                self._write(record)
                self.db.execute("UPDATE agent_session_confirmations SET state='unknown',updated_at=? WHERE session_id=? AND confirmation_id=? AND state='submitting'", (_now(), record['session_id'], record['confirmation_id']))
        return len(rows)

    def run_tool(self, sid, name, args, run_id=''):
        return {'prepare_speech_generation': self.prepare, 'confirm_speech_generation': self.confirmation,
                'observe_speech_generation': self.observe, 'resume_speech_generation': self.resume,
                'adopt_speech_generation': self.adopt}[name](sid, args, run_id)
