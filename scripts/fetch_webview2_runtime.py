"""把微软官方 WebView2 Evergreen **离线**运行时安装器取到 packaging/redist/WebView2。

为什么要这一步：九日AI剪辑的界面靠 WebView2（pywebview/EdgeChromium）。Win11 与多数 Win10
自带，但“从未装过任何东西的电脑”不能假设有；原始 installer.iss 在缺失时只给一个微软下载
网址，等于把联网当依赖。这里把官方 Standalone（非 1.8 MB bootstrapper）放进交付包：

  https://go.microsoft.com/fwlink/?linkid=2124701
  → MicrosoftEdgeWebView2RuntimeInstallerX64.exe（约 205 MB，安装时无需联网）

规则：
* 只认 lock 里钉死的 sha256 与“签名者为 Microsoft Corporation 且证书链有效”；
* 已有缓存且 sha256 一致就直接用，不重复下载（构建可离线重复执行）；
* 下载走 https 官方跳转，落 .part 再原子改名；
* 校验失败一律失败（不静默降级），因为它会被安装器在缺运行时静默执行。

用法：
    python scripts/fetch_webview2_runtime.py            # 取/校验
    python scripts/fetch_webview2_runtime.py --check    # 只校验现有缓存
    python scripts/fetch_webview2_runtime.py --print-path
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from app_version import read_app_version  # noqa: E402  版本单源（不让 UA 里出现版本字面量）

LOCK = {
    "name": "MicrosoftEdgeWebView2RuntimeInstallerX64.exe",
    "url": "https://go.microsoft.com/fwlink/?linkid=2124701",
    "kind": "evergreen-standalone-x64",
    "bytes": 214823632,
    "sha256": "9b0142e22e8daa92855d746ae4d1e9eeef561ccaf67d1dd452165c4af3df3191",
    "product_version": "1.3.299.15",
    "signer": "Microsoft Corporation",
    "note": "1.8 MB 的 LinkId=2124703 是在线 bootstrapper，不能用于离线安装。",
}

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET_DIR = ROOT / "packaging" / "redist" / "WebView2"
TARGET = TARGET_DIR / LOCK["name"]
RECORD = TARGET_DIR / "webview2.json"


def sha256_of(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(8 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _powershell_invocation() -> tuple[list[str], dict[str, str]]:
    """挑一个能真跑 Get-AuthenticodeSignature 的 PowerShell，并给出干净的模块路径。

    两个坑都是实测踩出来的：
      1. 优先 PowerShell 7（pwsh）。本机 5.1 在 PSModulePath 里混进 PS7 模块目录时，
         会去加载 PS7 版 Microsoft.PowerShell.Security 而失败，报
         `CommandNotFoundException: Could notAutoloadMatchingModule` —— 于是
         Get-AuthenticodeSignature 根本不存在，验签结论被读成 unknown，看着像
         「签名无效」，实际文件签名是 Valid。
      2. 回落 5.1 时先把 PS7/PS6 的模块目录从 PSModulePath 里剔掉，让它只认自己的
         系统模块目录。
    """
    env = dict(os.environ)
    pwsh = shutil.which("pwsh")
    if pwsh:
        return [pwsh, "-NoProfile", "-NonInteractive", "-Command"], env
    # Windows 上 os.environ 的键全是大写（PSMODULEPATH），取的时候不能按字面写。
    existing = next((k for k in env if k.upper() == "PSMODULEPATH"), None)
    keep = [p for p in (env.get(existing) or "").split(os.pathsep)
            if p and "powershell\\7" not in p.lower() and "powershell\\6" not in p.lower()]
    if existing:
        env.pop(existing, None)
    if keep:
        env["PSModulePath"] = os.pathsep.join(keep)
    return [shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive", "-Command"], env


def signature_ok(path: pathlib.Path) -> tuple[bool, str]:
    """调用系统 Authenticode 校验；只接受 Valid 且签名者为微软。

    编码必须钉死成 UTF-8，两头都要：
      * 子进程开头先 `[Console]::OutputEncoding = UTF8`，让它按 UTF-8 写管道；
      * Python 这边 `encoding="utf-8", errors="replace"`。
    不钉的话，本机控制台是 936(GBK) 时 PowerShell 会混着吐 UTF-8 字节，`text=True`
    按 cp936 解码直接抛 UnicodeDecodeError —— 崩在读取线程里，`stdout` 变成空串，
    于是 STATUS 取不到，整个门禁报「Authenticode status=unknown」。
    """
    script = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false);"
        "$s = Get-AuthenticodeSignature -LiteralPath '{}';"
        " Write-Output ('STATUS=' + $s.Status);"
        " Write-Output ('SUBJECT=' + $s.SignerCertificate.Subject)"
    ).format(str(path).replace("'", "''"))
    command, env = _powershell_invocation()
    try:
        completed = subprocess.run(
            command + [script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover - 环境异常
        return False, f"signature check failed to run: {exc}"
    out = completed.stdout or ""
    fields = dict(
        line.split("=", 1) for line in out.splitlines() if "=" in line and line.split("=", 1)[0] in {"STATUS", "SUBJECT"}
    )
    status = (fields.get("STATUS") or "").strip()
    subject = (fields.get("SUBJECT") or "").strip()
    if status.lower() != "valid":
        detail = f"Authenticode status={status or 'unknown'}"
        noise = (completed.stderr or "").strip()
        if noise:                                  # 把 PowerShell 自己的话带出来，别只报 unknown
            detail += f" | stderr={noise[:200]}"
        return False, detail
    if LOCK["signer"] not in subject:
        return False, f"unexpected signer: {subject or 'unknown'}"
    return True, subject


def write_record(path: pathlib.Path, actual_sha: str) -> None:
    record = dict(LOCK)
    record["sha256"] = actual_sha
    record["bytes"] = path.stat().st_size
    record["path_in_package"] = "redist/WebView2/" + LOCK["name"]
    RECORD.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def download(destination: pathlib.Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    started = time.time()
    request = urllib.request.Request(LOCK["url"],
                                     headers={"User-Agent": "jiuri-build/%s" % read_app_version()})
    with urllib.request.urlopen(request, timeout=120) as response, open(temporary, "wb") as handle:
        expected = int(response.headers.get("Content-Length") or 0)
        written = 0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)
            written += len(chunk)
            if expected and written % (32 << 20) < (1 << 20):
                print(f"  ... {written / (1 << 20):.0f} / {expected / (1 << 20):.0f} MB", flush=True)
    os.replace(temporary, destination)
    print(f"downloaded {destination.stat().st_size} bytes in {time.time() - started:.1f}s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch/verify the bundled offline WebView2 runtime installer")
    parser.add_argument("--check", action="store_true", help="only verify the existing file")
    parser.add_argument("--print-path", action="store_true", help="print the packaged path and exit")
    parser.add_argument("--force", action="store_true", help="re-download even when the cache matches")
    args = parser.parse_args(argv)

    if args.print_path:
        print(TARGET)
        return 0

    if not TARGET.exists() or args.force:
        if args.check:
            print(f"FAIL: missing {TARGET}", file=sys.stderr)
            return 1
        print(f"fetching {LOCK['name']} from {LOCK['url']}")
        download(TARGET)

    digest = sha256_of(TARGET)
    if digest != LOCK["sha256"]:
        print(
            f"FAIL: sha256 mismatch for {TARGET}\n  expected {LOCK['sha256']}\n  actual   {digest}",
            file=sys.stderr,
        )
        return 1
    if TARGET.stat().st_size != LOCK["bytes"]:
        print(f"FAIL: size {TARGET.stat().st_size} != {LOCK['bytes']}", file=sys.stderr)
        return 1
    good, detail = signature_ok(TARGET)
    if not good:
        print(f"FAIL: signature check rejected the file: {detail}", file=sys.stderr)
        return 1
    write_record(TARGET, digest)
    print(
        json.dumps(
            {
                "ok": True,
                "path": str(TARGET),
                "bytes": TARGET.stat().st_size,
                "sha256": digest,
                "signer": detail,
                "product_version": LOCK["product_version"],
                "record": str(RECORD),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
