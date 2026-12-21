#!/usr/bin/env python3
"""Offline complete onedir -> streaming payload. Does not stage/build the application."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil

REQUIRED_FILES = (
    '九日AI剪辑.exe', 'legacy/runtime/python/python.exe',
    'legacy/runtime/kino/python.exe', 'legacy/vendor/hypit/node/node.exe',
    'legacy/vendor/hypit/bin/hypit.mjs', 'legacy/app/src/legacy_bootstrap.py',
    'legacy/tools/ffmpeg/ffmpeg.exe', 'legacy/tools/ffmpeg/ffprobe.exe',
    'legacy/config.ini',
)
REQUIRED_DIRS = ('legacy/vendor/hypit/node_modules', 'legacy/vendor/hypit/packages',
                 'legacy/runtime/kino', 'legacy/runtime/python')


def build(source: Path, output: Path, fixture: bool = False) -> dict:
    source, output = source.resolve(), output.resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('Source and output must be disjoint trees')
    if not fixture:
        for rel in REQUIRED_FILES:
            if not (source / rel).is_file():
                raise ValueError('Missing bundled file: ' + rel)
        for rel in REQUIRED_DIRS:
            if not (source / rel).is_dir() or not any((source / rel).iterdir()):
                raise ValueError('Missing/empty bundled directory: ' + rel)
    output.mkdir(parents=True, exist_ok=True)
    # Never publish a manifest referring to an incomplete payload.
    tmp = output / 'payload.bin.partial'
    entries, directories, seen = [], [], set()
    offset = 0
    try:
        with tmp.open('wb') as dst:
            for base, dirs, files in os.walk(source, followlinks=False):
                dirs.sort()
                for name in sorted(dirs + files):
                    path = Path(base) / name
                    if path.is_symlink() or path.is_junction():
                        raise ValueError('Links/junctions require explicit staging materialization: ' + str(path))
                    rel = path.relative_to(source).as_posix()
                    if rel.split('/')[0].lower() == '.installer':
                        raise ValueError('Reserved payload directory: .installer')
                    key = rel.casefold()
                    if key in seen:
                        raise ValueError('Case-insensitive path collision: ' + rel)
                    seen.add(key)
                    if path.is_dir():
                        directories.append(rel)
                        continue
                    h = hashlib.sha256()
                    size = 0
                    with path.open('rb') as src:
                        while chunk := src.read(1024 * 1024):
                            dst.write(chunk)
                            h.update(chunk)
                            size += len(chunk)
                    entries.append(dict(path=rel, offset=offset, size=size, sha256=h.hexdigest()))
                    offset += size
        manifest = dict(format='jiuri-payload-v1', standalone=not fixture,
                        files=entries, directories=directories, fileCount=len(entries), totalBytes=offset)
        os.replace(tmp, output / 'payload.bin')
        (output / 'payload-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        if not fixture:
            shutil.copy2(source / 'legacy/vendor/hypit/node/node.exe', output / 'node.exe')
        print(json.dumps(dict(files=len(entries), bytes=offset,
                              maxRelative=max((len(e['path'].encode('utf-16-le')) // 2 for e in entries), default=0),
                              output=str(output)), ensure_ascii=False))
        return manifest
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--fixture', action='store_true', help='Synthetic tests only; not a standalone release')
    a = p.parse_args()
    build(a.source, a.output, a.fixture)
