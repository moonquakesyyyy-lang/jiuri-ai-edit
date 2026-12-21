"""Exercise packaged legacy Whisper on a local copy using explicit runtime config."""
import json
import os
from pathlib import Path
import shutil
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'desktop'))
from legacy_supervisor import LegacySupervisor


def main():
    lab = ROOT / ('artifacts/real-books-optimization-20261116/installed-transcription-' + time.strftime('%H%M%S'))
    lab.mkdir(exist_ok=False)
    data = lab / 'data'
    data.mkdir()
    model = next((Path(os.environ['APPDATA']) / '批量剪辑助手/whisper/models--Systran--faster-whisper-base/snapshots').iterdir())
    config = {'python': sys.executable, 'model_dir': str(model)}
    (data / 'local-whisper.json').write_text(json.dumps(config), encoding='utf-8')
    source = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))[0]['path']
    copied = lab / 'source-copy.mp4'
    shutil.copy2(source, copied)
    supervisor = LegacySupervisor(data, root=Path.home() / 'J2/resources/backend/legacy')
    report = {'ok': False, 'supplier_calls': 0, 'input_is_copy': True}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        supervisor.start()

        def call(path, body=None):
            request = urllib.request.Request(supervisor.base_url + path,
                data=json.dumps(body).encode() if body is not None else None,
                headers={'X-BCH-Token': supervisor.token, 'Content-Type': 'application/json'})
            with opener.open(request, timeout=120) as response:
                return json.load(response)

        deadline = time.monotonic() + 120
        while True:
            try:
                created = call('/api/whisper/transcribe', {'file_path': str(copied), 'lang': 'zh', 'model_size': 'base'})
                break
            except urllib.error.HTTPError as error:
                if error.code != 503 or time.monotonic() >= deadline:
                    raise
                time.sleep(2)
        report['job_id'] = created['job_id']
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            job = call('/api/jobs/' + created['job_id'])
            if job['status'] in ('done', 'error', 'cancelled', 'interrupted'):
                break
            time.sleep(2)
        (lab / 'job.json').write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding='utf-8')
        assert job['status'] == 'done', job
        srt = copied.with_suffix('.srt')
        assert srt.is_file() and srt.stat().st_size > 0
        report.update(ok=True, srt=str(srt), segments=job.get('result'), runtime=config,
                      recognition='offline model; words split to cues; text needs review')
    except Exception as error:
        report['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        supervisor.stop()
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'ok':report['ok'],'error':report.get('error')}))


if __name__ == '__main__':
    main()
