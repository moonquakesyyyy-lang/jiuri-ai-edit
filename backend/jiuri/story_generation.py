"""Frozen story-shot video requests, legacy jobs and atomic session adoption."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import urllib.parse
import uuid
import warnings

from .engine.ffmpeg import FFmpegRunner, VIDEO_EXTS
from .legacy_api import LegacyAPIError, LegacyGateway

TOOL_NAMES = (
    'prepare_story_shot_generation', 'confirm_story_shot_generation',
    'observe_story_generation', 'resume_story_generation', 'adopt_story_generation',
)
ACTION = 'story_shot_generation'
_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
_ESTIMATE = {'amount': None, 'currency': None, 'source': 'unavailable', 'status': 'unavailable'}
_FEE_NOTE = '当前服务未提供价格和强制金额上限，请到服务商核对实际费用后确认生成。'
IMAGE_EXTS = {'.png', '.jpg', '.jpeg'}
IMAGE_MAX_BYTES = 20 * 1024 * 1024
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MAX_SIDE = 8192


def _image_info(path):
    from PIL import Image

    try:
        before = path.stat()
        if before.st_size <= 0 or before.st_size > IMAGE_MAX_BYTES:
            raise _error('IMAGE_LIMIT', '图片须为 20 MiB 以内的 PNG 或 JPEG', 422)
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(path) as picture:
                image_format, dimensions = picture.format, picture.size
                if image_format not in ('PNG', 'JPEG') or getattr(picture, 'n_frames', 1) != 1:
                    raise _error('IMAGE_INVALID', '关键帧须为单张 PNG 或 JPEG 图片', 422)
                width, height = dimensions
                if min(width, height) <= 0 or max(width, height) > IMAGE_MAX_SIDE or width * height > IMAGE_MAX_PIXELS:
                    raise _error('IMAGE_LIMIT', '图片边长上限 8192，像素总数上限 4000 万', 422)
                picture.verify()
            with Image.open(path) as picture:
                picture.load()
        fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise _error('REFERENCE_CHANGED', '图片在校验过程中发生变化，请重新读取', 422)
        return {'width': width, 'height': height, 'size_bytes': before.st_size,
            'fingerprint': fingerprint, 'mime_type': 'image/png' if image_format == 'PNG' else 'image/jpeg'}
    except Exception as exc:
        from .agent_session_service import SessionError
        if isinstance(exc, SessionError):
            raise
        raise _error('IMAGE_INVALID', '图片无法完整解码为 PNG 或 JPEG', 422) from exc


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def _error(code, message, status=409):
    from .agent_session_service import SessionError
    return SessionError('E_STORY_GENERATION_' + code, message, status)


def _request_id(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise _error('ARGS', 'client_request_id 必须为 1 到 128 个字符', 422)
    return value.strip()


def _revision(value):
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise _error('ARGS', 'base_story_revision 必须是正安全整数', 422)
    return value


def _shot_digest(content, shot):
    return _digest({'shot': shot, 'style': content.get('style', ''),
        'characters': [x for x in content.get('characters', []) if x['character_id'] in shot['character_ids']],
        'scene': next((x for x in content.get('scenes', []) if x['scene_id'] == shot['scene_id']), None)})


def _shot_anchor_digest(content, shot):
    anchor = {key: value for key, value in shot.items() if key != 'source_asset_ids'}
    return _digest({'shot': anchor, 'style': content.get('style', ''),
        'characters': [x for x in content.get('characters', []) if x['character_id'] in shot['character_ids']],
        'scene': next((x for x in content.get('scenes', []) if x['scene_id'] == shot['scene_id']), None)})


class StoryGenerationService:
    def __init__(self, sessions):
        self.ss = sessions
        self.db = sessions.db
        self.gateway = LegacyGateway(sessions.ctx)

    def _now(self):
        from .agent_session_service import now_iso
        return now_iso()

    def get(self, sid, gid):
        self.ss._row(sid)
        row = self.db.query_one('SELECT record_json FROM agent_story_generations WHERE session_id=? AND generation_id=?', (sid, gid))
        if not row:
            raise _error('NOT_FOUND', '当前会话没有该镜头生成记录', 404)
        return json.loads(row['record_json'])

    def _write(self, record):
        record['updated_at'] = self._now()
        self.db.execute('UPDATE agent_story_generations SET status=?,record_json=?,updated_at=? WHERE session_id=? AND generation_id=?',
            (record['status'], _json(record), record['updated_at'], record['session_id'], record['generation_id']))

    def public(self, record, summary=False):
        hidden = {'request', 'capability_identity', 'confirmation_request_id', 'prepare_digest', 'output_dir'}
        result = {key: deepcopy(value) for key, value in record.items() if key not in hidden}
        result = self.ss._redact(result)
        if summary:
            result.pop('prompt', None)
            result['outputs'] = result.get('outputs', [])[:8]
        return result

    def list(self, sid, limit=60):
        rows = self.db.query('SELECT record_json FROM agent_story_generations WHERE session_id=?', (sid,))
        records = [json.loads(row['record_json']) for row in rows]
        records.sort(key=lambda record: (str(record.get('updated_at') or ''), str(record.get('created_at') or '')), reverse=True)
        return [self.public(record, summary=True) for record in records[:max(1, min(200, int(limit)))] ]

    def media_assets(self, sid, limit=120):
        rows = self.db.query('SELECT record_json FROM agent_story_media_assets WHERE session_id=? ORDER BY rowid DESC LIMIT ?', (sid, limit))
        return [self._public_asset(json.loads(row['record_json'])) for row in rows]

    def _existing_adoption(self, sid, generation_id, output_index, base):
        row = self.db.query_one('SELECT record_json FROM agent_story_media_assets WHERE session_id=? AND generation_id=? AND output_index=?',
            (sid, generation_id, output_index))
        if not row:
            return None
        asset = json.loads(row['record_json'])
        generation = self.get(sid, generation_id)
        saved_story = self.ss._story_drafts().get(sid, base)
        if not saved_story or saved_story['story_id'] != asset['story_id']:
            raise _error('REVISION_CONFLICT', '采纳资产所属故事版本已变化，请重新读取当前故事')
        if self.ss._story_drafts().get(sid)['revision'] != base:
            raise _error('REVISION_CONFLICT', '故事修订已变化，请读取当前故事后重试')
        shot = next((item for item in saved_story['content']['shots'] if item['shot_id'] == asset['shot_id']), None)
        if not shot or _shot_anchor_digest(saved_story['content'], shot) != asset.get('shot_anchor_digest'):
            raise _error('SHOT_CONFLICT', '生成目标的镜头、角色或场景已变化')
        current = self.ss._row(sid)
        manifest = deepcopy(current['asset_manifest'] or {'revision': 0, 'root': '', 'assets': [], 'errors': []})
        manifest['revision'] = int(current['asset_manifest_revision'] or 0)
        content = deepcopy(saved_story['content'])
        target = next(item for item in content['shots'] if item['shot_id'] == asset['shot_id'])
        binding = ({key: asset[key] for key in ('shot_id', 'asset_id', 'asset_role', 'source_generation_id',
                    'story_revision', 'adopted_story_revision')} if asset['media_kind'] == 'image' else {
                    'shot_id': asset['shot_id'], 'asset_id': asset['asset_id'], 'source_start_seconds': 0,
                    'source_end_seconds': min(float(shot['duration_seconds']), float(asset.get('duration') or 0)),
                    'story_revision': asset['story_revision'], 'adopted_story_revision': base})
        target['source_asset_ids'] = list(dict.fromkeys([*target['source_asset_ids'], asset['asset_id']]))
        source = self.db.query_one('SELECT source_text FROM agent_session_story_revisions WHERE session_id=? AND revision=?', (sid, base))
        with self.db.transaction():
            saved = self.ss._story_drafts().save(sid, content, base, 'story-readopt:' + uuid.uuid4().hex,
                source_text=source['source_text'] if source else '', run_id='')
            generation = self.get(sid, generation_id)
            binding['adopted_story_revision'] = saved['revision']
            generation.update(status='adopted', request_state='resolved', output_asset_id=asset['asset_id'],
                source_asset_id=asset['asset_id'], adopted_revision=saved['revision'], binding=binding)
            self._write(generation)
            result = {'session_id': sid, 'story_draft': saved, 'manifest': manifest,
                'generation': self.public(generation), 'asset': self._public_asset(asset),
                'story_media_assets': self.media_assets(sid, limit=10_000), 'binding': binding}
            self.db.execute('INSERT INTO agent_story_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,base_revision,adopted_revision) VALUES(?,?,?,?,?,?,?,?)',
                (sid, 'readopt:' + uuid.uuid4().hex, generation_id, output_index,
                 _digest({'generation_id': generation_id, 'output_index': output_index, 'base_story_revision': base}),
                 _json(result), base, saved['revision']))
        return result

    def _public_asset(self, asset):
        return self.ss._redact({key: value for key, value in asset.items() if key != 'path'})

    def _reference(self, sid, asset_id, story_id, shot_id):
        row = self.db.query_one('SELECT record_json FROM agent_story_media_assets WHERE session_id=? AND asset_id=?', (sid, asset_id))
        if not row:
            raise _error('REFERENCE_SCOPE', '请选择本会话已采纳的镜头关键帧', 422)
        asset = json.loads(row['record_json'])
        if asset['story_id'] != story_id or asset['shot_id'] != shot_id:
            raise _error('REFERENCE_SCOPE', '关键帧与当前故事镜头不一致', 422)
        if asset.get('media_kind') != 'image' or asset.get('asset_role') != 'keyframe':
            raise _error('REFERENCE_KIND', '参考素材须为已采纳的镜头关键帧图片', 422)
        source = self.get(sid, asset['source_generation_id'])
        if source.get('status') != 'adopted' or source.get('output_asset_id') != asset_id:
            raise _error('REFERENCE_SCOPE', '关键帧还未完成采纳', 422)
        current_story = self.ss._story_drafts().get(sid)
        current_shot = next((item for item in (current_story or {}).get('content', {}).get('shots', [])
            if item['shot_id'] == asset['shot_id']), None)
        if not current_shot or _shot_anchor_digest(current_story['content'], current_shot) != asset.get('shot_anchor_digest'):
            raise _error('REFERENCE_SCOPE', '关键帧故事或镜头锚点已变化', 422)
        try:
            path = Path(asset['path'])
            if path.is_symlink() or not path.is_file():
                raise _error('REFERENCE_CHANGED', '关键帧文件已变化，请重新采纳图片', 422)
            info = _image_info(path)
        except Exception as exc:
            raise _error('REFERENCE_CHANGED', '关键帧文件已变化，请重新采纳图片', 422) from exc
        if any(info[key] != asset[key] for key in ('fingerprint', 'width', 'height', 'size_bytes', 'mime_type')):
            raise _error('REFERENCE_CHANGED', '关键帧文件已变化，请重新采纳图片', 422)
        return asset

    def _validate_references(self, record):
        checks = []
        for frozen in record.get('reference_assets') or []:
            asset = self._reference(record['session_id'], frozen['asset_id'], record['story_id'], record['shot_id'])
            if asset['fingerprint'] != frozen['fingerprint']:
                raise _error('REFERENCE_CHANGED', '已核对关键帧内容发生变化，请重新准备生成', 422)
            stat = Path(asset['path']).stat()
            checks.append({'asset_id': asset['asset_id'], 'path': asset['path'],
                'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns})
        return checks

    def _claim_reference_checks(self, record, checks):
        if len(checks or []) != len(record.get('reference_assets') or []):
            raise _error('REFERENCE_CHANGED', '关键帧校验记录缺失，请重新核对生成')
        for check in checks or []:
            path = Path(check['path'])
            try:
                stat = path.stat()
                valid = not path.is_symlink() and (stat.st_size, stat.st_mtime_ns) == (check['size'], check['mtime_ns'])
            except OSError:
                valid = False
            if not valid:
                raise _error('REFERENCE_CHANGED', '关键帧在确认时发生变化，请重新核对生成')

    def recover_submissions(self):
        """Release claims left by a previous process for explicit request recovery."""
        recovered = []
        rows = self.db.query("SELECT session_id,generation_id FROM agent_story_generations WHERE status='submitting'")
        for row in rows:
            sid, gid = row['session_id'], row['generation_id']
            with self.ss._lock, self.db.transaction():
                record = self.get(sid, gid)
                if record['status'] != 'submitting':
                    continue
                record.update(status='unknown', request_state='unknown', error='进程重启时提交结果未知，请查询或按原请求恢复')
                self._write(record)
                if record.get('confirmation_id'):
                    self.db.execute("UPDATE agent_session_confirmations SET state='unknown',updated_at=? WHERE session_id=? AND confirmation_id=? AND state='submitting'",
                        (self._now(), sid, record['confirmation_id']))
                self.ss.append_event(sid, '', 'story_generation_submission_unknown',
                    {'generation_id': gid, 'client_request_id': record['client_request_id'], 'reason': 'process_restart'})
                recovered.append(gid)
        return recovered

    def _capability(self, kind, resolution):
        try:
            result = self.gateway.request('/api/image/capability') if kind == 'image' else self.gateway.request('/api/video/capability', query={'kind': kind, 'resolution': resolution})
        except LegacyAPIError as exc:
            return {'ready': False, 'reason': exc.message, 'provider_signature': '', 'model': ''}
        if not isinstance(result, dict):
            raise _error('CAPABILITY', '视频模型能力返回格式无效')
        return result

    @staticmethod
    def _identity(cap):
        identity = {key: cap.get(key) for key in ('provider_signature', 'profile', 'provider', 'protocol', 'endpoint', 'model', 'default_resolution')}
        if 'sizes' in cap:
            identity['sizes'] = cap['sizes']
        return _digest(identity)

    @staticmethod
    def _requirements(cap, options, shot_id):
        issues = []

        def add(code, text):
            issues.append({'code': code, 'message': str(text), 'shot_id': shot_id})

        if 'size' in options:
            if cap.get('ready') is not True:
                add('IMAGE_MODEL_REQUIRED', cap.get('reason') or '请先配置可用的图像模型')
            if not cap.get('provider_signature') or not cap.get('model'):
                add('IMAGE_MODEL_SIGNATURE_REQUIRED', '图像模型需要返回可冻结的模型名称与服务商签名')
            if options['size'] not in (cap.get('sizes') or []):
                add('IMAGE_SIZE', '当前图像模型不支持所选尺寸')
            return issues

        if cap.get('ready') is not True:
            add('VIDEO_MODEL_REQUIRED', cap.get('reason') or '请先配置可用的视频模型')
        if not cap.get('provider_signature') or not cap.get('model'):
            add('VIDEO_MODEL_SIGNATURE_REQUIRED', '视频模型需要返回可冻结的模型名称与服务商签名')
        seconds = options['duration']
        values = cap.get('duration_values')
        low, high = cap.get('duration_min', 1), cap.get('duration_max', 30)
        if ((isinstance(values, list) and values and seconds not in values)
                or not isinstance(low, (int, float)) or not isinstance(high, (int, float))
                or seconds < low or seconds > high):
            add('VIDEO_DURATION', cap.get('duration_note') or '当前时长超出模型支持范围')
        resolution = options['resolution']
        resolutions = cap.get('resolution_values')
        if cap.get('resolution_error'):
            add('VIDEO_RESOLUTION', cap['resolution_error'])
        elif resolution and isinstance(resolutions, list) and resolutions and resolution.lower() not in [str(x).lower() for x in resolutions]:
            add('VIDEO_RESOLUTION', '当前模型不支持所选分辨率')
        return issues

    def _story_target(self, sid, base, shot_id):
        document = self.ss._story_drafts().get(sid)
        if not document or document['revision'] != base:
            raise _error('REVISION_CONFLICT', '故事修订已变化，请读取当前故事后重试')
        shot = next((x for x in document['content']['shots'] if x['shot_id'] == shot_id), None)
        if not shot:
            raise _error('SHOT_CONFLICT', '镜头不在当前故事修订中')
        return document, shot

    def _frozen_target(self, record, base=None, allow_adoptions=False):
        sid = record['session_id']
        document = self.ss._story_drafts().get(sid)
        if not document or document['story_id'] != record['story_id']:
            raise _error('REVISION_CONFLICT', '生成目标的故事已变化')
        current = document['revision']
        if base is not None and current != base:
            raise _error('REVISION_CONFLICT', '故事修订已变化，请读取当前故事后重试')
        if current != record['story_revision'] and not allow_adoptions:
            raise _error('REVISION_CONFLICT', '故事已编辑，请按当前修订重新准备生成')
        shot = next((x for x in document['content']['shots'] if x['shot_id'] == record['shot_id']), None)
        use_anchor = allow_adoptions and bool(record.get('shot_anchor_digest'))
        expected_digest = record['shot_anchor_digest'] if use_anchor else record['shot_digest']
        actual_digest = _shot_anchor_digest(document['content'], shot) if shot and use_anchor else (
            _shot_digest(document['content'], shot) if shot else '')
        if not shot or actual_digest != expected_digest:
            raise _error('SHOT_CONFLICT', '生成目标的镜头、角色或场景已变化')
        return document, shot

    def prepare(self, sid, args, run_id=''):
        base = _revision(args.get('base_story_revision'))
        request_id = _request_id(args.get('client_request_id'))
        kind = args.get('kind', 't2v')
        references = args.get('reference_asset_ids', [])
        if kind not in ('t2v', 'i2v', 'image'):
            raise _error('KIND', '请选择 image、t2v 或 i2v', 422)
        if not isinstance(references, list) or (kind != 'i2v' and references) or (kind == 'i2v' and
                (len(references) != 1 or not isinstance(references[0], str))):
            raise _error('REFERENCE_SCOPE', '图生视频需要选择本镜头已采纳的一张关键帧', 422)
        body_digest = _digest(args)
        with self.ss._lock:
            replay = self.db.query_one('SELECT prepare_digest,record_json FROM agent_story_generations WHERE session_id=? AND prepare_request_id=?', (sid, request_id))
            if replay:
                if replay['prepare_digest'] != body_digest:
                    raise _error('IDEMPOTENCY', '同一准备请求编号提交了不同参数')
                record = json.loads(replay['record_json'])
                return {'ready': not record['requirements'], 'requirements': record['requirements'], 'generation_draft': self.public(record)}
            document, shot = self._story_target(sid, base, args.get('shot_id'))
        options = args.get('options') or {}
        if not isinstance(options, dict):
            raise _error('ARGS', '生成参数须为对象', 422)
        if kind == 'image':
            if set(options) - {'size', 'count'} or options.get('count', 1) != 1 or type(options.get('count', 1)) is not int:
                raise _error('ARGS', '关键帧参数支持 size 和 count=1', 422)
            if not isinstance(options.get('size', '1024x1024'), str):
                raise _error('ARGS', '图片尺寸须为字符串', 422)
            options = {'size': options.get('size', '1024x1024'), 'count': 1}
        else:
            if set(options) - {'duration', 'aspect', 'resolution'}:
                raise _error('ARGS', '视频参数仅支持 duration、aspect、resolution', 422)
            duration = options.get('duration', math.ceil(shot['duration_seconds']))
            if type(duration) not in (int, float) or not math.isfinite(duration) or duration != int(duration) or not 1 <= duration <= 30 or duration < shot['duration_seconds'] - .05:
                raise _error('ARGS', '生成时长须为 1 到 30 秒的整数，且覆盖故事镜头时长', 422)
            if any(not isinstance(options.get(key, ''), str) for key in ('aspect', 'resolution')):
                raise _error('ARGS', '画幅与分辨率须为字符串', 422)
            options = {'duration': int(duration), 'aspect': options.get('aspect', '').strip(), 'resolution': options.get('resolution', '').strip()}
            if options['aspect'] not in ('', '16:9', '9:16', '1:1', '4:3', '3:4', '21:9'):
                raise _error('ARGS', '所选画幅无效', 422)
        cap = self._capability(kind, options.get('resolution', ''))
        requirements = self._requirements(cap, options, shot['shot_id'])
        content = document['content']
        characters = [f"{x['name']}：{x.get('appearance', '')}" for x in content['characters'] if x['character_id'] in shot['character_ids']]
        scene = next((x for x in content['scenes'] if x['scene_id'] == shot['scene_id']), {})
        prompt = '\n'.join(str(x) for x in (content.get('style'), '；'.join(characters), scene.get('description'), scene.get('lighting'), shot['visual_prompt'], shot['video_prompt'], shot.get('continuity')) if x).strip()
        if not prompt:
            requirements.append({'code': 'VIDEO_PROMPT_REQUIRED', 'message': '请先填写镜头画面和动作提示词', 'shot_id': shot['shot_id']})
        gid, stamp = 'sg_' + uuid.uuid4().hex[:20], self._now()
        session = self.ss._row(sid)
        out_dir = str(session['output_dir'] or '')
        if not out_dir:
            raise _error('ARGS', '请先选择会话输出目录', 422)
        extension = '.png' if kind == 'image' else '.mp4'
        request = {'prompt': prompt, 'out': str(Path(out_dir) / ('story-' + gid + extension)),
            'client_request_id': 'story-' + ('image-' if kind == 'image' else 'video-') + uuid.uuid4().hex,
            'provider_signature': cap.get('provider_signature', '')}
        if kind == 'image':
            request['size'] = options['size']
        else:
            request.update(kind=kind, **options)
        reference_assets = []
        if kind == 'i2v':
            asset = self._reference(sid, references[0], document['story_id'], shot['shot_id'])
            request['image'] = asset['path']
            reference_assets = [{key: asset[key] for key in
                ('asset_id', 'asset_role', 'source_generation_id', 'fingerprint', 'width', 'height')}]
        record = {'schema_version': 1, 'generation_id': gid, 'session_id': sid, 'story_id': document['story_id'],
            'story_revision': base, 'shot_id': shot['shot_id'], 'shot_digest': _shot_digest(content, shot),
            'shot_anchor_digest': _shot_anchor_digest(content, shot),
            'stage': 'keyframe' if kind == 'image' else 'video', 'kind': kind,
            'artifact_role': 'keyframe' if kind == 'image' else 'shot_video',
            'prompt': prompt, 'reference_assets': reference_assets, 'options': options,
            'capability': {key: cap[key] for key in ('ready', 'protocol', 'sizes', 'idempotent_submission') if key in cap},
            'provider': str(cap.get('provider') or ''), 'model': str(cap.get('model') or ''),
            'provider_signature': str(cap.get('provider_signature') or ''), 'capability_identity': self._identity(cap),
            'estimate': dict(_ESTIMATE), 'fee_confirmation': {'required': True, 'message': _FEE_NOTE, 'enforcement': 'provider_limit_unavailable'},
            'fee_confirmed': False, 'max_cost': None, 'currency': '', 'requirements': requirements,
            'status': 'draft', 'request_state': 'not_submitted', 'job_id': '', 'outputs': [], 'error': '',
            'client_request_id': request['client_request_id'], 'request': request, 'output_dir': out_dir,
            'confirmation_id': '', 'created_at': stamp, 'updated_at': stamp}
        record['draft_digest'] = _digest({key: record[key] for key in ('session_id', 'story_id', 'story_revision', 'shot_id', 'shot_digest', 'shot_anchor_digest', 'kind', 'prompt', 'options', 'reference_assets', 'provider_signature', 'capability_identity', 'request')})
        with self.ss._lock, self.db.transaction():
            self._story_target(sid, base, shot['shot_id'])
            replay = self.db.query_one('SELECT prepare_digest,record_json FROM agent_story_generations WHERE session_id=? AND prepare_request_id=?', (sid, request_id))
            if replay:
                if replay['prepare_digest'] != body_digest:
                    raise _error('IDEMPOTENCY', '同一准备请求编号提交了不同参数')
                record = json.loads(replay['record_json'])
            else:
                self.db.execute('INSERT INTO agent_story_generations(generation_id,session_id,prepare_request_id,prepare_digest,status,record_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                    (gid, sid, request_id, body_digest, 'draft', _json(record), stamp, stamp))
                self.ss.append_event(sid, run_id, 'story_generation_prepared', {'generation_id': gid, 'story_revision': base, 'shot_id': shot['shot_id']})
        return {'ready': not requirements, 'requirements': requirements, 'generation_draft': self.public(record)}

    def prepare_confirmation(self, sid, args, run_id=''):
        request_id = _request_id(args.get('client_request_id'))
        if args.get('cost_confirmed') is not True:
            raise _error('COST_CONFIRMATION', '请先核对服务商实际费用并勾选费用确认', 422)
        max_cost = args.get('max_cost')
        currency = args.get('currency') or ''
        if (max_cost is not None and (type(max_cost) not in (int, float) or not math.isfinite(max_cost) or max_cost <= 0)) or not isinstance(currency, str) or len(currency) > 8:
            raise _error('ARGS', '金额须为正有限数值或空值，币种须为短字符串', 422)
        record = self.get(sid, args.get('generation_id'))
        self._validate_references(record)
        cap = self._capability(record['kind'], record['options'].get('resolution', ''))
        with self.ss._lock, self.db.transaction():
            record = self.get(sid, record['generation_id'])
            if record['status'] != 'draft':
                raise _error('SUBMISSION_UNKNOWN' if record['status'] in ('unknown', 'submitting') else 'STALE', '该生成记录已提交，请查询原记录')
            if record['draft_digest'] != args.get('draft_digest') or self._identity(cap) != record['capability_identity']:
                raise _error('STALE', '生成参数或模型签名已变化，请重新准备并核对费用')
            self._frozen_target(record)
            if record['requirements'] or self._requirements(cap, record['options'], record['shot_id']):
                raise _error('CAPABILITY', '请先补齐生成准备缺项')
            if record.get('confirmation_id'):
                old = self.ss._confirmation_row(sid, record['confirmation_id'])
                from .agent_session_service import _is_expired
                if old['state'] == 'pending' and not _is_expired(old['expires_at']):
                    return {'requires_confirmation': True, 'confirmation': self.confirmation_public(old)}
            payload = {key: record[key] for key in ('generation_id', 'draft_digest', 'story_id', 'story_revision', 'shot_id', 'provider', 'model', 'provider_signature', 'options', 'estimate', 'stage', 'kind', 'reference_assets')}
            payload['artifact_role'] = record.get('artifact_role', 'shot_video')
            payload.update(max_cost=max_cost, currency=currency, fee_confirmed=False, cost_confirmed=True,
                client_request_id=request_id, message=_FEE_NOTE, enforcement='provider_limit_unavailable')
            confirmation = self.ss._create_confirmation(sid, run_id, ACTION, payload)
            record['confirmation_id'] = confirmation['confirmation_id']
            record['confirmation_request_id'] = request_id
            record['max_cost'], record['currency'] = max_cost, currency
            self._write(record)
            return {'requires_confirmation': True, 'confirmation': self.confirmation_public(confirmation)}

    @staticmethod
    def confirmation_public(row):
        row = dict(row)
        args = row.get('args') or {}
        if isinstance(args, str):
            args = json.loads(args)
        return {**{key: row.get(key) for key in ('confirmation_id', 'action', 'digest', 'state', 'created_at', 'expires_at')},
            'args': args, 'payload': args, 'type': 'image_generation' if args.get('kind') == 'image' else 'video_generation'}

    def confirmation_capability(self, sid, row):
        args = json.loads(row['args']) if isinstance(row.get('args'), str) else row['args']
        record = self.get(sid, args.get('generation_id'))
        cap = self._capability(record['kind'], record['options'].get('resolution', ''))
        cap['_story_reference_checks'] = self._validate_references(record)
        return cap

    def claim(self, sid, row, args, cap):
        record = self.get(sid, args.get('generation_id'))
        if record['status'] != 'draft' or record['confirmation_id'] != row['confirmation_id'] \
                or record['draft_digest'] != args.get('draft_digest'):
            raise _error('STALE', '故事生成确认的参数或模型已变化，请重新准备')
        try:
            self._frozen_target(record, allow_adoptions=True)
            self._claim_reference_checks(record, (cap or {}).get('_story_reference_checks', []))
        except Exception as exc:
            from .agent_session_service import SessionError
            if not isinstance(exc, SessionError):
                raise
            record.update(status='error', request_state='not_submitted', fee_confirmed=False, error=exc.message)
            self._write(record)
            return {'kind': 'fail', 'code': exc.code, 'message': exc.message, 'new_state': 'stale'}
        if not cap or self._identity(cap) != record['capability_identity']:
            record.update(status='error', request_state='not_submitted', fee_confirmed=False, error='模型签名已变化，请重新准备生成')
            self._write(record)
            return {'kind': 'fail', 'code': 'E_STORY_GENERATION_STALE',
                    'message': '视频服务商或模型签名已变化，请重新准备并核对费用', 'new_state': 'stale'}
        if self._requirements(cap, record['options'], record['shot_id']):
            record.update(status='error', request_state='not_submitted', fee_confirmed=False, error='当前视频模型能力已变化，请重新准备生成')
            self._write(record)
            return {'kind': 'fail', 'code': 'E_STORY_GENERATION_STALE',
                    'message': '当前视频模型能力已变化，请重新准备生成', 'new_state': 'stale'}
        pending = self.db.query_one("SELECT generation_id FROM agent_story_generations WHERE session_id=? AND generation_id<>? AND status IN ('submitting','unknown') LIMIT 1", (sid, record['generation_id']))
        if pending:
            raise _error('SUBMISSION_UNKNOWN', '当前会话还有待恢复的生成提交，请先查询原记录')
        stamp = self._now()
        record.update(status='submitting', request_state='unknown', fee_confirmed=True)
        self._write(record)
        changed = self.db.execute("UPDATE agent_session_confirmations SET state='submitting',decided_at=?,updated_at=?,client_request_id=?,request_body=?,request_digest=?,snapshot=? WHERE session_id=? AND confirmation_id=? AND state='pending'",
            (stamp, stamp, record['client_request_id'], _json(record['request']), _digest(record['request']), _json({'generation_id': record['generation_id'], 'story_revision': record['story_revision'], 'shot_digest': record['shot_digest'], 'provider_signature': record['provider_signature'], 'fee_confirmed': True}), sid, row['confirmation_id']))
        if changed.rowcount != 1:
            raise _error('STALE', '这条确认已由其他请求处理')
        return {'kind': 'claimed', 'action': ACTION, 'generation_id': record['generation_id'], 'request': record['request']}

    def reject(self, sid, args):
        record = self.get(sid, args.get('generation_id'))
        record.update(status='rejected', fee_confirmed=False)
        self._write(record)

    def submit(self, sid, gid):
        record = self.get(sid, gid)
        try:
            self._validate_references(record)
            route = '/api/image/jobs' if record['kind'] == 'image' else '/api/video/gen'
            response = self.gateway.request(route, 'POST', record['request'], timeout=600)
            job_id = (response.get('job_id') or response.get('id')) if isinstance(response, dict) else None
            if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
                raise _error('SUBMISSION_UNKNOWN', '生成提交响应缺少有效作业编号，请恢复原提交')
        except Exception as exc:
            with self.ss._lock, self.db.transaction():
                record = self.get(sid, gid)
                record.update(status='unknown', request_state='unknown', error=self.ss._redact_text(str(exc))[:500])
                self._write(record)
                self.ss.append_event(sid, '', 'story_generation_submission_unknown', {'generation_id': gid, 'client_request_id': record['client_request_id']})
            return {'generation': self.public(record), 'code': 'E_STORY_GENERATION_SUBMISSION_UNKNOWN', 'message': '生成提交结果未知，请恢复原提交'}
        with self.ss._lock, self.db.transaction():
            record = self.get(sid, gid)
            record.update(status='queued', request_state='submitted', job_id=job_id, error='')
            self._write(record)
            self.ss.append_event(sid, '', 'story_generation_submitted', {'generation_id': gid, 'job_id': job_id, 'story_revision': record['story_revision']})
        return {'generation': self.public(record)}

    def resume(self, sid, args):
        record = self.get(sid, args.get('generation_id'))
        if args.get('client_request_id') != record['client_request_id']:
            raise _error('ARGS', '恢复必须使用原生成请求编号', 422)
        if record['job_id']:
            return self.observe(sid, {'generation_id': record['generation_id']})
        if record['status'] not in ('unknown', 'submitting') or not record['fee_confirmed']:
            raise _error('STALE', '该生成记录无需恢复提交')
        self._validate_references(record)
        cap = self._capability(record['kind'], record['options'].get('resolution', ''))
        if cap.get('idempotent_submission') is not True:
            raise _error('RESUME_UNSUPPORTED', '当前服务未声明提交幂等，请到服务商核对原请求')
        if self._identity(cap) != record['capability_identity']:
            raise _error('STALE', '服务商或模型签名已变化，请恢复原配置后查询原请求')
        with self.ss._lock, self.db.transaction():
            current = self.get(sid, record['generation_id'])
            if current['status'] == 'submitting':
                raise _error('SUBMISSION_UNKNOWN', '原请求仍在提交，请稍后查询')
            if current['status'] != 'unknown':
                raise _error('STALE', '生成记录状态已变化，请查询原记录')
            current['status'] = 'submitting'
            self._write(current)
        result = self.submit(sid, record['generation_id'])
        current = self.get(sid, record['generation_id'])
        if current.get('confirmation_id'):
            state = 'approved' if current.get('job_id') else 'unknown'
            self.db.execute("UPDATE agent_session_confirmations SET state=?,result=?,updated_at=? WHERE session_id=? AND confirmation_id=? AND state IN ('submitting','unknown')",
                (state, _json(result), self._now(), sid, current['confirmation_id']))
        return result

    def _job(self, record):
        if not record['job_id']:
            raise _error('OUTPUT_NOT_READY', '生成记录还没有已登记作业')
        try:
            raw = self.gateway.request('/api/jobs/' + urllib.parse.quote(record['job_id'], safe=''), timeout=30)
        except LegacyAPIError as exc:
            if exc.status == 404:
                raise _error('JOB_EXPIRED', '原引擎已清理该生成作业记录', 410) from exc
            raise _error('JOB_UNAVAILABLE', '原引擎生成作业暂时不可查询', 503) from exc
        if not isinstance(raw, dict) or (raw.get('id') or raw.get('job_id')) != record['job_id']:
            raise _error('OUTPUT_SCOPE', '作业返回的编号与本会话登记不符')
        if record['kind'] == 'image' and str(raw.get('module') or raw.get('kind') or '') not in ('image_gen', ''):
            raise _error('OUTPUT_SCOPE', '图像作业种类与冻结生成记录不符')
        for key, expected in (('client_request_id', record['client_request_id']), ('provider_signature', record['provider_signature'])):
            actual = raw.get(key)
            if actual is not None and actual != expected:
                raise _error('OUTPUT_SCOPE', '作业请求或模型签名与本会话登记不符')
        return raw

    @staticmethod
    def _outputs(raw):
        return raw.get('outputs') if isinstance(raw.get('outputs'), list) else []

    def _output_path(self, record, raw, index):
        if type(index) is not int or index < 0 or index >= len(self._outputs(raw)):
            raise _error('OUTPUT_SCOPE', '生成产物索引不存在', 404)
        output = self._outputs(raw)[index]
        value = output if isinstance(output, str) else output.get('path') if isinstance(output, dict) else None
        if not isinstance(value, str) or not value or len(value) > 4096:
            raise _error('OUTPUT_SCOPE', '生成作业产物未提供本地视频路径')
        path = Path(value)
        if path.is_symlink():
            raise _error('OUTPUT_SCOPE', '生成产物位置发生变化，请核对服务端登记输出')
        try:
            path = path.resolve(strict=True)
        except (OSError, ValueError):
            raise _error('OUTPUT_NOT_READY', '生成产物文件尚不可用', 404)
        expected = Path(record['request']['out']).resolve(strict=False)
        extensions = IMAGE_EXTS if record['kind'] == 'image' else VIDEO_EXTS
        exact_match = path == expected
        image_variant = (
            record['kind'] == 'image'
            and os.path.normcase(str(path.parent)) == os.path.normcase(str(expected.parent))
            and os.path.normcase(path.stem) == os.path.normcase(expected.stem)
            and path.suffix.lower() in IMAGE_EXTS
        )
        if (not (exact_match or image_variant)
                or not path.is_file() or path.suffix.lower() not in extensions):
            raise _error('OUTPUT_SCOPE', '生成产物与冻结输出位置不符')
        return path

    def observe(self, sid, args):
        record = self.get(sid, args.get('generation_id'))
        if record.get('copy_origin'):
            return {'generation': self.public(record)}
        if not record['job_id']:
            return {'generation': self.public(record)}
        raw = self._job(record)
        state = str(raw.get('status') or raw.get('state') or 'unknown').lower()
        outputs = []
        media_kind = 'image' if record['kind'] == 'image' else 'video'
        for index, value in enumerate(self._outputs(raw)[:16]):
            media_url = f'/api/v1/agent/sessions/{sid}/story-generations/{record["generation_id"]}/outputs/{index}/media'
            item = {'index': index, 'name': '', 'media_kind': media_kind, 'available': False,
                'duration': None, 'media_url': media_url, 'imported': record['status'] == 'adopted',
                'asset_id': record.get('output_asset_id', '') if record['status'] == 'adopted' else ''}
            try:
                path = self._output_path(record, raw, index)
                item.update(name=path.name, available=True)
                if state in ('done', 'succeeded'):
                    if media_kind == 'image':
                        item.update(self._image_output(record, path))
                    else:
                        info = FFmpegRunner().probe(path)
                        item['duration'] = info.duration if info.is_video else None
                        item['available'] = info.is_video
            except Exception:
                item.update(name=('生成图片 ' if media_kind == 'image' else '生成视频 ') + str(index + 1), available=False)
            outputs.append(item)
        if not outputs and state in ('queued', 'running', 'submitting'):
            outputs.append({'index': 0, 'name': Path(record['request']['out']).name,
                'media_kind': media_kind, 'available': False, 'duration': None,
                'media_url': f'/api/v1/agent/sessions/{sid}/story-generations/{record["generation_id"]}/outputs/0/media'})
        with self.ss._lock, self.db.transaction():
            record = self.get(sid, record['generation_id'])
            record.update(status=record['status'] if record['status'] == 'adopted' else state,
                request_state='resolved' if state in ('done', 'error', 'failed', 'cancelled', 'interrupted', 'succeeded') else record['request_state'],
                outputs=outputs, error=self.ss._redact_text(str(raw.get('error') or ''))[:500])
            self._write(record)
        return {'generation': self.public(record)}

    def media(self, sid, gid, index):
        record = self.get(sid, gid)
        if record.get('copy_origin'):
            if type(index) is not int:
                raise _error('OUTPUT_SCOPE', '生成产物索引无效', 404)
            asset = self.db.query_one('SELECT record_json FROM agent_story_media_assets WHERE session_id=? AND generation_id=? AND output_index=?',
                                      (sid, gid, index))
            if asset:
                copied = json.loads(asset['record_json'])
                path = Path(copied['path'])
                if path.is_symlink() or not path.is_file():
                    raise _error('OUTPUT_NOT_READY', '本地采纳媒体不可用', 404)
                return path
            proof = (record.get('copied_local_outputs') or {}).get(str(index))
            if not isinstance(proof, dict) or not proof.get('path'):
                raise _error('OUTPUT_SCOPE', '副本未采纳此镜头产物', 404)
            path = Path(proof['path'])
            if path.is_symlink() or not path.is_file():
                raise _error('OUTPUT_NOT_READY', '本地采纳媒体不可用', 404)
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns) != (proof.get('size'), proof.get('mtime_ns')):
                raise _error('OUTPUT_SCOPE', '本地采纳媒体已变化，请核对原产物')
            return path
        raw = self._job(record)
        path = self._output_path(record, raw, index)
        if record['kind'] == 'image':
            self._image_output(record, path)
        return path

    def _image_output(self, record, path):
        info = _image_info(path)
        try:
            width, height = (int(part) for part in record['options']['size'].split('x', 1))
        except (KeyError, TypeError, ValueError):
            raise _error('IMAGE_INVALID', '冻结的关键帧尺寸无效', 422)
        if (info['width'], info['height']) != (width, height):
            raise _error('IMAGE_INVALID', '图像产物尺寸与冻结请求不符', 422)
        return info

    def _adopt_image(self, sid, args, record, path, base, digest, request_id, replay, run_id):
        info = self._image_output(record, path)
        checked_stat = path.stat()
        with self.ss._lock, self.db.transaction():
            result = replay()
            if result:
                return result
            record = self.get(sid, record['generation_id'])
            existing = self._existing_adoption(sid, record['generation_id'], args['output_index'], base)
            if existing:
                replay_result = {**existing, 'story_media_assets': self.media_assets(sid, limit=10_000)}
                self.db.execute('INSERT INTO agent_story_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,base_revision,adopted_revision) VALUES(?,?,?,?,?,?,?,?)',
                    (sid, request_id, record['generation_id'], args['output_index'], digest, _json(replay_result), base, replay_result['story_draft']['revision']))
                self.ss.append_event(sid, run_id, 'story_generation_adopted', {'generation_id': record['generation_id'],
                    'kind': 'image', 'shot_id': record['shot_id'], 'asset_id': replay_result['binding']['asset_id'],
                    'story_revision': replay_result['story_draft']['revision'], 'source_story_revision': record['story_revision']})
                return replay_result
            document, _shot = self._frozen_target(record, base, allow_adoptions=True)
            stat = path.stat()
            if path.is_symlink() or (stat.st_size, stat.st_mtime_ns) != (checked_stat.st_size, checked_stat.st_mtime_ns):
                raise _error('REFERENCE_CHANGED', '关键帧在采纳时发生变化，请重新核对')
            stamp = self._now()
            asset_id = 'story_image_' + uuid.uuid4().hex[:20]
            asset = {'asset_id': asset_id, 'session_id': sid, 'story_id': record['story_id'],
                'shot_id': record['shot_id'], 'source_generation_id': record['generation_id'],
                'shot_anchor_digest': record['shot_anchor_digest'],
                'output_index': args['output_index'], 'media_kind': 'image', 'asset_role': 'keyframe',
                'path': str(path), **info, 'created_at': stamp, 'story_revision': record['story_revision'],
                'adopted_story_revision': base,
                'media_url': f'/api/v1/agent/sessions/{sid}/story-generations/{record["generation_id"]}/outputs/{args["output_index"]}/media'}
            self.db.execute('INSERT INTO agent_story_media_assets(asset_id,session_id,story_id,shot_id,generation_id,output_index,record_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (asset_id, sid, record['story_id'], record['shot_id'], record['generation_id'], args['output_index'], _json(asset), stamp))
            binding = {key: asset[key] for key in ('shot_id', 'asset_id', 'asset_role', 'source_generation_id',
                'story_revision', 'adopted_story_revision')}
            output = {'index': args['output_index'], 'name': path.name, 'media_kind': 'image', 'available': True,
                'duration': None, **info, 'asset_id': asset_id, 'imported': True, 'media_url': asset['media_url']}
            record.update(status='adopted', request_state='resolved', output_asset_id=asset_id,
                adopted_revision=base, binding=binding, outputs=[output])
            self._write(record)
            result = {'session_id': sid, 'story_draft': document, 'manifest': self.ss.manifest(sid),
                'story_media_assets': self.media_assets(sid), 'generation': self.public(record),
                'asset': self._public_asset(asset), 'binding': binding}
            self.db.execute('INSERT INTO agent_story_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,base_revision,adopted_revision) VALUES(?,?,?,?,?,?,?,?)',
                (sid, request_id, record['generation_id'], args['output_index'], digest, _json(result), base, base))
            self.ss.append_event(sid, run_id, 'story_generation_adopted', {'generation_id': record['generation_id'],
                'kind': 'image', 'shot_id': record['shot_id'], 'asset_id': asset_id,
                'story_revision': base, 'source_story_revision': record['story_revision']})
            return result

    def adopt(self, sid, args, run_id=''):
        request_id = _request_id(args.get('client_request_id'))
        base = _revision(args.get('base_story_revision'))
        digest = _digest(args)

        def replay():
            row = self.db.query_one('SELECT body_digest,result_json FROM agent_story_generation_adoptions WHERE session_id=? AND client_request_id=?', (sid, request_id))
            if row:
                if row['body_digest'] != digest:
                    raise _error('ADOPT_IDEMPOTENCY', '同一采纳请求编号提交了不同参数')
                return json.loads(row['result_json'])
            return None

        with self.ss._lock:
            result = replay()
            if result:
                return result
            record = self.get(sid, args.get('generation_id'))
            if args.get('shot_id') != record['shot_id']:
                raise _error('SHOT_CONFLICT', '采纳目标与冻结镜头不符')
            self._frozen_target(record, base, allow_adoptions=True)
        raw = self._job(record)
        if str(raw.get('status') or raw.get('state')).lower() not in ('done', 'succeeded'):
            raise _error('OUTPUT_NOT_READY', '生成作业尚未成功完成')
        index = args.get('output_index')
        path = self._output_path(record, raw, index)
        if record['kind'] == 'image':
            return self._adopt_image(sid, args, record, path, base, digest, request_id, replay, run_id)
        imported = self.ss.ctx.assets.import_paths([str(path)])
        assets = imported.get('assets', [])
        if len(assets) != 1:
            raise _error('IMPORT', '生成视频导入失败，请核对原产物后重新采纳')
        asset = assets[0]
        with self.ss._lock, self.db.transaction():
            result = replay()
            if result:
                return result
            record = self.get(sid, record['generation_id'])
            existing = self._existing_adoption(sid, record['generation_id'], index, base)
            if existing:
                replay_result = {**existing, 'story_media_assets': self.media_assets(sid, limit=10_000)}
                self.db.execute('INSERT INTO agent_story_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,base_revision,adopted_revision) VALUES(?,?,?,?,?,?,?,?)',
                    (sid, request_id, record['generation_id'], index, digest, _json(replay_result), base, replay_result['story_draft']['revision']))
                self.ss.append_event(sid, run_id, 'story_generation_adopted', {'generation_id': record['generation_id'],
                    'shot_id': record['shot_id'], 'asset_id': replay_result['binding']['asset_id'],
                    'story_revision': replay_result['story_draft']['revision'], 'source_story_revision': record['story_revision']})
                return replay_result
            document, shot = self._frozen_target(record, base, allow_adoptions=True)
            if not asset.get('video_codec') or not math.isfinite(asset.get('duration', 0)) or asset['duration'] < shot['duration_seconds'] - .05:
                raise _error('DURATION', '生成视频时长不足以覆盖故事镜头')
            current = self.ss._row(sid)
            manifest = deepcopy(current['asset_manifest'] or {'revision': 0, 'root': current['material_root'], 'assets': [], 'errors': []})
            existing_ids = {a['asset_id'] for a in manifest.get('assets', [])}
            if asset['asset_id'] not in existing_ids:
                manifest.setdefault('assets', []).append(asset)
                manifest['revision'] = int(current['asset_manifest_revision'] or 0) + 1
                changed = self.db.execute('UPDATE agent_sessions SET asset_manifest=?,asset_manifest_revision=?,updated_at=? WHERE session_id=? AND asset_manifest_revision=?',
                    (_json(manifest), manifest['revision'], self._now(), sid, current['asset_manifest_revision']))
                if changed.rowcount != 1:
                    raise _error('REVISION_CONFLICT', '素材清单已变化，请重新读取当前会话')
            content = deepcopy(document['content'])
            target = next(x for x in content['shots'] if x['shot_id'] == record['shot_id'])
            target['source_asset_ids'] = list(dict.fromkeys([*target['source_asset_ids'], asset['asset_id']]))
            source = self.db.query_one('SELECT source_text FROM agent_session_story_revisions WHERE session_id=? AND revision=?', (sid, base))
            saved = self.ss._story_drafts().save(sid, content, base, 'story-adopt:' + uuid.uuid4().hex,
                source_text=source['source_text'] if source else '', run_id=run_id)
            binding = {'shot_id': record['shot_id'], 'asset_id': asset['asset_id'], 'source_start_seconds': 0,
                'source_end_seconds': min(shot['duration_seconds'], asset['duration']),
                'story_revision': record['story_revision'], 'adopted_story_revision': saved['revision']}
            record.update(status='adopted', request_state='resolved', output_asset_id=asset['asset_id'],
                adopted_revision=saved['revision'], binding=binding, source_asset_id=asset['asset_id'])
            self._write(record)
            result = {'session_id': sid, 'story_draft': saved, 'manifest': manifest,
                'generation': self.public(record), 'asset': asset, 'binding': binding}
            self.db.execute('INSERT INTO agent_story_generation_adoptions(session_id,client_request_id,generation_id,output_index,body_digest,result_json,base_revision,adopted_revision) VALUES(?,?,?,?,?,?,?,?)',
                (sid, request_id, record['generation_id'], index, digest, _json(result), base, saved['revision']))
            self.ss.append_event(sid, run_id, 'story_generation_adopted', {'generation_id': record['generation_id'], 'shot_id': record['shot_id'],
                'asset_id': asset['asset_id'], 'story_revision': saved['revision'], 'source_story_revision': record['story_revision']})
            return result

    def run_tool(self, sid, name, args, run_id=''):
        return {'prepare_story_shot_generation': self.prepare, 'confirm_story_shot_generation': self.prepare_confirmation,
            'adopt_story_generation': self.adopt}[name](sid, args, run_id) if name in (
                'prepare_story_shot_generation', 'confirm_story_shot_generation', 'adopt_story_generation') else (
                    self.observe(sid, args) if name == 'observe_story_generation' else self.resume(sid, args))
