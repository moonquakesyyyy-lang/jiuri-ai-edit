# -*- coding: utf-8 -*-
"""开发用命令行入口：python -m jiuri --port 8760 --no-auth

桌面版不经过这里（desktop/main.py 直接在进程内起服务）；这个入口只服务
「浏览器里调前端」和「CI 冒烟」两种场景。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import paths
from .server import JiuriService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jiuri", description="九日AI剪辑 本地服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8760)
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--no-auth", action="store_true", help="仅限本机开发：关闭 Bearer 校验")
    parser.add_argument("--print-bootstrap", action="store_true",
                        help="启动后输出一行 JSON（含 baseUrl/token），供脚本消费")
    args = parser.parse_args(argv)

    svc = JiuriService(data_dir=args.data_dir or None, token=args.token or None,
                       allow_no_auth=args.no_auth)
    port = svc.start(host=args.host, port=args.port)
    info = {"baseUrl": f"http://{args.host}:{port}", "token": svc.token,
            "version": __import__("jiuri").APP_VERSION,
            "dataDir": str(paths.user_data_dir())}
    print(json.dumps(info, ensure_ascii=False), flush=True)
    if svc.interrupted:
        print(f"[恢复] 已把 {len(svc.interrupted)} 个中断任务标记为失败", file=sys.stderr)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        svc.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
