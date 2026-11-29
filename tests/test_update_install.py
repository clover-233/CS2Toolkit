"""Exercise the independent updater against owned Windows fixture trees."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from update_notice_helpers import launch_recorded_installer

try:
    from app.updates import install
except ImportError:
    install = None


def digest(value):
    return hashlib.sha256(value).hexdigest()


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows PowerShell required')
class UpdateInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='x20-update-installer-test-')
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'installed app'
        self.stage = self.base / 'download stage'
        self.cache = self.root / '.update-cache'
        self.root.mkdir()
        self.stage.mkdir()
        self.cache.mkdir()
        self.alias = 'my renamed player.exe'
        (self.root / self.alias).write_bytes(b'old launcher')
        (self.root / 'runtime').mkdir()
        (self.root / 'runtime' / 'engine.dll').write_bytes(b'old runtime')
        (self.root / 'preconfig.json').write_text('{"user": true}', encoding='utf-8')
        (self.root / 'notes.txt').write_text('keep user note', encoding='utf-8')
        self.contents = {'official.exe': b'new launcher', 'runtime/engine.dll': b'new runtime',
                         'runtime/new.dat': b'new program data', 'runtime/engine.exe': b'new engine'}
        self.manifest = {'schema': 1, 'version': '1.6.0', 'entrypoint': 'official.exe',
                         'runtime_entrypoint': 'runtime/engine.exe',
                         'files': {name: digest(value) for name, value in self.contents.items()},
                         'build_id': ''}
        for name, value in self.contents.items():
            target = self.stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
        self.write_manifest()
        self.children = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
        self.assertTrue(self.base.name.startswith('x20-update-installer-test-'))
        self.temp.cleanup()

    def write_manifest(self):
        metadata = {k:self.manifest[k] for k in ('version','entrypoint','runtime_entrypoint','files')}
        self.manifest['build_id'] = digest(json.dumps(metadata, sort_keys=True, ensure_ascii=False,
                                                     separators=(',',':')).encode())
        (self.stage / 'update-manifest.json').write_text(json.dumps(self.manifest), encoding='utf-8')

    def plan(self, pid=2147483647, executable=None, data_dir=None):
        self.assertIsNotNone(install, 'the independent installer module must exist')
        return install.create_install_plan(self.root, self.stage, self.manifest, self.alias,
                                           self.cache, 'a' * 64, data_dir or self.root,
                                           Path(executable or sys.executable), pid)

    def run_helper(self, plan):
        process = launch_recorded_installer(install, plan, self.base)
        self.children.append(process)
        self.assertEqual(process.wait(timeout=25), 0)
        return json.loads((self.cache / 'install-result.json').read_text(encoding='utf-8-sig'))

    def test_success_preserves_alias_user_data_and_writes_receipt(self):
        plan = self.plan()
        (self.cache / 'pending.json').write_text('{}', encoding='utf-8')
        result = self.run_helper(plan)
        self.assertEqual(result['status'], 'installed', result)
        self.assertEqual((self.root / self.alias).read_bytes(), b'new launcher')
        self.assertFalse((self.root / 'official.exe').exists())
        self.assertEqual((self.root / 'runtime/engine.dll').read_bytes(), b'new runtime')
        self.assertEqual((self.root / 'preconfig.json').read_text(), '{"user": true}')
        self.assertEqual((self.root / 'notes.txt').read_text(), 'keep user note')
        receipt = json.loads((self.cache / 'installed.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(receipt, {'version': '1.6.0', 'archive_sha256': 'a' * 64,
                                   'build_id': self.manifest['build_id'], 'entrypoint': self.alias})
        self.assertFalse((self.cache / 'pending.json').exists())
        self.assertTrue((self.root / 'update-manifest.json').is_file())
        self.assertEqual(list(self.cache.glob('install-stage-*')), [])

    def test_waits_for_captured_process_before_program_writes(self):
        sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])
        self.children.append(sleeper)
        plan = self.plan(sleeper.pid)
        helper = launch_recorded_installer(install, plan, self.base)
        self.children.append(helper)
        time.sleep(1)
        self.assertIsNone(helper.poll())
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')
        self.assertEqual((self.root / 'runtime/engine.dll').read_bytes(), b'old runtime')
        sleeper.wait(timeout=10)
        self.assertEqual(helper.wait(timeout=25), 0)
        self.assertEqual((self.root / self.alias).read_bytes(), b'new launcher')

    def test_rejects_altered_staged_file_before_mutation(self):
        plan = self.plan()
        document = json.loads(plan.read_text(encoding='utf-8'))
        (Path(document['stage_root']) / 'runtime/engine.dll').write_bytes(b'changed after staging')
        result = self.run_helper(plan)
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')
        self.assertEqual((self.root / 'runtime/engine.dll').read_bytes(), b'old runtime')

    def test_locked_runtime_rolls_back_retired_entrypoint(self):
        plan = self.plan()
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                      ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.CreateFileW(str(self.root / 'runtime/engine.dll'), 0x80000000, 1,
                                    None, 3, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            result = self.run_helper(plan)
        finally:
            kernel.CloseHandle(handle)
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')
        self.assertEqual((self.root / 'runtime/engine.dll').read_bytes(), b'old runtime')
        self.assertFalse((self.cache / 'installed.json').exists())
        self.assertFalse((self.root / 'runtime/new.dat').exists())

    def test_rejects_protected_and_malformed_manifest_paths(self):
        for name in ('../escaped.dll', 'runtime/../../escaped.dll', '/absolute.dll',
                     'C:/escaped.dll', 'runtime\\bad.dll', 'runtime/CON.txt',
                     'runtime/trailing. ', 'runtime//bad.dll', 'preconfig.json',
                     'configs/preferences.ini', 'music_kits/song.mp3', 'imported/clip.mp4',
                     'thumbnails/image.png', 'debug.log', 'diagnostics.jsonl',
                     'data_dir.redirect', 'runtime:stream'):
            with self.subTest(name=name):
                manifest = dict(self.manifest)
                manifest['files'] = dict(self.manifest['files'], **{name: 'b' * 64})
                self.assertIsNotNone(install, 'the independent installer module must exist')
                with self.assertRaises((ValueError, OSError)):
                    install.create_install_plan(self.root, self.stage, manifest, self.alias,
                                                self.cache, 'a' * 64, self.root,
                                                Path(sys.executable), 2147483647)
        self.assertFalse((self.base / 'escaped.dll').exists())

    def test_helper_rejects_junction_escape_before_touching_any_files(self):
        plan = self.plan()
        outside = self.base/'outside'
        outside.mkdir()
        sentinel=outside/'untouched.txt'
        sentinel.write_bytes(b'private')
        link=self.root/'runtime'
        (link/'engine.dll').unlink()
        link.rmdir()
        script=self.base/'create-link.ps1'
        script.write_text("New-Item -ItemType Junction -Path $env:CS2_TEST_LINK -Target $env:CS2_TEST_TARGET | Out-Null",encoding='utf-8')
        environment=dict(os.environ,CS2_TEST_LINK=str(link),CS2_TEST_TARGET=str(outside))
        child=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(script)],
                             env=environment,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode,0,child.stderr)
        try:
            result=self.run_helper(plan)
            self.assertEqual(result['status'],'failed',result)
            self.assertEqual(sentinel.read_bytes(),b'private')
            self.assertEqual((self.root/self.alias).read_bytes(),b'old launcher')
        finally:
            if link.exists():
                self.assertTrue(link.is_junction())
                os.rmdir(link)

    def test_rejects_directory_target_without_writing_program(self):
        (self.root / 'runtime/new.dat').mkdir()
        try:
            plan = self.plan()
        except ValueError:
            pass
        else:
            self.assertEqual(self.run_helper(plan)['status'], 'failed')
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')

    def test_helper_revalidates_tampered_plan_target(self):
        plan = self.plan()
        document = json.loads(plan.read_text(encoding='utf-8'))
        document['files'][0]['target'] = '../escaped.dll'
        plan.write_text(json.dumps(document), encoding='utf-8')
        result = self.run_helper(plan)
        self.assertEqual(result['status'], 'failed', result)
        self.assertFalse((self.base / 'escaped.dll').exists())
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')

    def test_rejects_custom_data_subtree(self):
        self.contents['my-data/asset.bin'] = b'user collision'
        self.manifest['files']['my-data/asset.bin'] = digest(b'user collision')
        (self.stage / 'my-data').mkdir()
        (self.stage / 'my-data/asset.bin').write_bytes(b'user collision')
        self.write_manifest()
        self.assertIsNotNone(install, 'the independent installer module must exist')
        with self.assertRaises(ValueError):
            self.plan(data_dir=self.root / 'my-data')

    def test_rejects_process_path_mismatch_without_writes(self):
        sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])
        self.children.append(sleeper)
        result = self.run_helper(self.plan(sleeper.pid, executable=self.root / self.alias))
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual((self.root / self.alias).read_bytes(), b'old launcher')


if __name__ == '__main__':
    unittest.main()
