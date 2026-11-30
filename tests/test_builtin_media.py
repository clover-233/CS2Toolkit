import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget, QDialog

APP = QApplication.instance() or QApplication([])


class BuiltinMediaTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.builtin_media'), 'Built-in media library is missing')
        self.api = importlib.import_module('app.logic.builtin_media')
        directory = tempfile.TemporaryDirectory(prefix='media-'); self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'icons').mkdir(); (self.root / 'audio').mkdir()
        self.icon = self.root / 'icons/crossfire__kill.png'
        image = QImage(8, 8, QImage.Format_ARGB32); image.fill(Qt.red); image.save(str(self.icon))
        self.audio = self.root / 'audio/apex__kill.wav'; self.audio.write_bytes(b'fixture')
        self.items = [dict(id='icon1', kind='icon', style='crossfire', name='普通击杀', file='icons/crossfire__kill.png'),
                      dict(id='audio1', kind='audio', style='apex', name='击杀', file='audio/apex__kill.wav')]
        self.write_catalog()

    def write_catalog(self):
        (self.root / 'catalog.json').write_text(json.dumps({'version': 1, 'items': self.items}), encoding='utf-8')

    def test_catalog_filters_kind_and_rejects_paths_outside_library(self):
        self.assertEqual(len(self.api.catalog_entries('icon', self.root)), 1)
        self.assertEqual(self.api.media_path(self.items[0], self.root), self.icon)
        for bad in ('../outside.png', 'C:/outside.png', 'icons/../../outside.png', 'icons\\..\\outside.png'):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.api.media_path(dict(self.items[0], file=bad), self.root)

    def test_picker_filters_style_and_audio_never_autoplays_on_open(self):
        from app.ui.builtin_media_dialog import BuiltinMediaDialog
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = BuiltinMediaDialog('audio', parent, library_root=self.root); self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.media_list.count(), 1)
        self.assertIsNone(dialog.audio_player)
        dialog.search_input.setText('does not exist'); self.assertEqual(dialog.media_list.count(), 0)
        dialog.search_input.clear(); dialog.media_list.setCurrentRow(0)
        dialog.yesButton.click()
        self.assertEqual(dialog.selected_path, str(self.audio))
        dialog.close()

    def test_kill_settings_choose_basic_and_advanced_assets_without_changing_size(self):
        from app.ui.pages.visual_page import KillIconDialog
        from app.logic.config_manager import ConfigManager
        config = ConfigManager.__new__(ConfigManager)
        config.config = {'visual': {'kill_icon_width': 321, 'kill_icon_height': 316}}
        config.presets_file = str(self.root / 'config.json')
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = KillIconDialog(config, parent); self.addCleanup(dialog.deleteLater)
        selected = Mock(selected_path=str(self.icon), selected_entry=self.items[0]); selected.exec.return_value = QDialog.Accepted
        with patch('app.ui.pages.visual_page.BuiltinMediaDialog', return_value=selected), \
                patch('app.logic.builtin_media.library_root', return_value=self.root):
            dialog._choose_builtin_icon(); dialog._choose_builtin_icon(2)
            from app.logic.kill_effect_presets import effective_kill_settings
            active = effective_kill_settings(config.get('visual'))
            self.assertEqual(active['kill_icon_path'], str(self.icon))
            self.assertEqual(active['kill_icons_1_5'][2]['path'], str(self.icon))
        self.assertNotIn('kill_icon_path', config.get('visual'))
        self.assertEqual(config.get('visual')['kill_icon_width'], 321)
        selected.exec.return_value = QDialog.Rejected; selected.selected_path = 'ignored.png'
        with patch('app.ui.pages.visual_page.BuiltinMediaDialog', return_value=selected):
            dialog._choose_builtin_icon()
        self.assertNotIn('kill_icon_path', config.get('visual'))
        dialog.close()

    def test_sound_event_basic_and_advanced_slots_can_choose_existing_media(self):
        from app.ui.event_dialog import AddEventDialog
        parent = QWidget(); self.addCleanup(parent.deleteLater)
        dialog = AddEventDialog(parent); self.addCleanup(dialog.deleteLater)
        selected = Mock(selected_path=str(self.audio)); selected.exec.return_value = QDialog.Accepted
        with patch('app.ui.event_dialog.BuiltinMediaDialog', return_value=selected):
            dialog._choose_builtin_sound(); dialog._choose_builtin_sound(3)
        self.assertEqual(dialog.sound_path, str(self.audio))
        self.assertEqual(dialog.advanced_inputs[3]['path'], str(self.audio))
        dialog.close()

    def test_custom_file_selected_from_extra_builtin_slot_extends_custom_without_losing_old_slots(self):
        from app.ui.pages.visual_page import KillIconDialog
        from app.logic.config_manager import ConfigManager
        config=ConfigManager.__new__(ConfigManager);config.presets_file=str(self.root/'config.json')
        config.config={'visual':{'kill_icons_1_5':[{'path':'kept.png'}]+[{} for _ in range(4)],
          'kill_icon_scheme':'builtin','kill_icon_builtin':{'advanced':True,'icon_id':'icon1','icons_1_5':['icon1']*10}}}
        parent=QWidget();self.addCleanup(parent.deleteLater)
        with patch('app.logic.builtin_media.library_root',return_value=self.root):
            dialog=KillIconDialog(config,parent);self.addCleanup(dialog.deleteLater)
            dialog._apply_icon(str(self.icon),9)
        self.assertEqual(config.get('visual')['kill_icons_1_5'][0]['path'],'kept.png')
        self.assertEqual(config.get('visual')['kill_icons_1_5'][9]['path'],str(self.icon))
        self.assertEqual(config.get('visual')['kill_icon_scheme'],'custom')
        dialog.close()


if __name__ == '__main__': unittest.main()
