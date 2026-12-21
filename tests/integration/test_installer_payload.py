"""Small, offline fixtures using the bundled Hypit Node runtime.
Run: python -m unittest discover -s tests/integration -p test_installer_payload.py -v
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'packaging/extras/installer-payload.cjs'


def _usable_node(candidate):
    if not candidate.is_file():
        return False
    try:
        probe = subprocess.run(
            [str(candidate), '-v'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


_node_candidates = [
    ROOT / 'dist/九日AI剪辑/legacy/vendor/hypit/node/node.exe',
    ROOT / 'legacy/vendor/hypit/node/node.exe',
]
NODE = next((candidate for candidate in _node_candidates if _usable_node(candidate)), None)
if NODE is None:
    _system_node = shutil.which('node')
    NODE = Path(_system_node) if _system_node and _usable_node(Path(_system_node)) else Path('__missing_node__')
spec = importlib.util.spec_from_file_location('installer_builder', ROOT / 'scripts/build_installer_payload.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@unittest.skipUnless(NODE.is_file(), 'Requires the bundled Hypit Node runtime')
class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='.installer-安装-', dir=ROOT)
        self.base = Path(self.tmp.name)
        self.source = self.base / 'src'
        self.source.mkdir()
        self.root = self.base / 'app'
        self.output = self.base / 'bundle'
        (self.source / 'legacy/data').mkdir(parents=True)
        (self.source / 'legacy/config.ini').write_text('default', encoding='utf-8')
        (self.source / '程序.txt').write_text('完整 Hypit Kino fixture', encoding='utf-8')
        (self.source / 'empty').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def build(self):
        return builder.build(self.source, self.output, fixture=True)

    def invoke(self, mode, ok=True, root=None, **extra):
        args = [str(NODE), str(HELPER), mode, '--root', str(root or self.root),
                '--manifest', str(self.output / 'payload-manifest.json'), '--fixture', 'yes']
        if mode == 'install':
            args += ['--payload', str(self.output / 'payload.bin')]
        for key, value in extra.items():
            args += ['--' + key, str(value)]
        env = os.environ.copy()
        env.pop('NODE_OPTIONS', None)
        env.pop('NODE_PATH', None)
        p = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', env=env)
        result = json.loads(p.stdout.strip())
        self.assertEqual(p.returncode == 0, ok, (p.stdout, p.stderr))
        self.assertEqual(result['ok'], ok)
        return result

    def test_deep_stage_unicode_empty_and_full_hash(self):
        # Final path fits MAX_PATH; sibling staging path intentionally exceeds it.
        budget = 253 - len(str(self.root)) - 1
        parts = ['n' * 22] * ((budget - 20) // 23)
        used = len('/'.join(parts)) + 1
        relative = '/'.join(parts + ['x' * (budget - used - 4) + '.txt'])
        deep = self.source / relative
        deep.parent.mkdir(parents=True)
        deep.write_bytes(b'deep-complete')
        m = self.build()
        result = self.invoke('install')
        self.assertEqual(result['files'], m['fileCount'])
        self.assertGreater(len(str(self.root / relative)) + len('.stage-123456789012'), 260)
        self.assertEqual((self.root / relative).read_bytes(), b'deep-complete')
        self.assertTrue((self.root / 'empty').is_dir())
        self.invoke('verify')

    def test_corruption_cleans_stage_and_keeps_previous(self):
        self.build()
        self.invoke('install')
        before = (self.root / '程序.txt').read_bytes()
        payload = self.output / 'payload.bin'
        data = bytearray(payload.read_bytes())
        data[-1] ^= 1
        payload.write_bytes(data)
        result = self.invoke('install', ok=False)
        self.assertIn('SHA256', result['error'])
        self.assertEqual((self.root / '程序.txt').read_bytes(), before)
        self.assertFalse(list(self.base.glob('app.stage-*')))
        self.assertFalse((self.base / 'app.install-lock').exists())

    def test_upgrade_rollback_and_uninstall_preserve_data(self):
        self.build()
        self.invoke('install')
        (self.root / 'legacy/config.ini').write_text('user config', encoding='utf-8')
        (self.root / 'legacy/data/task.json').write_text('user task', encoding='utf-8')
        (self.root / 'user-video.mp4').write_bytes(b'user output')
        (self.source / '程序.txt').write_text('new release', encoding='utf-8')
        self.build()
        result = self.invoke('install')
        self.assertTrue(Path(result['backup']).is_dir())
        self.assertEqual((self.root / 'legacy/config.ini').read_text(), 'user config')
        self.assertTrue((self.root / 'legacy/data/task.json').is_file())
        self.assertTrue((self.root / 'user-video.mp4').is_file())
        self.invoke('rollback')
        self.assertNotEqual((self.root / '程序.txt').read_text(encoding='utf-8'), 'new release')
        (self.root / '程序.txt').write_text('modified binary retained', encoding='utf-8')
        self.invoke('remove')
        self.assertTrue((self.root / 'legacy/config.ini').is_file())
        self.assertTrue((self.root / 'legacy/data/task.json').is_file())
        self.assertTrue((self.root / 'user-video.mp4').is_file())
        self.assertTrue((self.root / '程序.txt').is_file())

    def test_abort_fresh_and_upgrade_after_inno_failure(self):
        self.build()
        self.invoke('install')
        result = self.invoke('abort')
        self.assertFalse(self.root.exists())
        self.assertTrue(Path(result['saved']).is_dir())
        self.invoke('install')
        before = (self.root / '程序.txt').read_bytes()
        (self.source / '程序.txt').write_text('broken later install', encoding='utf-8')
        self.build()
        self.invoke('install')
        result = self.invoke('abort')
        self.assertTrue(result['restoredPrevious'])
        self.assertEqual((self.root / '程序.txt').read_bytes(), before)

    def test_path_budget_before_writes(self):
        self.build()
        root = self.base / ('long-' * 40)
        self.invoke('preflight', root=root, ok=False)
        self.assertFalse(root.exists())
        self.assertFalse(list(self.base.glob('*.stage-*')))
        # Deterministically simulate an 8.3 alias expanding to a long canonical parent.
        short = self.base / 'short-root'
        short.mkdir()
        script = (
            "const fs=require('node:fs');const original=fs.realpathSync.native;"
            "fs.realpathSync.native=p=>original(p).replace('short-root','x'.repeat(220));"
            "const h=require(" + json.dumps(str(HELPER)) + ");"
            "try{h.preflight(" + json.dumps(str(short / 'app')) + ",h.loadManifest("
            + json.dumps(str(self.output / 'payload-manifest.json')) + ").m,true);process.exitCode=1;}"
            "catch(e){if(!e.message.includes('canonical path'))throw e;}"
        )
        env = os.environ.copy()
        env.pop('NODE_OPTIONS', None)
        env.pop('NODE_PATH', None)
        probe = subprocess.run([str(NODE), '-e', script], capture_output=True, env=env)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertFalse((short / 'app').exists())

    def test_traversal_duplicate_and_bad_size_rejected(self):
        original = self.build()
        for edit in ('traversal', 'duplicate', 'size'):
            m = json.loads(json.dumps(original))
            if edit == 'traversal': m['files'][0]['path'] = '../escaped'
            if edit == 'duplicate': m['files'][1]['path'] = m['files'][0]['path'].upper()
            if edit == 'size': m['totalBytes'] += 1
            (self.output / 'payload-manifest.json').write_text(json.dumps(m), encoding='utf-8')
            self.invoke('install', ok=False)
            self.assertFalse(self.root.exists())

    def test_unknown_nonempty_directory_and_lock_rejected(self):
        self.build()
        self.root.mkdir()
        (self.root / 'important.txt').write_text('keep')
        self.invoke('install', ok=False)
        self.assertEqual((self.root / 'important.txt').read_text(), 'keep')
        (self.root / 'important.txt').unlink()
        lock = self.base / 'app.install-lock'
        lock.write_text('another installer')
        self.invoke('install', ok=False)
        self.assertEqual(lock.read_text(), 'another installer')

    def test_release_rejects_fixture_and_builder_requires_dependencies(self):
        self.build()
        self.invoke('preflight', fixture='no', ok=False)
        with self.assertRaisesRegex(ValueError, 'Missing bundled'):
            builder.build(self.source, self.base / 'release')

    def test_unchanged_payload_removed_but_defaults_kept(self):
        self.build()
        self.invoke('install')
        self.invoke('remove')
        self.assertFalse((self.root / '程序.txt').exists())
        self.assertTrue((self.root / 'legacy/config.ini').exists())

    def test_electron_config_and_data_survive_upgrade_and_removal(self):
        relative = Path('resources/backend/legacy')
        (self.source / relative / 'data').mkdir(parents=True)
        (self.source / relative / 'config.ini').write_text('default', encoding='utf-8')
        (self.source / relative / 'data/default.json').write_text('{}', encoding='utf-8')
        self.build()
        self.invoke('install')
        (self.root / relative / 'config.ini').write_text('user config', encoding='utf-8')
        (self.root / relative / 'data/default.json').write_text('user task', encoding='utf-8')
        self.invoke('install')
        self.assertEqual((self.root / relative / 'config.ini').read_text(), 'user config')
        self.assertEqual((self.root / relative / 'data/default.json').read_text(), 'user task')
        self.invoke('remove')
        self.assertEqual((self.root / relative / 'config.ini').read_text(), 'user config')
        self.assertEqual((self.root / relative / 'data/default.json').read_text(), 'user task')
        self.assertFalse((self.root / '程序.txt').exists())

    def test_locked_file_reports_blocked_instead_of_aborting(self):
        """卸载时解包器自己就是安装目录里的 node.exe，那个映像删不掉（EPERM）。

        旧实现在 unlink 抛 EPERM 时整个循环中止，导致该位置之后的文件全部残留
        （现场实测 28,450 个文件 / 1.4 GB）。现在必须：不抛、记为 blocked、
        写出 pending 清单，其余文件照常删完。
        """
        (self.source / 'sub').mkdir()
        (self.source / 'sub' / 'locked.bin').write_bytes(b'locked-bytes')
        (self.source / 'free.bin').write_bytes(b'free-bytes')
        self.build()
        self.invoke('install')
        pending = self.base / 'pending.txt'

        # Python 的 open() 不带 FILE_SHARE_DELETE，正好复现「映像被进程占用」。
        with open(self.root / 'sub' / 'locked.bin', 'rb'):
            result = self.invoke('remove', pending=pending)
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['blocked'], ['sub/locked.bin'])
            # 非 mutable 的三个文件里，除了被占用的那个都要删掉
            self.assertEqual(result['removed'], 2, result)
            self.assertTrue((self.root / 'sub' / 'locked.bin').exists())
            self.assertFalse((self.root / 'free.bin').exists())
            self.assertFalse((self.root / '程序.txt').exists())

        lines = [ln for ln in pending.read_text(encoding='utf-8').splitlines() if ln.strip()]
        self.assertIn('F sub/locked.bin', lines)
        self.assertIn('D sub', lines)
        # 最深的目录排在前面，安装器按顺序 RemoveDir 才能逐层清空
        dirs = [ln[2:] for ln in lines if ln.startswith('D ')]
        self.assertEqual(dirs, sorted(dirs, key=lambda p: p.count('/'), reverse=True))


if __name__ == '__main__':
    unittest.main()
