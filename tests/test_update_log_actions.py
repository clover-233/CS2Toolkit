import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, QObject
from PySide6.QtTest import QTest
import test_gsi_config_sync as fixture


class UpdateLogActionTests(unittest.TestCase):
    setUp = fixture.GsiAutoSyncIntegrationTests.setUp
    close_window = fixture.GsiAutoSyncIntegrationTests.close_window

    def actions(self):
        actions = getattr(self.window, 'diagnostic_actions', None)
        self.assertIsNotNone(actions, 'Failure notices and the logo export gesture must be wired')
        return actions

    def test_automatic_failure_shows_in_app_and_system_with_log_actions(self):
        with patch.object(self.window.tray_icon, 'showMessage') as notify:
            self.window._update_status('failed', {'version':'1.6.4','sources':[]})
        self.assertTrue(notify.called)
        self.assertIn('日志', notify.call_args.args[1])
        actions = self.actions()
        self.assertIsNotNone(actions.failure_bar)
        self.assertIn('开发者', actions.failure_bar.contentLabel.text())
        self.assertIsNotNone(actions.failure_bar.findChild(QObject, 'update_failure_logs'))

    def test_clicking_system_notice_opens_log_directory(self):
        actions = self.actions()
        with patch.object(self.window.tray_icon, 'showMessage'), \
             patch('app.ui.diagnostic_actions.QDesktopServices.openUrl', return_value=True) as open_url, \
             patch('app.ui.diagnostic_actions.log_directory', return_value=Path(self.temp.name)):
            self.window._update_status('failed', {'version':'1.6.4'})
            self.window.tray_icon.messageClicked.emit()
        self.assertEqual(open_url.call_count, 1)
        self.assertTrue(open_url.call_args.args[0].isLocalFile())

    def test_new_download_notification_does_not_keep_old_failure_click_action(self):
        self.actions()
        with patch.object(self.window.tray_icon, 'showMessage'), \
             patch('app.ui.diagnostic_actions.QDesktopServices.openUrl') as open_url:
            self.window._update_status('failed', {})
            self.window._update_status('downloading', {'version':'1.6.4'})
            self.window.tray_icon.messageClicked.emit()
        open_url.assert_not_called()

    def test_five_logo_clicks_request_export_once_and_cancel_creates_no_file(self):
        self.actions()
        with patch('app.ui.diagnostic_actions.QFileDialog.getSaveFileName', return_value=('', '')) as save, \
             patch('app.ui.diagnostic_actions.write_log_bundle') as export:
            for _ in range(4):
                QTest.mouseClick(self.window.titleBar.iconLabel, Qt.LeftButton)
            QTest.qWait(10)
            save.assert_not_called()
            QTest.mouseClick(self.window.titleBar.iconLabel, Qt.LeftButton)
            QTest.qWait(10)
            self.assertEqual(save.call_count, 1)
            export.assert_not_called()

    def test_logo_clicks_outside_three_second_window_do_not_trigger(self):
        actions = self.actions()
        with patch('app.ui.diagnostic_actions.monotonic', side_effect=[0, 0.2, 0.4, 4, 4.2]), \
             patch('app.ui.diagnostic_actions.QFileDialog.getSaveFileName') as save:
            for _ in range(5):
                QTest.mouseClick(self.window.titleBar.iconLabel, Qt.LeftButton)
            QTest.qWait(10)
        save.assert_not_called()

    def test_export_uses_chosen_destination_and_reports_errors(self):
        actions = self.actions()
        target = str(Path(self.temp.name)/'chosen.zip')
        with patch('app.ui.diagnostic_actions.QFileDialog.getSaveFileName', return_value=(target, 'ZIP')), \
             patch('app.ui.diagnostic_actions.write_log_bundle', return_value={'files':['event.log']}) as export:
            actions.export_logs()
        self.assertEqual(Path(export.call_args.args[1]), Path(target))
        with patch('app.ui.diagnostic_actions.QFileDialog.getSaveFileName', return_value=(target, 'ZIP')), \
             patch('app.ui.diagnostic_actions.write_log_bundle', side_effect=PermissionError('locked')), \
             patch.object(self.window, 'show_error') as show_error:
            actions.export_logs()
        show_error.assert_called_once()

    def test_install_failure_remains_visible_and_clickable_after_current_status(self):
        actions = self.actions()
        with patch.object(self.window.tray_icon, 'showMessage') as notify, \
             patch('app.ui.diagnostic_actions.QDesktopServices.openUrl', return_value=True) as open_url, \
             patch('app.ui.diagnostic_actions.log_directory', return_value=Path(self.temp.name)):
            self.window._update_status('install_failed', {'stage':'install','message':'locked'})
            bar = actions.failure_bar
            self.window._update_status('current', {'version':'1.6.4'})
            self.assertIs(actions.failure_bar, bar)
            self.assertIn('上次', bar.titleLabel.text())
            self.window.tray_icon.messageClicked.emit()
        self.assertEqual(notify.call_count, 1)
        self.assertEqual(open_url.call_count, 1)
