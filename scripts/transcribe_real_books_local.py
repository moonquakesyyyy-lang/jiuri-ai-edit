"""Transcribe supplied books videos with an existing local Whisper snapshot."""
import hashlib
import json
import os
from pathlib import Path
import socket
import time


def main():
    root = Path(__file__).resolve().parents[1]
    lab = root / 'artifacts/real-books-optimization-20261116'
    lab.mkdir(exist_ok=True)
    records = json.loads((root / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    snapshots = Path(os.environ['APPDATA']) / '批量剪辑助手/whisper/models--Systran--faster-whisper-base/snapshots'
    models = [path for path in snapshots.iterdir() if (path / 'model.bin').is_file()]
    if len(models) != 1:
        raise RuntimeError('Expected one complete existing model snapshot')
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')

    def blocked(*args, **kwargs):
        raise RuntimeError('Offline transcription prohibits network')

    socket.socket.connect = blocked
    socket.create_connection = blocked
    from faster_whisper import WhisperModel
    model = WhisperModel(str(models[0]), device='cpu', compute_type='int8', cpu_threads=4,
                         local_files_only=True)
    for record in records:
        output = lab / f"input-{record['index']}-transcription.json"
        if output.exists():
            continue
        started = time.monotonic()
        segments, info = model.transcribe(record['path'], language='zh', beam_size=5,
            word_timestamps=True, vad_filter=True, initial_prompt='简体中文。小学快乐读书吧1001问，安徒生童话，阅读。')
        result = []
        for segment in segments:
            item = {'start': segment.start, 'end': segment.end, 'text': segment.text,
                    'words': [{'start': word.start, 'end': word.end, 'text': word.word,
                               'probability': word.probability} for word in segment.words or []]}
            result.append(item)
            print(json.dumps({'input': record['index'], **{key: item[key] for key in ('start', 'end', 'text')}}, ensure_ascii=True), flush=True)
        output.write_text(json.dumps({'source': record, 'model_path': str(models[0]),
            'model': 'faster-whisper-base', 'elapsed_seconds': time.monotonic() - started,
            'language': info.language, 'segments': result, 'supplier_calls': 0,
            'human_verified': False}, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
