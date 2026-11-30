import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget, QLabel
from app.logic import kill_icon_config
from app.logic.visual_handler import OverlayWindow
from app.ui.pages.visual_page import KillIconDialog

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self, visual): self.values = {'visual': dict(visual)}
    def get(self, key, default=None): return self.values.get(key, default)
    def set(self, key, value): self.values[key] = dict(value)


class KillIconPositionTests(unittest.TestCase):
    def test_legacy_bottom_setting_keeps_its_position_without_mutating_preferences(self):
        self.assertTrue(hasattr(kill_icon_config, 'kill_icon_offsets'), 'Two-axis positioning is missing')
        for bottom in (0, 100, 300):
            config = {'kill_icon_bottom': bottom, 'kill_icon_width': 321, 'kill_icon_height': 316}
            before = dict(config)
            offsets = kill_icon_config.kill_icon_offsets(config)
            rect = kill_icon_config.kill_icon_geometry(1920, 1080, 321, 316, *offsets)
            self.assertEqual(rect, ((1920-321)//2, 1080-316-bottom, 321, 316))
            self.assertEqual(config, before)

    def test_position_controls_move_in_all_directions_and_remove_bottom_control(self):
        config = Config({'kill_icon_bottom': 150})
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = KillIconDialog(config, parent); self.addCleanup(dialog.deleteLater)
        self.assertFalse(hasattr(dialog, 'bottom_slider'), 'Old distance-from-bottom slider is still present')
        self.assertFalse(any('距离底部' in label.text() for label in dialog.findChildren(QLabel)))
        self.assertEqual(dialog.y_spin.value(), -50)
        dialog.move_left_btn.click(); self.assertEqual(dialog.x_spin.value(), -10)
        dialog.move_right_btn.click(); self.assertEqual(dialog.x_spin.value(), 0)
        dialog.move_up_btn.click(); self.assertEqual(dialog.y_spin.value(), -60)
        dialog.move_down_btn.click(); self.assertEqual(dialog.y_spin.value(), -50)
        self.assertEqual(config.get('visual')['kill_icon_offset_y'], -50)
        dialog.close()

    def test_offsets_apply_to_both_image_and_video_at_multiple_resolutions(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                  foreground_game=lambda: None, place_overlay=lambda *args: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            overlay = OverlayWindow()
        try:
            for width, height in ((1920, 1080), (1440, 900), (720, 480)):
                overlay.resize(width, height)
                overlay.kill_icon_width = overlay.kill_icon_height = 120
                overlay.kill_icon_offset_x = -30; overlay.kill_icon_offset_y = -40
                overlay._layout_media()
                rect = overlay.kill_icon_label.geometry()
                self.assertEqual((rect.x(), rect.y()), ((width-120)//2-30, height-120-100-40))
                self.assertEqual(rect, overlay.kill_video_widget.geometry())
        finally:
            overlay.focus_timer.stop(); overlay.geometry_timer.stop(); overlay.close(); overlay.deleteLater()

    def test_invalid_offsets_and_resolution_changes_keep_icons_visible(self):
        self.assertTrue(hasattr(kill_icon_config, 'kill_icon_geometry'), 'Position clamping is missing')
        self.assertEqual(kill_icon_config.kill_icon_offsets({'kill_icon_offset_x': 'bad', 'kill_icon_offset_y': float('inf')}), (0, 0))
        for offsets in ((-99999, -99999), (99999, 99999)):
            x, y, w, h = kill_icon_config.kill_icon_geometry(720, 480, 320, 320, *offsets)
            self.assertGreaterEqual(x, 0); self.assertLessEqual(x+w, 720)
            self.assertGreaterEqual(y, 0); self.assertLessEqual(y+h, 480)

    def test_legacy_profile_import_replaces_existing_xy_without_touching_other_effects(self):
        import json
        from pathlib import Path
        import tempfile
        import zipfile
        from app.logic.config_manager import ConfigManager
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manager = ConfigManager.__new__(ConfigManager)
            manager.work_dir = str(root); manager.presets_file = str(root / 'preconfig.json')
            manager.config = {'visual': {'kill_icon_offset_x': 40, 'kill_icon_offset_y': 80, 'flash_enabled': True}}
            package = root / 'legacy.zip'
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr('.cs2toolkit_profile', '1')
                archive.writestr('config.json', json.dumps({'visual': {'kill_icon_bottom': 250}}))
            success, message = manager.import_config(str(package), {'visual_kill': True})
            self.assertTrue(success, message)
            self.assertEqual(kill_icon_config.kill_icon_offsets(manager.get('visual')), (0, -150))
            self.assertTrue(manager.get('visual')['flash_enabled'])


if __name__ == '__main__':
    unittest.main()
