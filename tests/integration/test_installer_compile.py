"""Opt-in small Inno compilation / install fixture, never the 3GB payload.
JIURI_TEST_ISCC must be an explicit existing ISCC.exe path.
JIURI_TEST_INSTALL=yes additionally runs the synthetic installer and its uninstaller.
"""
from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
NODE = ROOT / 'dist/九日AI剪辑/legacy/vendor/hypit/node/node.exe'
ISCC = os.environ.get('JIURI_TEST_ISCC', '')
spec = importlib.util.spec_from_file_location('installer_fixture_builder', ROOT / 'scripts/build_installer_payload.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@contextmanager
def fixture_dir():
    base = Path(tempfile.mkdtemp(prefix='.installer-compile-', dir=ROOT))
    try:
        yield str(base)
    finally:
        # Both rollback trees and Inno's finalizer can outlive ordinary MAX_PATH.
        cleanup_path = '\\\\?\\' + str(base) if os.name == 'nt' else str(base)
        for attempt in range(30):
            try:
                shutil.rmtree(cleanup_path)
                break
            except FileNotFoundError:
                break
            except OSError as e:
                if getattr(e, 'winerror', None) not in (5, 32, 145) or attempt == 29:
                    raise
                time.sleep(0.2)


@unittest.skipUnless(ISCC and Path(ISCC).is_file() and NODE.is_file(), 'Set explicit JIURI_TEST_ISCC; uses bundled Node only')
class InstallerCompileTests(unittest.TestCase):
    def test_compile_small_fixture(self):
        with fixture_dir() as td:
            base = Path(td)
            source = base / 'source'
            source.mkdir()
            (source / '九日AI剪辑.exe').write_bytes(b'synthetic-not-executable')
            (source / 'legacy/data').mkdir(parents=True)
            (source / 'legacy/config.ini').write_text('fixture config', encoding='utf-8')
            deep_rel = '/'.join(['n' * 25] * 7 + ['deep.txt'])
            deep = source / deep_rel
            deep.parent.mkdir(parents=True)
            deep.write_text('deep fixture', encoding='utf-8')
            bundle = base / 'bundle'
            builder.build(source, bundle, fixture=True)
            shutil.copy2(NODE, bundle / 'node.exe')
            env = os.environ.copy()
            env['TEMP'] = env['TMP'] = str(base)
            compiled = subprocess.run([ISCC, str(ROOT / 'packaging/installer.iss'),
                '/DInstallerFixture', '/DAppVersion=0.0.0-path-fixture',
                '/DPayloadDir=' + str(bundle), '/O' + str(base), '/FJiuriInstallerFixture'],
                capture_output=True, text=True, errors='replace', env=env)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            print(compiled.stdout[-1200:])
            if env.get('JIURI_TEST_INSTALL') == 'yes':
                target = base / 'installed'
                install_log = base / 'install.log'
                run = subprocess.run([str(base / 'JiuriInstallerFixture.exe'),
                    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NOICONS',
                    '/TASKS=', '/DIR=' + str(target), '/LOG=' + str(install_log)], env=env, timeout=120)
                self.assertEqual(run.returncode, 0, install_log.read_text(encoding='utf-8-sig', errors='replace'))
                self.assertTrue((target / '九日AI剪辑.exe').is_file())
                self.assertTrue((target / '.installer/receipt.json').is_file())
                (target / 'legacy/data/user.txt').write_text('preserve', encoding='utf-8')
                self.assertEqual((target / deep_rel).read_text(), 'deep fixture')
                self.assertGreater(len(str(target / deep_rel)) + len('.stage-123456789012'), 260)
                original_tx = (target / '.installer/transaction.json').read_bytes()
                fail_args = list(compiled.args)
                fail_args[-1] = '/FJiuriInstallerFailure'
                fail_args.append('/DInstallerFixtureFailure')
                fail_compile = subprocess.run(fail_args, capture_output=True, text=True, errors='replace', env=env)
                self.assertEqual(fail_compile.returncode, 0, fail_compile.stdout + fail_compile.stderr)
                failed_log = base / 'failed-upgrade.log'
                failed = subprocess.run([str(base / 'JiuriInstallerFailure.exe'),
                    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NOICONS',
                    '/TASKS=', '/DIR=' + str(target), '/LOG=' + str(failed_log)], env=env, timeout=120)
                self.assertNotEqual(failed.returncode, 0, failed_log.read_text(encoding='utf-8-sig', errors='replace'))
                self.assertIn('Payload rolled back', failed_log.read_text(encoding='utf-8-sig', errors='replace'))
                self.assertEqual((target / '.installer/transaction.json').read_bytes(), original_tx)
                self.assertEqual((target / 'legacy/data/user.txt').read_text(), 'preserve')
                print('Synthetic Inno post-publication failure restored the previous tree.')
                # Wait for the actual spawned Inno uninstaller, not only its bootstrap.
                uninstall_log = base / 'uninstall.log'
                run = subprocess.run([str(target / 'unins000.exe'), '/VERYSILENT',
                    '/SUPPRESSMSGBOXES', '/NORESTART', '/LOG=' + str(uninstall_log)], env=env, timeout=120)
                self.assertEqual(run.returncode, 0)
                self.assertFalse((target / '九日AI剪辑.exe').exists())
                self.assertEqual((target / 'legacy/data/user.txt').read_text(), 'preserve')
                print('Synthetic Inno install/uninstall passed; mutable data retained.')



if __name__ == '__main__':
    unittest.main()
