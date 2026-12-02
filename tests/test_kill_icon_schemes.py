import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import copy
import tempfile
import time
import unittest
from pathlib import Path

from types import SimpleNamespace
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from app.logic import kill_icon_config, kill_icon_schemes
from app.ui.kill_icon_screen_preview import KillIconScreenPreview
from app.ui.pages.visual_page import KillIconDialog

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self, visual=None): self.values = {'visual': copy.deepcopy(visual or {})}
    def get(self, key, default=None): return self.values.get(key, default)
    def set(self, key, value): self.values[key] = copy.deepcopy(value)


class CustomSchemeModuleTests(unittest.TestCase):
    def test_global_enable_flag_never_belongs_to_a_scheme_snapshot(self):
        visual = {'kill_icon_enabled': True, 'kill_icon_path': 'a.png',
                  'kill_icon_width': 150, 'kill_icon_height': 140,
                  'kill_icon_offset_x': 12, 'kill_icon_offset_y': -8}
        first = kill_icon_schemes.ensure_schemes(visual)
        self.assertEqual(len(visual['kill_icon_custom_schemes']), 1)
        self.assertEqual(visual['kill_icon_custom_id'], first)
        self.assertNotIn('kill_icon_enabled', visual['kill_icon_custom_schemes'][0]['settings'])
        visual['kill_icon_width'] = 260
        kill_icon_schemes.sync_active(visual)
        self.assertEqual(visual['kill_icon_custom_schemes'][0]['settings']['kill_icon_width'], 260)

        second = kill_icon_schemes.add(visual, '第二套')
        self.assertNotEqual(second, first)
        self.assertTrue(visual['kill_icon_enabled'], 'switching schemes must not disable the effect')
        self.assertEqual((visual['kill_icon_width'], visual['kill_icon_path']), (120, ''))

        kill_icon_schemes.activate(visual, first)
        self.assertTrue(visual['kill_icon_enabled'])
        self.assertEqual(visual['kill_icon_width'], 260)
        self.assertEqual(visual['kill_icon_path'], 'a.png')

    def test_new_scheme_starts_blank_and_can_be_renamed(self):
        visual = {}
        kill_icon_schemes.ensure_schemes(visual)
        new_id = kill_icon_schemes.add(visual, '连杀')
        self.assertEqual(visual['kill_icon_custom_id'], new_id)
        self.assertEqual(visual['kill_icon_path'], '')
        self.assertEqual((visual['kill_icon_width'], visual['kill_icon_height']), (120, 120))
        self.assertEqual(kill_icon_schemes.rename(visual, new_id, '  连杀2  '), '连杀2')
        self.assertEqual([entry['name'] for entry in kill_icon_schemes.scheme_entries(visual)],
                         ['我的方案', '连杀2'])
        with self.assertRaises(ValueError):
            kill_icon_schemes.activate(visual, 'missing')
        self.assertEqual(visual['kill_icon_custom_id'], new_id)


