"""Versioned local-media evidence using the speech engine's SHA-256/stat pattern.

Bindings describe the file accompanying a subtitle declaration or transcription.
create_source_binding and validate_source_binding return independent dictionaries.
verified_source_binding keeps a read handle and rechecks content before its context
exits; place it inside the database transaction to roll back on source changes.
"""
from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator, Mapping
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import re
import stat
import time


class MediaFingerprintError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = 409


def _changed():
    return MediaFingerprintError('E_MEDIA_SOURCE_CHANGED',
        '素材已变化，请新建作品重新导入字幕，或重新转写后导入')


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _safe_path(value):
    try:
        raw = os.fspath(value)
        if not isinstance(raw, str) or not raw or raw.startswith(('\\\\', '//')) or '\x00' in raw:
            raise ValueError
        path = Path(raw)
        if not path.is_absolute():
            raise ValueError
        for part in (path, *path.parents):
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError
        if not path.is_file():
            raise ValueError
        return path.resolve(strict=True)
    except (OSError, TypeError, ValueError, RuntimeError):
        raise MediaFingerprintError('E_MEDIA_SOURCE_UNAVAILABLE', '来源媒体不可读取，请重新导入') from None


def _hash(stream):
    stream.seek(0)
    digest = hashlib.sha256()
    deadline = time.monotonic() + 60
    while chunk := stream.read(1024 * 1024):
        if time.monotonic() > deadline:
            raise MediaFingerprintError('E_MEDIA_SOURCE_TIMEOUT', '来源媒体核验超过 60 秒，请稍后重试')
        digest.update(chunk)
    return digest.hexdigest()


def _check_stat(source, stream, before):
    if (_signature(source.stat()) != _signature(before)
            or source.stat().st_ctime_ns != before.st_ctime_ns
            or _signature(os.fstat(stream.fileno())) != _signature(before)):
        raise _changed()


def _check_binding(binding):
    if not isinstance(binding, dict) or not binding:
        raise MediaFingerprintError('E_MEDIA_SOURCE_UNVERIFIED',
            '旧字幕缺少来源记录，请新建作品重新导入并核对字幕，或重新转写后导入')
    media = binding.get('media')
    if (type(binding.get('version')) is not int or binding['version'] != 1
            or binding.get('kind') not in ('user_declared', 'transcription')
            or not isinstance(media, dict)
            or set(media) != {'path', 'size_bytes', 'mtime_ns', 'sha256', 'device', 'inode'}
            or not isinstance(media.get('path'), str)
            or any(type(media.get(key)) is not int or media[key] < 0
                   for key in ('size_bytes', 'mtime_ns', 'device', 'inode'))
            or not isinstance(media.get('sha256'), str)
            or re.fullmatch(r'[0-9a-f]{64}', media['sha256']) is None):
        raise MediaFingerprintError('E_MEDIA_SOURCE_BINDING', '字幕来源记录无效，请重新导入并核对')


@contextmanager
def verified_source_binding(path, binding=None, *, kind='user_declared'):
    """Create or validate evidence and recheck the held file before committing."""
    expected = deepcopy(binding)
    if expected is not None:
        _check_binding(expected)
        kind = expected['kind']
    if kind not in ('user_declared', 'transcription'):
        raise MediaFingerprintError('E_MEDIA_SOURCE_BINDING', '字幕来源类型无效')
    source = _safe_path(path)
    try:
        before = source.stat()
        with source.open('rb', buffering=0) as stream:
            _check_stat(source, stream, before)
            content_hash = _hash(stream)
            _check_stat(source, stream, before)
            media = {'path': str(source), 'size_bytes': before.st_size,
                     'mtime_ns': before.st_mtime_ns, 'sha256': content_hash,
                     'device': before.st_dev, 'inode': before.st_ino}
            if expected is not None and expected['media'] != media:
                raise _changed()
            result = expected if expected is not None else {'version': 1, 'kind': kind, 'media': media}
            try:
                yield deepcopy(result)
            finally:
                _check_stat(source, stream, before)
                if _hash(stream) != content_hash:
                    raise _changed()
                _check_stat(source, stream, before)
    except OSError:
        raise MediaFingerprintError('E_MEDIA_SOURCE_UNAVAILABLE', '来源媒体不可读取，请重新导入') from None


def create_source_binding(path, *, kind='user_declared') -> dict:
    with verified_source_binding(path, kind=kind) as binding:
        return binding


def validate_source_binding(binding, path) -> dict:
    _check_binding(binding)
    with verified_source_binding(path, binding) as verified:
        return verified


@contextmanager
def verified_source_bindings(path: str | os.PathLike, bindings: Mapping[str, dict]) -> Iterator[dict[str, dict]]:
    """Verify a nonempty group against one file with one entry and one exit hash.

    Each member retains its kind. Inputs and returned bindings are independent
    copies. Nest inside a transaction so exit failures propagate before commit.
    """
    if not isinstance(bindings, Mapping) or not bindings:
        raise MediaFingerprintError('E_MEDIA_SOURCE_BINDING', '来源绑定组须为非空具名映射')
    expected = {name: deepcopy(binding) for name, binding in bindings.items()}
    for name, binding in expected.items():
        if not isinstance(name, str) or not name.strip():
            raise MediaFingerprintError('E_MEDIA_SOURCE_BINDING', '来源绑定名称须为非空字符串')
        _check_binding(binding)
    first = next(iter(expected.values()))
    with verified_source_binding(path, first) as verified:
        for binding in expected.values():
            if binding['media'] != verified['media']:
                raise _changed()
        yield deepcopy(expected)
