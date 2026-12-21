#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_crun_tts.py —— Crun Qwen3-TTS 真调探针（发单一次，按字符计费，约 0.05 元）。

为什么需要它：桩测能证明「我们发了什么」，但证明不了「厂商收不收这个字段名、结果挂在
哪一格里」。这两件事只有真发一单才知道。所以这个脚本把 CreateTask 的请求体与 TaskInfo
的响应原样记下来，落成 docs/evidence/crun_tts_real_response.json。

用法：
    python scripts/probe_crun_tts.py <ak_ 开头的 Crun API Key>
    python scripts/probe_crun_tts.py <key> --voice Serena --text "另一句话"

安全：x-api-key / Authorization 在证据里一律打码，绝不写进文件；脚本也不回显密钥。
花费：成功一单约 0.05 元（14 个汉字）。失败（401/402/403）不扣费。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))

import bch_cloud as C  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence" / "crun_tts_real_response.json"
OUT = ROOT / "artifacts" / "crun-tts-probe" / "probe_out.mp3"
MASKED_HEADERS = ("x-api-key", "authorization")


def _mask(headers) -> dict:
    return {k: ("***" if k.lower() in MASKED_HEADERS else v) for k, v in (headers or {}).items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("key", help="Crun API Key（ak_ 开头）")
    ap.add_argument("--text", default="今天天气真好，适合出门散步。")
    ap.add_argument("--voice", default="Cherry")
    ap.add_argument("--model", default="qwen3-tts/speech-synthesis")
    ap.add_argument("--base-url", default="https://api.crun.ai")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()

    calls: list[dict] = []
    orig = C._http_json

    def wrapper(url, payload=None, headers=None, method=None, timeout=120):
        rec = {"url": url, "method": method or ("POST" if payload is not None else "GET"),
               "headers": _mask(headers), "request_body": payload}
        try:
            resp = orig(url, payload=payload, headers=headers, method=method, timeout=timeout)
        except Exception as exc:                                  # noqa: BLE001
            body = ""
            if hasattr(exc, "read"):
                try:
                    body = exc.read().decode("utf-8", "replace")[:500]
                except Exception:                                 # noqa: BLE001
                    body = ""
            rec["error"] = {"type": type(exc).__name__, "message": str(exc)[:300],
                            "http_status": getattr(exc, "code", None), "body": body}
            calls.append(rec)
            raise
        rec["response"] = resp
        calls.append(rec)
        return resp

    C._http_json = wrapper
    OUT.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "schema": "crun_tts_protocol_probe/v1",
        "probed_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "endpoint_base": args.base_url, "model_under_test": args.model,
        "voice_under_test": args.voice, "text": args.text, "calls": calls,
    }
    try:
        got = C.crun_tts(args.base_url, args.key, args.text, str(OUT), voice=args.voice,
                         model=args.model, timeout=args.timeout, log=lambda m: print(m))
        head = OUT.read_bytes()[:12]
        result.update({
            "ok": True, "out_path": str(OUT), "bytes": OUT.stat().st_size,
            "first_bytes_hex": head.hex(),
            "container_guess": "mp3" if (head[:3] == b"ID3" or head[:2] == b"\xff\xfb") else "?",
        })
        probe = ROOT / "legacy" / "tools" / "ffmpeg" / "ffprobe.exe"
        if probe.is_file():
            cp = subprocess.run([str(probe), "-v", "error", "-show_entries",
                                 "stream=codec_name,sample_rate,channels,duration",
                                 "-of", "json", str(OUT)],
                                capture_output=True, text=True, timeout=120)
            result["ffprobe"] = {"exit": cp.returncode,
                                 "stdout": json.loads(cp.stdout or "{}"),
                                 "stderr": cp.stderr[-400:]}
        print("\n成功：%s（%d 字节）" % (got, OUT.stat().st_size))
    except Exception as exc:                                      # noqa: BLE001
        result.update({"ok": False, "error": "%s: %s" % (type(exc).__name__, str(exc))})
        print("\n失败：%s" % result["error"])

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("证据已写入 %s" % EVIDENCE)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
