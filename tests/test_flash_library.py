import importlib.util
import json
import os
from pathlib import Path
import random
import tempfile
import unittest
import zipfile

from app.logic.config_manager import ConfigManager


class FlashLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.images = []
        for index, name in enumerate(('a.png', 'b.png', 'c.png')):
            path = self.root / name
            path.write_bytes(name.encode())
            self.images.append({'id': name, 'path': str(path), 'enabled': True, 'order': index})

    def playlist(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.flash_library'), 'Flash library is not implemented')
        from app.logic.flash_library import FlashPlaylist
        return FlashPlaylist(random.Random(7))

    def test_sequential_preview_and_unchanged_config_do_not_skip_images(self):
        player = self.playlist()
        player.configure(self.images, 'sequential', 'set1')
        self.assertEqual(player.current(), self.images[0]['path'])
        self.assertEqual(player.current(), self.images[0]['path'])
        player.advance()
        player.configure(self.images, 'sequential', 'set1')
        self.assertEqual(player.current(), self.images[1]['path'])
        player.advance(); player.advance()
        self.assertEqual(player.current(), self.images[0]['path'])

    def test_disabled_missing_and_reordered_images_are_respected(self):
        player = self.playlist()
        self.images[0]['enabled'] = False
        self.images[2]['order'] = -1
        self.images.append({'path': str(self.root/'missing.png')})
        player.configure(self.images, 'sequential', 'set1')
        self.assertEqual(player.current(), self.images[2]['path'])
        player.advance()
        self.assertEqual(player.current(), self.images[1]['path'])
        player.configure([], 'fixed', 'empty')
        self.assertEqual(player.current(), '')

    def test_fixed_uses_first_enabled_and_random_avoids_repeat(self):
        player = self.playlist()
        player.configure(self.images, 'fixed', 'set1')
        for _ in range(4):
            self.assertEqual(player.current(), self.images[0]['path'])
            player.advance()
        player.configure(self.images, 'random', 'set1')
        selected = []
        for _ in range(12):
            selected.append(player.current()); player.advance()
        self.assertGreater(len(set(selected)), 1)
        self.assertTrue(all(a != b for a, b in zip(selected, selected[1:])))

    def test_flash_profile_round_trip_includes_collection_media(self):
        manager = ConfigManager.__new__(ConfigManager)
        manager.work_dir = str(self.root)
        manager.presets_file = str(self.root/'preconfig.json')
        manager.config = {'visual': {'flash_preset_id': 'set1', 'flash_presets': [
            {'id': 'set1', 'name': 'test', 'images': self.images, 'play_mode': 'sequential'}]}}
        archive = self.root/'profile.zip'
        ok, msg = manager.export_config(str(archive), 'test', selections={'visual_flash': True})
        self.assertTrue(ok, msg)
        with zipfile.ZipFile(archive) as z:
            data = json.loads(z.read('config.json'))
            entries = data['visual']['flash_presets'][0]['images']
            self.assertTrue(all(x['path'] in z.namelist() for x in entries))
        manager.config = {'visual': {'kill_icon_width': 444}}
        ok, msg = manager.import_config(str(archive), {'visual_flash': True})
        self.assertTrue(ok, msg)
        restored = manager.config['visual']['flash_presets'][0]['images']
        self.assertEqual([Path(x['path']).read_bytes() for x in restored], [b'a.png', b'b.png', b'c.png'])
        self.assertEqual(manager.config['visual']['kill_icon_width'], 444)

    def test_manager_cancel_keeps_legacy_path_and_commit_copies_assets(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from PySide6.QtGui import QImage
        self.assertIsNotNone(importlib.util.find_spec('app.ui.flash_image_manager'), 'Manager is not implemented')
        from app.ui.flash_image_manager import FlashImageManagerDialog
        app = QApplication.instance() or QApplication([])
        image = QImage(4, 4, QImage.Format_ARGB32)
        image.fill(0x80FF0000)
        source = self.root/'alpha.png'
        image.save(str(source))
        manager = ConfigManager.__new__(ConfigManager)
        manager.work_dir = str(self.root)
        manager.presets_file = str(self.root/'preconfig.json')
        manager.config = {'visual': {'flash_path': str(source), 'kill_icon_width': 444}}
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        dialog = FlashImageManagerDialog(manager, parent)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.preset_combo.currentData(), dialog.current_preset_id)
        dialog.play_mode_combo.setCurrentIndex(1)
        dialog.reject()
        self.assertNotIn('flash_presets', manager.config['visual'])
        dialog = FlashImageManagerDialog(manager, parent)
        self.addCleanup(dialog.deleteLater)
        dialog.play_mode_combo.setCurrentIndex(1)
        dialog.accept()
        stored = manager.config['visual']['flash_presets'][0]
        self.assertEqual(stored['play_mode'], 'sequential')
        copied = Path(stored['images'][0]['path'])
        self.assertEqual(copied.parent, self.root/'flash_images')
        self.assertEqual(copied.read_bytes(), source.read_bytes())
        self.assertEqual(manager.config['visual']['kill_icon_width'], 444)

    def test_center_and_tile_keep_frozen_background_under_alpha(self):
        from PySide6.QtGui import QImage, QColor
        from PySide6.QtCore import QSize
        from app.logic.flash_background import compose_flash_image
        artwork = QImage(2, 2, QImage.Format_ARGB32)
        artwork.fill(QColor(255, 0, 0, 128))
        background = QImage(6, 4, QImage.Format_ARGB32)
        background.fill(QColor(0, 0, 200))
        frame = compose_flash_image(artwork, background, QSize(6, 4), 'center')
        self.assertEqual(frame.pixelColor(0, 0), QColor(0, 0, 200))
        self.assertGreater(frame.pixelColor(2, 1).red(), 120)
        tiled = compose_flash_image(artwork, background, QSize(6, 4), 'tile')
        self.assertGreater(tiled.pixelColor(5, 3).red(), 120)

    def test_overlay_preloads_next_image_and_preview_preserves_sequence(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QImage, QColor
        from app.logic.visual_handler import OverlayWindow
        app = QApplication.instance() or QApplication([])
        for image, color in zip(self.images, ('red', 'green', 'blue')):
            raster = QImage(8, 8, QImage.Format_RGB32)
            raster.fill(QColor(color)); raster.save(image['path'])
        overlay = OverlayWindow()
        try:
            preset = {'id': 'set', 'images': self.images, 'play_mode': 'sequential'}
            overlay.set_flash_collection(preset)
            self.assertEqual(overlay._flash_display_pixmap.toImage().pixelColor(0, 0), QColor('red'))
            overlay.update_flash(1); overlay.update_flash(0)
            for _ in range(21):
                if overlay.fade_timer.isActive():
                    overlay._fade_out_step()
            overlay.set_flash_collection(preset)
            self.assertEqual(overlay._flash_display_pixmap.toImage().pixelColor(0, 0), QColor('green'))
            overlay.preview_flash(self.images[2]['path'], 'tile')
            self.assertEqual(overlay._flash_display_pixmap.toImage().pixelColor(0, 0), QColor('blue'))
            overlay._finish_flash_preview()
            self.assertEqual(overlay._flash_display_pixmap.toImage().pixelColor(0, 0), QColor('green'))
        finally:
            for name in ('geometry_timer', 'focus_timer', 'fade_timer', 'preview_timer'):
                getattr(overlay, name).stop()
            overlay.close()

    def test_import_legacy_flash_deactivates_old_collection_and_font_scale_stays_scoped(self):
        manager = ConfigManager.__new__(ConfigManager)
        manager.work_dir = str(self.root)
        manager.presets_file = str(self.root/'preconfig.json')
        manager.config = {'visual': {'flash_path': self.images[0]['path']}, 'font_ui_scale': 1.3}
        archive = self.root/'legacy.zip'
        ok, msg = manager.export_config(str(archive), 'legacy', selections={'visual_flash': True})
        self.assertTrue(ok, msg)
        with zipfile.ZipFile(archive) as z:
            self.assertNotIn('font_ui_scale', json.loads(z.read('config.json')))
        manager.config['visual'] = {'flash_preset_id': 'old', 'flash_presets': [{'id': 'old'}]}
        ok, msg = manager.import_config(str(archive), {'visual_flash': True})
        self.assertTrue(ok, msg)
        self.assertFalse(manager.config['visual'].get('flash_preset_id'))
        ok, msg = manager.export_config(str(archive), 'font', selections={'font': True})
        self.assertTrue(ok, msg)
        manager.config['font_ui_scale'] = 0.8
        ok, msg = manager.import_config(str(archive), {'font': True})
        self.assertTrue(ok, msg)
        self.assertEqual(manager.config['font_ui_scale'], 1.3)


if __name__ == '__main__':
    unittest.main()
