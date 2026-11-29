import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile
import json

from app.main_window import CS2Tool
import test_gsi_config_sync as gsi_fixture


class UpdateDesktopTests(unittest.TestCase):
    setUp = gsi_fixture.GsiAutoSyncIntegrationTests.setUp
    close_window = gsi_fixture.GsiAutoSyncIntegrationTests.close_window

    def test_manual_check_starts_same_updater_without_browser_dialog(self):
        self.assertTrue(hasattr(self.window, 'auto_updater'))
        with patch.object(self.window.auto_updater, 'start', return_value=True) as start:
            self.window.check_for_updates()
        start.assert_called_once_with()

    def test_fallback_download_emits_only_one_system_notification(self):
        self.assertTrue(hasattr(self.window, '_update_status'))
        with patch.object(self.window.tray_icon, 'showMessage') as notify:
            self.window._update_status('downloading', {'version':'1.6.1','source':'gitee'})
            self.window._update_status('fallback', {'source':'gitee'})
            self.window._update_status('downloading', {'version':'1.6.1','source':'github'})
            self.assertEqual(notify.call_count, 1)
            self.assertIn('预下载', notify.call_args.args[1])
            self.window._update_status('ready', {'version':'1.6.1','source':'github'})
            self.assertEqual(notify.call_count, 2)
            self.assertIn('完全退出', notify.call_args.args[1])

    def test_minimizing_to_tray_does_not_start_installer(self):
        self.assertTrue(hasattr(self.window,'auto_updater'))
        self.window.config_manager.set('hide_close_prompt', True)
        self.window.config_manager.set('close_behavior','tray')
        self.window.show()
        with patch.object(self.window.auto_updater,'shutdown') as shutdown:
            self.assertFalse(self.window.close())
            shutdown.assert_not_called()
        self.assertFalse(self.window.isVisible())

    def test_release_zip_has_file_manifest_and_separate_sha256(self):
        from build import create_release_zip
        root=Path(self.temp.name)/'CS2Toolkit_v1.6.0'
        (root/'runtime').mkdir(parents=True)
        (root/'CS2Toolkit_v1.6.0.exe').write_bytes(b'launcher')
        (root/'runtime/CS2Toolkit_v1.6.0_runtime.exe').write_bytes(b'runtime')
        archive=Path(create_release_zip(str(root),'CS2Toolkit_v1.6.0'))
        with zipfile.ZipFile(archive) as incoming:
            self.assertIn('CS2Toolkit_v1.6.0/update-manifest.json',incoming.namelist())
            manifest=json.loads(incoming.read('CS2Toolkit_v1.6.0/update-manifest.json'))
            self.assertEqual(manifest['runtime_entrypoint'],'runtime/CS2Toolkit_v1.6.0_runtime.exe')
        self.assertTrue(archive.with_suffix('.update.json').exists())
        self.assertTrue(archive.with_name(archive.name+'.sha256').exists())
