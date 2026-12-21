from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]


def execute(ffmpeg, arguments):
    started = time.perf_counter()
    result = subprocess.run([str(ffmpeg), '-hide_banner', '-nostdin', *arguments],
        capture_output=True, timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace')[-1500:])
    return result.stderr.decode('utf-8', 'replace'), round((time.perf_counter() - started) * 1000, 2)


def inspect(ffmpeg, source):
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    log, elapsed = execute(ffmpeg, ['-v', 'info', '-xerror', '-protocol_whitelist', 'file,pipe',
        '-i', str(source), '-map', '0:v:0', '-map', '0:a:0',
        '-vf', 'blackdetect=d=0.3:pic_th=0.98:pix_th=0.10',
        '-af', 'silencedetect=n=-50dB:d=0.4', '-f', 'null', '-'])
    black = [{'start': float(start), 'end': float(end), 'duration': float(duration)}
        for start, end, duration in re.findall(r'black_start:([\d.]+) black_end:([\d.]+) black_duration:([\d.]+)', log)]
    silence = []
    pending = None
    for match in re.finditer(r'silence_start:\s*([\d.]+)|silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)', log):
        start, end, duration = match.groups()
        if start is not None:
            pending = float(start)
        else:
            if pending is None:
                raise AssertionError('Silence end has no matching start')
            silence.append({'start': pending, 'end': float(end), 'duration': float(duration)})
            pending = None
    assert pending is None, 'Unclosed silence interval needs explicit EOF handling'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    return {'sha256': before, 'black': black, 'silence': silence, 'elapsed_ms': elapsed}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--lab', type=Path, required=True)
    args = parser.parse_args()
    lab = args.lab.resolve()
    if not lab.is_relative_to(ROOT / 'artifacts'):
        raise SystemExit('Use an artifacts lab')
    lab.mkdir(parents=True, exist_ok=False)
    ffmpeg = ROOT / 'tools/ffmpeg/ffmpeg.exe'
    report = {'ok': False, 'supplier_calls': 0, 'scope': 'local filter feasibility, no product integration',
              'thresholds': {'black_min_seconds': .3, 'picture_black_ratio': .98,
                             'pixel_black_threshold': .1, 'silence_db': -50, 'silence_min_seconds': .4}}
    try:
        clips = {}
        for name, video, audio in [
            ('black-silent', 'color=c=black:s=160x90:r=20', 'anullsrc=r=48000:cl=mono'),
            ('picture-tone', 'testsrc2=size=160x90:rate=20', 'sine=frequency=440:sample_rate=48000')]:
            output = lab / (name + '.mp4')
            execute(ffmpeg, ['-v', 'error', '-f', 'lavfi', '-i', video, '-f', 'lavfi', '-i', audio,
                '-t', '2', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(output)])
            clips[name] = inspect(ffmpeg, output)
        assert len(clips['black-silent']['black']) == 1 and len(clips['black-silent']['silence']) == 1
        assert abs(clips['black-silent']['black'][0]['start']) < .1
        assert abs(clips['black-silent']['black'][0]['end'] - 2) <= .1
        assert abs(clips['black-silent']['silence'][0]['end'] - 2) <= .1
        assert not clips['picture-tone']['black'] and not clips['picture-tone']['silence']
        middle = lab / 'middle-interval.mp4'
        execute(ffmpeg, ['-v', 'error', '-i', str(lab / 'picture-tone.mp4'),
            '-i', str(lab / 'black-silent.mp4'), '-filter_complex',
            '[0:v]split=2[head][tail];[0:a]asplit=2[ahead][atail];'
            '[head][ahead][1:v][1:a][tail][atail]concat=n=3:v=1:a=1[video][audio]',
            '-map', '[video]', '-map', '[audio]', '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(middle)])
        clips['middle-interval'] = inspect(ffmpeg, middle)
        for kind in ('black', 'silence'):
            intervals = clips['middle-interval'][kind]
            assert len(intervals) == 1, intervals
            assert abs(intervals[0]['start'] - 2) <= .1 and abs(intervals[0]['end'] - 4) <= .1, intervals
        inputs = json.loads((ROOT / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
        report['real_media'] = [{'index': item['index'], **inspect(ffmpeg, Path(item['path']))} for item in inputs]
        report.update(ok=True, fixtures=clips)
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        (lab / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report))


if __name__ == '__main__':
    main()
