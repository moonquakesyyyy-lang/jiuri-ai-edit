"""Isolated story-video verification with real legacy HTTP jobs and local media."""
from __future__ import annotations

import hashlib
import base64
import io
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
value = os.environ.get('JIURI_STORY_VIDEO_LAB', '').strip()
if not value:
    raise SystemExit('JIURI_STORY_VIDEO_LAB is required')
LAB = Path(value).resolve()
if not LAB.is_relative_to((ROOT / 'artifacts').resolve()) or LAB.exists():
    raise SystemExit('Use a new lab directory inside project artifacts')
LAB.mkdir(parents=True)
for directory in ('materials', 'outputs', 'data', 'provider-media'):
    (LAB / directory).mkdir()
os.environ.update(JIURI_DATA_DIR=str(LAB / 'data'), BCH_STORE_DIR=str(LAB / 'legacy-data'),
    JIURI_UPDATE_DISABLE='1', BCH_AUTO_BROWSER='0', JR_NO_BROWSER='1')
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'legacy/app/src'), str(ROOT)]


def write_json(filename, body):
    (LAB / filename).write_text(json.dumps(body, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


network_blocks = []


def loopback_only(event, args):
    host = None
    if event in ('socket.connect', 'socket.sendto'):
        address = args[1] if len(args) > 1 else None
        host = address[0] if isinstance(address, tuple) else address
    elif event in ('socket.getaddrinfo', 'socket.gethostbyname'):
        host = args[0] if args else None
    if host is not None and str(host) not in ('localhost', '127.0.0.1', '::1', '::ffff:127.0.0.1'):
        network_blocks.append({'event': event, 'host': str(host)})
        write_json('network-blocks.json', network_blocks)
        raise OSError('Story-video verification only permits loopback access')


sys.addaudithook(loopback_only)
from desktop.proxy_env import sanitize_no_proxy_env
sanitize_no_proxy_env(os.environ)
from tests.backend.conftest import make_clip
from jiuri.engine.ffmpeg import FFmpegRunner

runner = FFmpegRunner()
source = make_clip(LAB / 'materials/original-six-seconds.mp4', 6, '640x360', pattern='testsrc2')
generated = [
    make_clip(LAB / 'provider-media/generated-one.mp4', 2, '640x360', pattern='testsrc2'),
    make_clip(LAB / 'provider-media/generated-two.mp4', 2, '640x360', pattern='smptebars'),
]
image_mode = os.environ.get('JIURI_STORY_IMAGE_MODE') == '1'
image_requests = []
image_lost_response = None


def fixture_image(size):
    from PIL import Image
    width, height = map(int, size.split('x'))
    picture = Image.new('RGB', (width, height), (244, 232, 201))
    from PIL import ImageDraw
    drawing = ImageDraw.Draw(picture)
    drawing.rectangle((width // 8, height // 5, width * 7 // 8, height * 4 // 5), fill=(44, 92, 123))
    drawing.rectangle((width // 4, height // 3, width * 3 // 4, height * 2 // 3), fill=(242, 168, 62))
    drawing.line((0, 0, width - 1, height - 1), fill=(144, 39, 51), width=max(4, width // 50))
    buffer = io.BytesIO()
    picture.save(buffer, format='PNG')
    return buffer.getvalue()
provider_hits = []
provider_tasks = {}
video_requests = []
lost_response = None


class Provider(BaseHTTPRequestHandler):
    def reply(self, body):
        data = json.dumps(body).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        if image_mode and self.path == '/v1/images/generations':
            raw = fixture_image(body.get('size', '1024x1024'))
            provider_hits.append({'method': 'POST', 'path': self.path, 'model': body.get('model'),
                'size': body.get('size'), 'n': body.get('n'), 'sha256': hashlib.sha256(raw).hexdigest()})
            write_json('provider-hits.json', provider_hits)
            self.reply({'data': [{'b64_json': base64.b64encode(raw).decode('ascii')}]})
            return
        if self.path != '/video_generation':
            self.send_error(404)
            return
        identifier = 'story_fixture_' + str(len(provider_tasks) + 1)
        provider_tasks[identifier] = generated[(len(provider_tasks)) % len(generated)]
        provider_hits.append({'method': 'POST', 'path': self.path, 'task_id': identifier,
            'duration': body.get('duration'), 'model': body.get('model'), 'prompt': body.get('prompt'),
            'first_frame_present': bool(body.get('first_frame_image')),
            'first_frame_sha256': hashlib.sha256(str(body.get('first_frame_image') or '').encode()).hexdigest()
                if body.get('first_frame_image') else ''})
        write_json('provider-hits.json', provider_hits)
        self.reply({'task_id': identifier, 'base_resp': {'status_code': 0}})

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        provider_hits.append({'method': 'GET', 'path': parsed.path})
        write_json('provider-hits.json', provider_hits)
        if parsed.path == '/query/video_generation':
            identifier = query.get('task_id', [''])[0]
            self.reply({'status': 'Success', 'file_id': identifier, 'video_width': 640, 'video_height': 360})
        elif parsed.path == '/files/retrieve':
            identifier = query.get('file_id', [''])[0]
            self.reply({'file': {'download_url': f'http://127.0.0.1:{self.server.server_port}/media/{identifier}.mp4'}})
        elif parsed.path.startswith('/media/'):
            identifier = Path(parsed.path).stem
            media = provider_tasks.get(identifier)
            if media is None:
                self.send_error(404)
                return
            data = media.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def log_message(self, *_args):
        pass


provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
threading.Thread(target=provider.serve_forever, daemon=True).start()
import bch_portable
import bch_license
bch_portable.material_root = lambda: str(LAB / 'materials')
bch_portable.output_root = lambda: str(LAB / 'outputs')
bch_license.startup_renew = lambda: None
bch_license.block_new_tasks = lambda: (False, '')
import web_server as legacy
import bch_profiles
if image_mode:
    import bch_ai
    bch_ai.save_profiles({'story-image-fixture': {'provider': 'openai',
        'base_url': f'http://127.0.0.1:{provider.server_port}/v1', 'api_path': '/chat/completions',
        'model': '', 'image_model': 'story-local-image', 'key': 'local-image-fixture'}},
        roles={'image': 'story-image-fixture'})
original_profiles = bch_profiles.list_profiles


def video_profiles(domain):
    if domain == 'video':
        return ({'story-fixture': {'provider': 'minimax', 'base_url': f'http://127.0.0.1:{provider.server_port}',
            'key': '', 'model': 'story-local-video'}}, {kind: 'story-fixture' for kind in ('t2v', 'i2v', 'r2v')})
    return original_profiles(domain)


bch_profiles.list_profiles = video_profiles
import uvicorn
legacy_socket = socket.socket()
legacy_socket.bind(('127.0.0.1', 0))
legacy_socket.listen(128)
legacy_port = legacy_socket.getsockname()[1]
legacy_server = uvicorn.Server(uvicorn.Config(legacy.app, log_level='error', access_log=False))
threading.Thread(target=lambda: legacy_server.run(sockets=[legacy_socket]), daemon=True).start()
from jiuri.server import JiuriService
from jiuri.legacy_api import LegacyGateway

original_request = LegacyGateway.request


def gateway_with_response_loss(self, path, method='GET', body=None, **kwargs):
    global lost_response, image_lost_response
    result = original_request(self, path, method, body, **kwargs)
    if path == '/api/video/gen' and method == 'POST':
        video_requests.append({'client_request_id': body['client_request_id'], 'job_id': result.get('job_id'),
            'duplicate': result.get('duplicate', False), 'output': body['out']})
        write_json('video-requests.json', video_requests)
        identifiers = list(dict.fromkeys(item['client_request_id'] for item in video_requests))
        if len(identifiers) == 2 and lost_response is None:
            lost_response = {'client_request_id': body['client_request_id'], 'job_id': result.get('job_id'),
                'message': 'Local fixture lost the response after the real legacy job was created'}
            write_json('lost-response.json', lost_response)
            raise TimeoutError(lost_response['message'])
    if image_mode and path == '/api/image/jobs' and method == 'POST':
        image_requests.append({'client_request_id': body['client_request_id'], 'job_id': result.get('job_id'),
            'duplicate': result.get('duplicate', False), 'output': body['out']})
        write_json('image-requests.json', image_requests)
        if image_lost_response is None:
            image_lost_response = {'client_request_id': body['client_request_id'], 'job_id': result.get('job_id'),
                'message': 'Local fixture lost the image response after the real legacy job was created'}
            write_json('image-lost-response.json', image_lost_response)
            raise TimeoutError(image_lost_response['message'])
    return result


LegacyGateway.request = gateway_with_response_loss
service = JiuriService(data_dir=str(LAB / 'data'), token='story-video-local-only')
service.settings.update({'output_dir': str(LAB / 'outputs')})


class Attached:
    token = legacy._ACCESS_TOKEN.get()

    def info(self):
        return {'ready': True, 'baseUrl': f'http://127.0.0.1:{legacy_port}', 'sourceVersion': 'source-local'}


service.ctx.legacy = Attached()
try:
    sessions = service.ctx.agent_sessions
    session = sessions.create_session('agent', material_root=str(LAB / 'materials'), output_dir=str(LAB / 'outputs'))
    sid = session['session']['session_id']
    imported = service.ctx.assets.import_paths([str(source)])['assets'][0]
    sessions._store_manifest(sid, {'normalized_root': str(LAB / 'materials'), 'files': [imported], 'errors': []})
    content = {'schema_version': 1, 'title': '家庭阅读生成三镜', 'synopsis': '选书、共读和收书。',
        'style': '温暖的家庭阅读场景', 'episodes': [{'episode_id': 'episode-one', 'order': 0, 'title': '阅读时刻'}],
        'characters': [{'character_id': 'reader', 'name': '阅读者', 'appearance': '日常居家服'}],
        'scenes': [{'scene_id': 'reading-room', 'name': '阅读角', 'description': '书架与书桌', 'lighting': '暖灯'}],
        'shots': [{'shot_id': f'story-shot-{index + 1}', 'episode_id': 'episode-one', 'order': index,
            'character_ids': ['reader'], 'scene_id': 'reading-room', 'duration_seconds': 2,
            'visual_prompt': ['伸手从书架选书', '坐在台灯旁打开绘本', '合书收回书架'][index],
            'video_prompt': '稳定镜头缓慢推进，动作连续', 'source_asset_ids': [imported['asset_id']] if index == 2 else []}
            for index in range(3)]}
    document = sessions._story_drafts().save(sid, content, 0, 'story-video-seed', source_text='选书、共读和收书。')
    sessions.select_session('agent', sid, 0)
    service.start()
    state = {'base': service.base_url, 'token': service.token, 'sessionId': sid,
        'storyId': document['story_id'], 'storyRevision': document['revision'],
        'shotIds': [shot['shot_id'] for shot in document['content']['shots']], 'originalAssetId': imported['asset_id'],
        'materials': str(LAB / 'materials'), 'outputs': str(LAB / 'outputs'),
        'originalPath': str(source), 'originalSha256': hashlib.sha256(source.read_bytes()).hexdigest().upper(),
        'ffmpeg': runner.ffmpeg, 'ffprobe': runner.ffprobe, 'paidCalls': 0,
        'imageMode': image_mode,
        'providerBase': f'http://127.0.0.1:{provider.server_port}', 'legacyBase': f'http://127.0.0.1:{legacy_port}'}
    write_json('server.json', state)
    write_json('provider-hits.json', provider_hits)
    write_json('network-blocks.json', network_blocks)
    print(json.dumps(state, ensure_ascii=False), flush=True)
    while not (LAB / 'stop').exists():
        time.sleep(.25)
finally:
    service.stop()
    legacy_server.should_exit = True
    legacy.JM.pool.shutdown(wait=True)
    provider.shutdown()
    write_json('provider-hits.json', provider_hits)
    write_json('video-requests.json', video_requests)
    write_json('image-requests.json', image_requests)
    write_json('network-blocks.json', network_blocks)