class KillIconSchemeDialogTests(unittest.TestCase):
    def setUp(self):
        self.parent = QWidget()
        self.parent.resize(900, 900)
        self.addCleanup(self.parent.deleteLater)

    def dialog(self, visual=None, provider=None, screen_preview=None):
        config = Config(visual)
        dialog = KillIconDialog(config, self.parent, reference_provider=provider,
                                screen_preview=screen_preview)
        self.addCleanup(dialog.deleteLater)
        self.config = config
        return dialog

    def test_custom_scheme_hides_builtin_picker_but_keeps_asset_actions(self):
        dialog = self.dialog({'kill_icon_path': 'icon.png'})
        self.assertTrue(dialog.select_btn.isVisibleTo(dialog))
        self.assertTrue(dialog.preview_btn.isVisibleTo(dialog))
        self.assertFalse(dialog.builtin_btn.isVisibleTo(dialog))
        self.assertTrue(dialog.rename_scheme_btn.isEnabled())
        self.assertEqual([dialog.scheme_combo.itemText(index)
                          for index in range(dialog.scheme_combo.count())],
                         ['我的方案', '内置连杀风格'])

    def test_builtin_scheme_hides_asset_actions_and_cannot_be_renamed(self):
        dialog = self.dialog({'kill_icon_scheme': 'builtin',
                              'kill_icon_builtin': {'icon_id': 'icon1', 'settings': {}}})
        dialog.scheme_combo.setCurrentIndex(dialog.scheme_combo.count()-1)
        self.assertEqual(self.config.get('visual')['kill_icon_scheme'], 'builtin')
        self.assertFalse(dialog.select_btn.isVisibleTo(dialog))
        self.assertFalse(dialog.preview_btn.isVisibleTo(dialog))
        self.assertTrue(dialog.builtin_btn.isVisibleTo(dialog))
        self.assertFalse(dialog.rename_scheme_btn.isEnabled())
        dialog.scheme_combo.setCurrentIndex(0)
        self.assertEqual(self.config.get('visual')['kill_icon_scheme'], 'custom')
        self.assertTrue(dialog.select_btn.isVisibleTo(dialog))
        self.assertFalse(dialog.builtin_btn.isVisibleTo(dialog))

    def test_new_scheme_starts_blank_and_switching_back_restores_previous_settings(self):
        dialog = self.dialog({'kill_icon_path': 'a.png', 'kill_icon_width': 260,
                              'kill_icon_height': 240})
        first = dialog.visual_config['kill_icon_custom_id']
        new_id = dialog._add_scheme('新方案')
        self.assertNotEqual(new_id, first)
        self.assertEqual(dialog.scheme_combo.currentText(), '新方案')
        self.assertEqual(dialog.visual_config['kill_icon_path'], '')
        self.assertEqual((dialog.width_slider.value(), dialog.height_slider.value()), (120, 120))
        self.assertEqual(dialog._rename_scheme('改名'), '改名')
        self.assertEqual(dialog.scheme_combo.currentText(), '改名')

        dialog.scheme_combo.setCurrentIndex(0)
        self.assertEqual(dialog.visual_config['kill_icon_path'], 'a.png')
        self.assertEqual((dialog.width_slider.value(), dialog.height_slider.value()), (260, 240))
        names = [dialog.scheme_combo.itemText(index) for index in range(dialog.scheme_combo.count())]
        self.assertEqual(names, ['我的方案', '改名', '内置连杀风格'])

    def test_position_preview_follows_controls_resolutions_and_dpi(self):
        dialog = self.dialog(
            {'kill_icon_width': 120, 'kill_icon_height': 120},
            provider=lambda: (1707, 960, 1.5, 2560, 1440, '当前游戏'))
        self.assertEqual(dialog.position_preview.reference, (1707, 960))
        self.assertEqual(dialog.position_preview.icon_size, (120, 120))

        dialog.width_slider.setValue(200)
        dialog.height_slider.setValue(180)
        dialog.x_spin.setValue(-30)
        dialog.y_spin.setValue(40)
        self.assertEqual(dialog.position_preview.icon_size, (200, 180))
        self.assertEqual(dialog.position_preview.offsets, (-30, 40))
        self.assertEqual(self.config.get('visual')['kill_icon_width'], 200)
        self.assertEqual(self.config.get('visual')['kill_icon_offset_x'], -30)
        self.assertIn('画面坐标 x=723, y=720', dialog.position_preview.caption)

        dialog.preview_resolution.setCurrentIndex(
            dialog.preview_resolution.findText('800 × 600'))
        self.assertEqual(dialog.position_preview.reference, (533, 400))
        self.assertIn('800 × 600', dialog.position_preview.caption)
        self.assertIn('物理 800 × 600', dialog.position_preview.caption)
        self.assertIn('画面坐标 x=136, y=160', dialog.position_preview.caption)

        dialog.preview_resolution.setCurrentIndex(
            dialog.preview_resolution.findText('当前游戏 / 屏幕'))
        self.assertEqual(dialog.position_preview.reference, (1707, 960))

    def test_vertical_offset_changes_the_caption_coordinates(self):
        dialog = self.dialog(
            {'kill_icon_width': 120, 'kill_icon_height': 120},
            provider=lambda: (1920, 1080, 1.0, 1920, 1080, '当前游戏'))
        dialog.y_spin.setValue(-40)
        self.assertIn('y=820', dialog.position_preview.caption)
        dialog.y_spin.setValue(-140)
        self.assertIn('y=720', dialog.position_preview.caption)
        self.assertEqual(dialog.position_preview.offsets, (0, -140))

    def test_custom_scheme_snapshots_size_and_position_edits(self):
        dialog = self.dialog({'kill_icon_width': 120, 'kill_icon_height': 120})
        dialog.scheme_combo.setCurrentIndex(0)  # no-op, ensures the combo path is stable
        dialog.width_slider.setValue(210)
        dialog.y_spin.setValue(-40)
        entry = dialog.visual_config['kill_icon_custom_schemes'][0]
        self.assertEqual(entry['settings']['kill_icon_width'], 210)
        self.assertEqual(entry['settings']['kill_icon_offset_y'], -40)

    def test_static_icon_is_drawn_in_the_position_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'icon.png'
            image = QImage(4, 4, QImage.Format_ARGB32)
            image.fill(0xFF3366FF)
            self.assertTrue(image.save(str(path)))
            dialog = self.dialog({'kill_icon_path': str(path)})
            self.assertIsNotNone(dialog.position_preview.pixmap)
            self.assertFalse(dialog.position_preview.pixmap.isNull())
            invalid = self.dialog({'kill_icon_path': str(Path(folder)/'missing.png')})
            self.assertIsNone(invalid.position_preview.pixmap)

    def test_screen_preview_tracks_every_adjustment_and_hides_with_the_dialog(self):
        class RecordingPreview:
            def __init__(self):
                self.calls = []
                self.hidden = 0
            def show_state(self, size, offsets, pixmap=None):
                self.calls.append((tuple(size), tuple(offsets)))
            def hide(self):
                self.hidden += 1
        preview = RecordingPreview()
        dialog = self.dialog({'kill_icon_width': 120, 'kill_icon_height': 120},
                             screen_preview=preview)
        self.parent.show()
        dialog.show()
        APP.processEvents()
        self.assertTrue(preview.calls)
        dialog.width_slider.setValue(210)
        dialog.y_spin.setValue(-40)
        self.assertEqual(preview.calls[-1], ((210, 120), (0, -40)))
        dialog.hide()
        APP.processEvents()
        self.assertGreaterEqual(preview.hidden, 1)

    def test_animated_preview_scrolls_into_view_on_short_windows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'icon.png'
            image = QImage(16, 16, QImage.Format_ARGB32)
            image.fill(0xFF3366FF)
            self.assertTrue(image.save(str(path)))
            self.parent.resize(900, 620)
            dialog = self.dialog({'kill_icon_path': str(path)})
            dialog.show()
            dialog._preview_icon()
            end = time.monotonic() + 0.2
            while time.monotonic() < end:
                APP.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                time.sleep(0.005)
            viewport = dialog.contents_scroll.viewport()
            centre = dialog.preview_label.mapTo(viewport, dialog.preview_label.rect().center())
            self.assertTrue(viewport.rect().contains(centre),
                            'the fade preview must be scrolled into view')
            dialog.close()

    def test_low_resolution_letterbox_keeps_the_icon_inside_the_screen(self):
        for width, height in ((800, 600), (1024, 768), (1280, 720),
                              (1920, 1080), (2560, 1440), (3840, 2160)):
            with self.subTest(reference=(width, height)):
                screen, icon = kill_icon_config.kill_icon_preview_layout(
                    width, height, 300, 170, 320, 320, 0, 0)
                sx, sy, sw, sh = screen
                ix, iy, iw, ih = icon
                self.assertGreaterEqual(ix, sx)
                self.assertLessEqual(ix+iw, sx+sw)
                self.assertGreaterEqual(iy, sy)
                self.assertLessEqual(iy+ih, sy+sh)
                self.assertGreater(iw, 0)
                self.assertGreater(ih, 0)


