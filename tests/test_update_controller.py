import hashlib
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from app.updates.package import write_package_manifest, file_sha256
from app.updates.releases import Release
import app.updates.controller as updater_module

try:
    from app.updates.controller import AutoUpdater, InstallContext
except ImportError:
    AutoUpdater = InstallContext = None

APP = QApplication.instance() or QApplication([])


def pump_until(predicate):
    deadline = time.monotonic()+6
    while not predicate() and time.monotonic()<deadline:
        QTest.qWait(10)
        time.sleep(.005)  # Yield the GIL to the Python file-verification worker.
    return bool(predicate())


class UpdateControllerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(AutoUpdater, 'The desktop updater must stage only verified releases')
        self.temp = tempfile.TemporaryDirectory(prefix='cs2-controller-update-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.install = self.root/'install'
        self.install.mkdir()
        self.cache = self.root/'cache'
        self.cache.mkdir()
        self.data = self.root/'data'
        self.data.mkdir()
        (self.install/'UserAlias.exe').write_bytes(b'old exe')
        self.context = InstallContext(self.install, 'UserAlias.exe', self.install/'UserAlias.exe')
        self.built = self.root/'release'
        self.built.mkdir()
        (self.built/'Official.exe').write_bytes(b'new exe')
        self.manifest = write_package_manifest(self.built, '1.6.0', 'Official.exe')
        self.archive = self.root/'release.zip'
        with zipfile.ZipFile(self.archive, 'w') as archive:
            for path in self.built.iterdir():
                archive.write(path, 'package/'+path.name)
        self.release = Release('gitee', '1.6.0', 'CS2Toolkit.zip', 'https://example.com/package',
                               file_sha256(self.archive), self.manifest['build_id'])
        owner = self
        class Client:
            errors = []
            def candidates(self, current): yield owner.release
            def download(self, release, destination, cancel):
                destination.write_bytes(owner.archive.read_bytes())
            def close(self): pass
        self.updater = AutoUpdater('1.6.0', self.data, context=self.context,
                                   cache_root=self.cache, client_factory=Client)
        self.addCleanup(self.updater.stop)
        self.states = []
        self.updater.status.connect(lambda state, detail: self.states.append((state, detail)))

    def check(self):
        self.updater.start()
        self.assertTrue(pump_until(lambda: not self.updater.busy))
        APP.processEvents()

    def test_explicit_install_local_test_marker_blocks_download_and_exit_install(self):
        manifest = write_package_manifest(self.install, '1.6.0', 'UserAlias.exe')
        (self.install/'local-test-build.json').write_text(json.dumps({'build_id': manifest['build_id']}))
        with patch.object(self.updater, '_resume_ready', side_effect=AssertionError('must not resume')):
            self.check()
        self.assertEqual(self.states[-1][0], 'local_test')
        self.assertFalse((self.cache/'pending.json').exists())
        self.updater._ready_plan = self.cache/'old-plan.json'
        with patch('app.updates.controller.launch_install') as launch:
            self.updater.shutdown()
            launch.assert_not_called()

    def test_marker_for_another_build_does_not_disable_normal_updates(self):
        write_package_manifest(self.install, '1.6.0', 'UserAlias.exe')
        (self.install/'local-test-build.json').write_text(json.dumps({'build_id': '0'*64}))
        self.check()
        self.assertEqual(self.states[-1][0], 'ready')

    def test_non_object_marker_does_not_block_normal_update_or_ready_install(self):
        write_package_manifest(self.install, '1.6.0', 'UserAlias.exe')
        (self.install/'local-test-build.json').write_text('[]')
        self.check()
        self.assertEqual(self.states[-1][0], 'ready')
        with patch('app.updates.controller.launch_install') as launch:
            self.updater.shutdown()
            launch.assert_called_once()

    def test_same_version_changed_hash_stages_and_waits_until_true_quit(self):
        self.check()
        self.assertEqual((self.install/'UserAlias.exe').read_bytes(), b'old exe')
        self.assertEqual([state for state, _ in self.states], ['downloading', 'ready'])
        self.assertTrue((self.cache/'pending.json').is_file())
        with patch('app.updates.controller.launch_install') as launch:
            self.assertFalse(launch.called)
            self.updater.shutdown()
            self.updater.shutdown()
            self.assertEqual(launch.call_count, 1)

    @unittest.skipUnless(Path('C:/Program Files/7-Zip/7z.exe').is_file(),'7-Zip fixture builder unavailable')
    def test_7z_download_reaches_verified_ready_plan_before_exit_install(self):
        self.archive=self.root/'release.7z'
        subprocess.run(['C:/Program Files/7-Zip/7z.exe','a','-t7z','-m0=LZMA2','-bso0','-bsp0',
                        str(self.archive),'.'],cwd=self.built,check=True)
        self.release=Release('gitee','1.6.0','CS2Toolkit.7z','https://example.com/package',
                             file_sha256(self.archive),self.manifest['build_id'])
        self.check()
        self.assertEqual([state for state,_ in self.states],['downloading','ready'])
        self.assertEqual((self.install/'UserAlias.exe').read_bytes(),b'old exe')
        self.assertTrue((self.cache/'pending.json').is_file())
        with patch('app.updates.controller.launch_install') as launch:
            self.updater.shutdown()
            launch.assert_called_once()

    def test_current_build_receipt_prevents_repeated_downloads(self):
        for path in self.built.iterdir():
            target = self.install/('UserAlias.exe' if path.name=='Official.exe' else path.name)
            target.write_bytes(path.read_bytes())
        (self.cache/'installed.json').write_text(json.dumps(dict(version='1.6.0',
            archive_sha256=self.release.sha256, build_id=self.manifest['build_id'], entrypoint='UserAlias.exe')))
        with patch('app.updates.controller.extract_verified_archive', side_effect=AssertionError('repeated download')):
            self.check()
        self.assertEqual(self.states[-1][0], 'current')
        self.assertFalse((self.cache/'pending.json').exists())

    def test_known_same_build_can_register_receipt_without_download(self):
        for path in self.built.iterdir():
            target = self.install/('UserAlias.exe' if path.name=='Official.exe' else path.name)
            target.write_bytes(path.read_bytes())
        self.check()
        self.assertEqual(self.states[-1][0], 'current')
        self.assertEqual(json.loads((self.cache/'installed.json').read_text())['archive_sha256'], self.release.sha256)

    def test_old_receipt_with_same_build_but_new_archive_hash_still_updates(self):
        for path in self.built.iterdir():
            target = self.install/('UserAlias.exe' if path.name=='Official.exe' else path.name)
            target.write_bytes(path.read_bytes())
        (self.cache/'installed.json').write_text(json.dumps(dict(version='1.6.0',archive_sha256='f'*64,
            build_id=self.manifest['build_id'],entrypoint='UserAlias.exe')))
        self.check()
        self.assertEqual(self.states[-1][0], 'ready')

    def test_corrupt_archive_never_becomes_install_plan(self):
        self.release = Release('gitee','1.6.0','CS2Toolkit.zip',self.release.url,'0'*64)
        self.check()
        self.assertEqual(self.states[-1][0], 'failed')
        self.assertFalse((self.cache/'pending.json').exists())
        with patch('app.updates.controller.launch_install') as launch:
            self.updater.shutdown()
            launch.assert_not_called()

    def test_shutdown_cancels_incomplete_download_without_waiting(self):
        entered = threading.Event()
        updater = self.updater
        class BlockingClient:
            errors=[]
            def candidates(self, current): yield self.release
            def download(self, release, destination, cancel):
                entered.set()
                cancel.wait(2)
                from app.updates.releases import UpdateCancelled
                raise UpdateCancelled('cancelled')
            def close(self): pass
        client = BlockingClient();client.release=self.release
        updater.client_factory=lambda:client
        updater.start()
        self.assertTrue(pump_until(entered.is_set))
        started=time.monotonic()
        with patch('app.updates.controller.launch_install') as launch:
            updater.shutdown()
            self.assertLess(time.monotonic()-started,.2)
            launch.assert_not_called()
        self.assertTrue(pump_until(lambda:not updater.busy))
        self.assertFalse((self.cache/'pending.json').exists())

    def test_ready_stage_survives_restart_and_does_not_download_twice(self):
        self.check()
        again = AutoUpdater('1.6.0',self.data,context=self.context,cache_root=self.cache,
                            client_factory=self.updater.client_factory)
        self.addCleanup(again.stop)
        states=[];again.status.connect(lambda state,details:states.append(state))
        again.start()
        self.assertTrue(pump_until(lambda:not again.busy))
        APP.processEvents()
        self.assertEqual(states,['ready'])

    def test_pending_update_still_checks_new_release_on_next_start(self):
        self.check()
        checks=[]
        class NewClient:
            errors=[]
            def candidates(inner, current):
                checks.append(current)
                yield self.release
            def download(*args): raise AssertionError('pending verified stage must be reused')
            def close(inner): pass
        again=AutoUpdater('1.6.0',self.data,context=self.context,cache_root=self.cache,client_factory=NewClient)
        self.addCleanup(again.stop)
        again.start()
        self.assertTrue(pump_until(lambda:not again.busy))
        self.assertEqual(checks,['1.6.0'])

    def test_verified_stage_does_not_keep_redundant_zip(self):
        self.check()
        self.assertEqual(list(self.cache.rglob('release.zip')), [])

    def test_cached_stage_must_match_descriptor_build_identity(self):
        self.check()
        inconsistent=Release('gitee','1.6.0',self.release.name,self.release.url,
                             self.release.sha256,'0'*64)
        self.assertFalse(self.updater._resume_ready(inconsistent))

    def test_compiled_runtime_finds_renamed_outer_launcher_with_launch_hint(self):
        runtime=self.install/'runtime/Official_runtime.exe'
        runtime.parent.mkdir()
        runtime.write_bytes(b'compiled runtime')
        (self.install/'old-unused.exe').write_bytes(b'unused')
        with patch.object(updater_module.sys, 'frozen', False, create=True), \
             patch.object(updater_module.sys.modules['__main__'], '__compiled__', True, create=True), \
             patch.object(updater_module.sys, 'argv', [str(runtime)]), \
             patch.dict(os.environ, {'CS2TOOLKIT_LAUNCHER_PATH':str(self.install/'UserAlias.exe')}):
            context=updater_module.installation_context()
        self.assertIsNotNone(context)
        self.assertEqual(context.root,self.install)
        self.assertEqual(context.entrypoint_alias,'UserAlias.exe')
