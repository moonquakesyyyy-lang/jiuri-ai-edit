"""核实：随包兼容层在服务 index.html 时是否注入了 #mod:<id> 兜底导航。

运行环境说明：子代理的结论是“旧页面不支持 hash 导航”，这句对**旧 web 自身 JS**成立；
但兼容层会在返回 index.html 时插入一小段 hook。这里用真实引擎验证到底注没注入。
"""
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.request
from http.cookiejar import CookieJar

root = pathlib.Path(r"D:\新\九日AI剪辑_v2")
legacy = root / "dist" / "九日AI剪辑" / "legacy"
python = legacy / "runtime" / "python" / "python.exe"
bootstrap = legacy / "app" / "src" / "legacy_bootstrap.py"
work = pathlib.Path(tempfile.mkdtemp(prefix="hash-hook-", dir=str(root / ".hook-check")))
data = work / "data"
data.mkdir(parents=True)

env = dict(os.environ)
env["TEMP"] = str(work)
env["TMP"] = str(work)
log = open(work / "engine.log", "w+b")
proc = subprocess.Popen([str(python), str(bootstrap), "--port", "0", "--token", "hook-probe",
                         "--data-dir", str(data)], env=env, stdout=log, stderr=subprocess.STDOUT)
try:
    port = None
    for _ in range(240):
        log.flush()
        text = (work / "engine.log").read_text(encoding="utf-8", errors="replace")
        match = re.search(r"https?://127\.0\.0\.1:(\d+)", text)
        if match:
            port = int(match.group(1))
            break
        time.sleep(0.5)
    assert port, "engine did not report a port"
    base = f"http://127.0.0.1:{port}"

    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    # 先拿票据换 cookie，再取工作台首页
    import hmac
    import hashlib
    ticket = hmac.new(b"hook-probe", b"workbench-launch", hashlib.sha256).hexdigest()
    with opener.open(f"{base}/api/compat/session?ticket={ticket}", timeout=30) as response:
        print("session status", response.status)
    with opener.open(base + "/", timeout=30) as response:
        html = response.read().decode("utf-8", "replace")
        print("index status", response.status, "bytes", len(html))

    report = {
        "engine_port": port,
        "injected_hook": "selectOriginalModule" in html,
        "hashchange_listener": "hashchange" in html,
        "switchTab_call": "switchTab('mod:'+id)" in html,
        "old_ui_marker": "switchTab" in html,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
finally:
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()
