import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication, QWidget

from app.logic.config_manager import ConfigManager
from app.ui.pages.start_button_page import StartButtonPage

APP = QApplication.instance() or QApplication([])


class StartButtonPageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='sb-ui-')
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.game = root / 'steamapps/common/Counter-Strike Global Offensive'
        self.target = self.game / 'game/csgo/panorama/videos/linemap.webm'
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'original')
        self.source = root / 'custom.webm'
        self.source.write_bytes(b'custom')
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.window.steam_path = str(self.game)
        self.window.config_manager = ConfigManager.__new__(ConfigManager)
        self.window.config_manager.config = {}
        self.window.config_manager.presets_file = str(root / 'preconfig.json')
        self.window.show_error = Mock()
        self.window.show_success = Mock()
        self.page = StartButtonPage(self.window)
        self.addCleanup(self.page.deleteLater)

    def test_buttons_replace_restore_and_persist_selection_only_after_success(self):
        self.page.video_entry.setText(str(self.source))
        self.page.execute_btn.click()
        self.window.show_error.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b'custom')
        self.assertEqual(self.window.config_manager.get('current_start_button_path'), str(self.source))
        self.page.restore_btn.click()
        self.window.show_error.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b'original')
        self.assertEqual(self.window.config_manager.get('current_start_button_path'), '')

    def test_invalid_selection_does_not_report_success_or_save(self):
        self.page.video_entry.setText(str(self.source.with_suffix('.mp4')))
        self.page.execute_btn.click()
        self.window.show_error.assert_called_once()
        self.window.show_success.assert_not_called()
        self.assertIsNone(self.window.config_manager.get('current_start_button_path'))
        self.assertEqual(self.target.read_bytes(), b'original')

    def test_missing_game_path_does_not_write(self):
        self.window.steam_path = ''
        self.page.video_entry.setText(str(self.source))
        self.page.execute_btn.click()
        self.window.show_error.assert_called_once()
        self.assertEqual(self.target.read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
