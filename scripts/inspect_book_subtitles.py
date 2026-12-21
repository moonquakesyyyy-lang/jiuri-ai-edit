"""Read burned-in subtitle bands with the bundled offline OCR runtime."""
import json
from pathlib import Path
import socket

import cv2
from rapidocr_onnxruntime import RapidOCR


def main():
    def blocked(*args, **kwargs):
        raise RuntimeError('OCR inspection is offline')
    socket.socket.connect = blocked
    root = Path(__file__).resolve().parents[1]
    lab = root / 'artifacts/real-books-optimization-20261116'
    records = json.loads((root / 'artifacts/real-books-20261116/inputs.json').read_text(encoding='utf-8-sig'))
    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=2)
    samples = {1: [1, 3, 5, 7.5, 9.4, 47.5, 49.3, 50.5, 51.8],
               2: [20.6, 22.8, 24.8, 25.8], 3: [42.1, 43.1, 44.7]}
    results = []
    for record in records:
        capture = cv2.VideoCapture(record['path'])
        for second in samples[record['index']]:
            capture.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
            success, frame = capture.read()
            if not success:
                raise RuntimeError('Missing sample frame')
            height, width = frame.shape[:2]
            band = frame[int(height * .70):int(height * .88), :]
            text, _ = engine(band)
            results.append({'input': record['index'], 'time': second,
                            'text': [{'text': item[1], 'confidence': float(item[2])} for item in text or []]})
            cv2.imencode('.jpg', band)[1].tofile(str(lab / f"band-{record['index']}-{second}.jpg"))
        capture.release()
    (lab / 'ocr-check.json').write_text(json.dumps(results, ensure_ascii=False, indent=2),encoding='utf-8')
    print(json.dumps({'samples':len(results),'network_calls':0}))


if __name__ == '__main__':
    main()
