"""Prepare a relocatable Hypit candidate using ONLY delivered executables.
Optional browser download is a BUILD action, never a startup action. The resulting
catalog uses paths relative to legacy/, which is the original service's cwd.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROWSER_VERSION = "156.0.8078.47"
BROWSER_URL = ("https://storage.googleapis.com/chrome-for-testing-public/" + BROWSER_VERSION
               + "/win64/chrome-headless-shell-win64.zip")


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def version(exe, args):
    probe_root = ROOT / ".runtime-probes"
    probe_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=probe_root) as tmp:
        env = dict(os.environ, TMP=tmp, TEMP=tmp, HYPIT_STATE_HOME=tmp)
        proc = subprocess.run([str(exe), *map(str, args)], capture_output=True, timeout=40, env=env,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    if proc.returncode:
        raise RuntimeError("Bundled tool version probe failed: " + exe.name)
    found = re.search(r"(?<![0-9])(\d+\.\d+\.\d+(?:\.\d+)?)\b", text)
    if not found:
        raise RuntimeError("No parseable tool version: " + exe.name)
    return found.group(1)


def fetch_browser(root):
    browser = root / "vendor/hypit/browser"
    lock = browser / "source-lock.json"
    executable = browser / "chrome-headless-shell-win64/chrome-headless-shell.exe"
    if executable.is_file() and lock.is_file():
        data = json.loads(lock.read_text(encoding="utf-8"))
        if data.get("version") != BROWSER_VERSION or sha(executable) != data["executable_sha256"]:
            raise RuntimeError("Existing browser does not match its source lock")
        return executable
    browser.parent.mkdir(parents=True, exist_ok=True)
    if browser.exists() and any(browser.iterdir()):
        raise RuntimeError("Browser directory is non-empty but incomplete; inspect it before retrying")
    with tempfile.TemporaryDirectory(prefix="hypit-browser-", dir=root) as tmp:
        tmp = Path(tmp)
        archive = tmp / "browser.zip"
        print("Downloading official Chrome for Testing headless shell:", BROWSER_URL, flush=True)
        with urllib.request.urlopen(BROWSER_URL, timeout=120) as source, archive.open("wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
        extracted = tmp / "extracted"
        extracted.mkdir()
        with zipfile.ZipFile(archive) as z:
            if sum(i.file_size for i in z.infolist()) > 2 * 1024**3:
                raise RuntimeError("Unexpected browser archive size")
            for member in z.infolist():
                target = (extracted / member.filename).resolve()
                if not target.is_relative_to(extracted.resolve()):
                    raise RuntimeError("Archive contains an escaping path")
            z.extractall(extracted)
        binary = extracted / "chrome-headless-shell-win64/chrome-headless-shell.exe"
        actual = version(binary, ["--version"])
        if actual != BROWSER_VERSION:
            raise RuntimeError("Downloaded browser reports an unexpected version")
        data = {"url": BROWSER_URL, "version": actual, "archive_sha256": sha(archive),
                "executable_sha256": sha(binary), "platform": "win64"}
        (extracted / "source-lock.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        if browser.exists():
            browser.rmdir()
        shutil.move(str(extracted), str(browser))
    return executable


def make_catalog(root):
    root = root.resolve()
    hypit = root / "vendor/hypit"
    node = hypit / "node/node.exe"
    cli = hypit / "bin/hypit.mjs"
    chrome = hypit / "browser/chrome-headless-shell-win64/chrome-headless-shell.exe"
    ffmpeg = root / "tools/ffmpeg/ffmpeg.exe"
    ffprobe = root / "tools/ffmpeg/ffprobe.exe"
    for p in (node, cli, chrome, ffmpeg, ffprobe):
        if not p.is_file() or not p.resolve().is_relative_to(root):
            raise RuntimeError("Missing/non-bundled executable: " + str(p.relative_to(root)))
    nv = version(node, ["--version"])
    cv = version(node, [cli, "--version"])
    bv = version(chrome, ["--version"])
    fv = version(ffmpeg, ["-version"])
    pv = version(ffprobe, ["-version"])
    if fv != pv:
        raise RuntimeError("FFmpeg/ffprobe version mismatch")
    def entry(p, ver=None):
        item = {"path": p.relative_to(root).as_posix(), "sha256": sha(p), "bytes": p.stat().st_size}
        if ver is not None:
            item["version"] = ver
        return item
    # A headless-shell executable supplies --version itself and launches the real
    # CDP renderer. No old-machine hardcoded chrome shim is retained.
    browser_entry = entry(chrome, bv)
    license_file = hypit / "LICENSE"
    demos = sorted((hypit / "candidate").glob("candidates/*/assets/demo.png"))
    candidate = {"id": "bundled-node-hypit-headless", "format": "jiuri.hypit-candidate@1",
        "label": "随包 Hypit / Node / Headless Shell（本地兼容候选）", "internal_test_only": True,
        "node": entry(node, nv), "cli": entry(cli, cv),
        "chrome": {"shim": browser_entry, "real": dict(browser_entry)},
        "ffmpeg": entry(ffmpeg, fv), "ffprobe": entry(ffprobe, pv),
        "demo": entry(demos[0]) if demos else None,
        "license": entry(license_file) if license_file.is_file() else None}
    document = {"format": "jiuri.hypit-candidate-catalog@1",
        "note": "全部执行路径相对包根；工作目录由兼容启动器固定；不查询系统浏览器或旧安装。",
        "candidates": [candidate]}
    output = hypit / "catalog.json"
    if output.is_file():
        previous = output.read_bytes()
        backups = ROOT / ".runtime-probes" / "catalog-backups"
        backups.mkdir(parents=True, exist_ok=True)
        backup = backups / (hashlib.sha256(previous).hexdigest() + ".json")
        if not backup.exists():
            backup.write_bytes(previous)
    temp = output.with_suffix(".json.tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, output)
    return {"catalog": str(output), "candidate": candidate["id"], "node": nv, "cli": cv,
            "browser": bv, "ffmpeg": fv, "paths_relative": True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--legacy-root", default=str(ROOT / "legacy"))
    parser.add_argument("--fetch-browser", action="store_true")
    args = parser.parse_args()
    root = Path(args.legacy_root).resolve()
    if args.fetch_browser:
        fetch_browser(root)
    print(json.dumps(make_catalog(root), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
