import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import Qt, QMimeData, QUrl, QPoint, QPointF
from PySide6.QtGui import QImage, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import PushButton, ComboBox

from app.logic.config_manager import ConfigManager
from app.ui.flash_image_manager import FlashImageManagerDialog
from app.ui.pages.visual_page import VisualConfigDialog

APP = QApplication.instance() or QApplication([])


class FlashManagerDropTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root/'pictures'
        self.folder.mkdir()
        self.paths = []
        for name in ('a.png', 'b.png'):
            path = self.folder/name
            image = QImage(6, 6, QImage.Format_ARGB32)
            image.fill(0x80FF0000); image.save(str(path))
            self.paths.append(path)
        (self.folder/'not-image.txt').write_text('ignore me')
        self.manager = ConfigManager.__new__(ConfigManager)
        self.manager.work_dir = str(self.root)
        self.manager.presets_file = str(self.root/'preconfig.json')
        self.manager.config = {'visual': {'flash_freeze_background_enabled': True}}
        self.parent = QWidget()
        self.addCleanup(self.parent.deleteLater)
        self.dialog = FlashImageManagerDialog(self.manager, self.parent)
        self.addCleanup(self.dialog.deleteLater)

    def drop(self, target, paths):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        enter = QDragEnterEvent(QPoint(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(target, enter)
        event = QDropEvent(QPointF(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(target, event)
        return enter.isAccepted(), event.isAccepted()

    def test_explorer_drop_adds_multiple_images_and_cancel_writes_nothing(self):
        accepted = self.drop(self.dialog.image_list.viewport(), self.paths)
        self.assertEqual(accepted, (True, True))
        self.assertEqual(self.dialog.image_list.count(), 2)
        self.dialog.reject()
        self.assertNotIn('flash_presets', self.manager.config['visual'])
        self.assertFalse((self.root/'flash_images').exists())

    def test_folder_drop_filters_invalid_files_and_duplicate_paths(self):
        nested = self.folder/'nested'
        nested.mkdir()
        (nested/'ignore.png').write_bytes(self.paths[0].read_bytes())
        self.assertEqual(self.drop(self.dialog.image_list.viewport(), [self.folder, self.paths[0]]), (True, True))
        images = self.dialog._get_current_preset()['images']
        self.assertEqual([Path(x['path']).name for x in images], ['a.png', 'b.png'])
        self.dialog.accept()
        stored = self.manager.config['visual']['flash_presets'][0]['images']
        self.assertEqual(len(stored), 2)
        self.assertTrue(all(Path(x['path']).parent == self.root/'flash_images' for x in stored))

    def test_drop_on_dialog_body_and_reorder_preserve_image_identity(self):
        self.assertEqual(self.drop(self.dialog, self.paths), (True, True))
        model = self.dialog.image_list.model()
        # The widget must retain InternalMove support after enabling file drops.
        from PySide6.QtWidgets import QAbstractItemView
        self.assertEqual(self.dialog.image_list.dragDropMode(), QAbstractItemView.InternalMove)
        self.assertTrue(model.moveRow(model.index(-1, -1), 0, model.index(-1, -1), 2))
        self.assertEqual([Path(x['path']).name for x in self.dialog._get_current_preset()['images']], ['b.png', 'a.png'])

    def test_flash_settings_have_one_image_entry_and_keep_background_audio_controls(self):
        self.manager.config['visual']['flash_path'] = str(self.paths[0])
        dialog = VisualConfigDialog(self.manager, 'flash', self.parent)
        self.addCleanup(dialog.deleteLater)
        labels = [w.text() for w in dialog.findChildren(PushButton)]
        self.assertIn('管理闪光图片集', labels)
        self.assertNotIn('选择图片', labels)
        self.assertNotIn('选择文件夹', labels)
        self.assertFalse(dialog.findChildren(ComboBox) and hasattr(dialog, 'scale_combo'))
        self.assertTrue(dialog.flash_background_switch.isChecked())
        self.assertTrue(hasattr(dialog, 'flash_audio_switch'))
        self.assertEqual(self.manager.config['visual']['flash_path'], str(self.paths[0]))

    def test_local_drop_forces_copy_and_remote_urls_are_rejected(self):
        target = self.dialog.image_list.viewport()
        mime = QMimeData(); mime.setUrls([QUrl.fromLocalFile(str(self.paths[0]))])
        actions = Qt.CopyAction | Qt.MoveAction
        enter = QDragEnterEvent(QPoint(20, 20), actions, mime, Qt.LeftButton, Qt.ShiftModifier)
        QApplication.sendEvent(target, enter)
        self.assertEqual(enter.dropAction(), Qt.CopyAction)
        event = QDropEvent(QPointF(20, 20), actions, mime, Qt.LeftButton, Qt.ShiftModifier)
        QApplication.sendEvent(target, event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(event.dropAction(), Qt.CopyAction)
        self.assertTrue(self.paths[0].exists())
        remote = QMimeData(); remote.setUrls([QUrl('https://example.com/image.png')])
        enter = QDragEnterEvent(QPoint(20, 20), actions, remote, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(target, enter)
        self.assertFalse(enter.isAccepted())
        self.assertEqual(self.dialog.image_list.count(), 1)
        move_only = QDragEnterEvent(QPoint(20, 20), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(target, move_only)
        self.assertFalse(move_only.isAccepted())

    def test_reopening_skips_same_original_but_allows_different_content_with_same_name(self):
        self.dialog.add_images([str(self.paths[0])])
        self.dialog.accept()
        dialog = FlashImageManagerDialog(self.manager, self.parent)
        self.addCleanup(dialog.deleteLater)
        dialog.add_images([str(self.paths[0])])
        self.assertEqual(dialog.image_list.count(), 1)
        other = self.root/'other'; other.mkdir()
        different = QImage(6, 6, QImage.Format_ARGB32); different.fill(0xFF0000FF)
        different.save(str(other/'a.png'))
        dialog.add_images([str(other/'a.png')])
        self.assertEqual(dialog.image_list.count(), 2)

    def test_manager_migrates_active_legacy_image_even_with_retained_collections(self):
        self.manager.config['visual'].update(flash_path=str(self.paths[1]), flash_presets=[{
            'id': 'old', 'name': '已保存', 'images': [{'id': 'a', 'path': str(self.paths[0])}]}])
        dialog = FlashImageManagerDialog(self.manager, self.parent)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(Path(dialog._get_current_preset()['images'][0]['path']), self.paths[1])
        self.assertEqual(len(dialog.presets), 2)
        dialog.reject()
        self.assertFalse(self.manager.config['visual'].get('flash_preset_id'))


if __name__ == '__main__':
    unittest.main()
