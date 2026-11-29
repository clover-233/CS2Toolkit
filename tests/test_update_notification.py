import base64
import json
import os
import shutil
import unittest

import test_update_install as fixture
from update_notice_helpers import launch_recorded_installer


@unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows PowerShell required')
class UpdateNotificationTests(unittest.TestCase):
    setUp = fixture.UpdateInstallerTests.setUp
    cleanup = fixture.UpdateInstallerTests.cleanup
    write_manifest = fixture.UpdateInstallerTests.write_manifest
    plan = fixture.UpdateInstallerTests.plan

    def run_installer(self, plan, fail_notice=False):
        self.assertTrue(callable(getattr(fixture.install, 'prepare_install_helpers', None)),
                        'The installer must carry its independent completion notifier')
        process = launch_recorded_installer(fixture.install, plan, self.base, fail_notice=fail_notice)
        self.children.append(process)
        self.assertEqual(process.wait(timeout=25), 0)
        return json.loads((self.cache/'install-result.json').read_text(encoding='utf-8-sig'))

    def test_success_notifies_only_after_files_are_committed_and_cleans_tray_icon(self):
        self.manifest['version'] = '1.6.2'
        self.write_manifest()
        result = self.run_installer(self.plan())
        self.assertEqual(result['status'], 'installed', result)
        self.assertEqual(result['notification'], 'submitted', result)
        notice = json.loads((self.base/'notice.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(notice['installed_status'], 'installed')
        self.assertEqual(base64.b64decode(notice['entry_bytes']), b'new launcher')
        self.assertIn('更新完成', notice['title'])
        self.assertIn('1.6.2', notice['text'])
        self.assertIn('重新启动工具箱', notice['text'])
        self.assertTrue(notice['disposed'])
        self.assertFalse(notice['visible_at_dispose'])

    def test_failed_install_never_sends_success_notification(self):
        plan = self.plan()
        document = json.loads(plan.read_text(encoding='utf-8'))
        from pathlib import Path
        (Path(document['stage_root'])/'runtime/engine.dll').write_bytes(b'corrupt')
        result = self.run_installer(plan)
        self.assertEqual(result['status'], 'failed', result)
        self.assertFalse((self.base/'notice.json').exists())
        self.assertEqual((self.root/self.alias).read_bytes(), b'old launcher')

    def test_notification_failure_keeps_successful_install_and_receipt(self):
        result = self.run_installer(self.plan(), fail_notice=True)
        self.assertEqual(result['status'], 'installed', result)
        self.assertEqual(result['notification'], 'failed', result)
        self.assertEqual((self.root/self.alias).read_bytes(), b'new launcher')
        self.assertTrue((self.cache/'installed.json').is_file())