class KillIconScreenPreviewTests(unittest.TestCase):
    def test_preview_is_placed_on_the_game_client_with_physical_pixels(self):
        calls = []
        class Tracker:
            hwnd = 42
            def client_geometry(self, hwnd):
                return (10, 20, 1600, 900)
            def place_overlay(self, hwnd, geometry):
                calls.append((hwnd, geometry))
                return True
        class Handler:
            game_window = Tracker()
        class Window:
            visual_handler = Handler()
            def window(self):
                return self
            def screen(self):
                return QGuiApplication.primaryScreen()
        preview = KillIconScreenPreview(Window())
        self.addCleanup(preview.deleteLater)
        preview.show_state((160, 120), (-12, 34), None)
        self.assertEqual(calls[-1], (int(preview.winId()), (10, 20, 1600, 900)))
        preview.close()

    def test_preview_falls_back_to_the_settings_screen(self):
        window = SimpleNamespace(visual_handler=None)
        window.window = lambda: window
        window.screen = lambda: QGuiApplication.primaryScreen()
        preview = KillIconScreenPreview(window)
        self.addCleanup(preview.deleteLater)
        preview.show_state((120, 120), (0, 0), None)
        self.assertEqual(preview.geometry(), QGuiApplication.primaryScreen().geometry())
        preview.close()

    def test_icon_is_painted_at_the_live_geometry(self):
        preview = KillIconScreenPreview(None)
        self.addCleanup(preview.deleteLater)
        preview.resize(400, 300)
        preview._icon_size = (120, 120)
        preview._offsets = (-20, 30)
        artwork=QPixmap(16,16);artwork.fill(Qt.red)
        preview._pixmap=artwork
        image = QImage(400, 300, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        preview.render(painter, QPoint(0, 0))
        painter.end()
        x, y, w, h = kill_icon_config.kill_icon_geometry(400, 300, 120, 120, -20, 30)
        self.assertGreater(image.pixelColor(x + w//2, y + h//2).alpha(), 0)
        self.assertEqual(image.pixelColor(2, 2).alpha(), 0)


if __name__ == '__main__':
    unittest.main()
