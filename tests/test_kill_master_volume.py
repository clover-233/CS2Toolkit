import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.ui.components import EventConfigWidget
from app.ui.event_dialog import AddEventDialog
from app.ui.integrated_sound_page import IntegratedSoundPage

APP = QApplication.instance() or QApplication([])


class KillMasterVolumeTests(unittest.TestCase):
    def setUp(self):
        self.rule = dict(event="kill", volume=50, is_advanced=True, sound="",
                         sounds_1_5=[dict(path=__file__, volume=v) for v in (80, 40, 60, 70, 90)])
        self.changed = Mock()
        self.row = EventConfigWidget(on_change=self.changed)
        self.addCleanup(self.row.deleteLater)
        self.row.set_config(self.rule)

    def test_old_rule_keeps_levels_and_mouse_drag_saves(self):
        self.row.resize(920, 50)
        self.row.show()
        APP.processEvents()
        slider = self.row.volume_slider
        self.assertTrue(slider.isEnabled())
        self.assertEqual(slider.value(), 100)
        self.changed.assert_not_called()
        start = QPoint(slider.width()-10, slider.height()//2)
        QTest.mousePress(slider, Qt.LeftButton, pos=start)
        QTest.mouseMove(slider, slider.rect().center())
        QTest.mouseRelease(slider, Qt.LeftButton, pos=slider.rect().center())
        self.assertTrue(40 <= slider.value() <= 60)
        self.assertTrue(self.changed.called)
        saved = self.row.get_config()
        self.assertEqual(saved['sounds_1_5'], self.rule['sounds_1_5'])
        self.assertEqual(saved['master_volume'], slider.value())
        self.row.set_config(self.rule)
        self.row.set_config(saved)
        self.assertEqual(slider.value(), saved['master_volume'])

    def test_preview_and_playback_apply_same_gain_once(self):
        page = SimpleNamespace(config_manager=None, sound_player=Mock())
        with patch.object(self.row, '_play_test_sound') as preview:
            for master in (100, 50, 0, 25):
                self.row.volume_slider.setValue(master)
                self.row._handle_test()
                preview.assert_called_with(__file__, master * 0.8)
                for event in ('kill', 'headshot', 'weapon_kill'):
                    page._runtime_events = [dict(self.row.get_config(), event=event, weapon='weapon_ak47')]
                    for count, level in ((1,80), (2,40), (12,90)):
                        self.assertTrue(IntegratedSoundPage._play_kill_sound(page, event, 'weapon_ak47', count))
                        page.sound_player.play_sound.assert_called_with(__file__, level*master/100, channel='kill')

    def test_dialog_roundtrip_and_switch_back_to_simple(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        dialog = AddEventDialog(parent)
        self.addCleanup(dialog.deleteLater)
        self.row.volume_slider.setValue(23)
        dialog.set_config(self.row.get_config())
        self.assertEqual(dialog.get_config()['master_volume'], 23)
        dialog.master_slider.setValue(0)
        self.row.set_config(dialog.get_config())
        self.assertEqual(self.row.volume_slider.value(), 0)
        self.assertEqual(self.row.get_config()['master_volume'], 0)
        self.assertEqual(self.row.get_config()['sounds_1_5'], self.rule['sounds_1_5'])
        dialog.advanced_checkbox.setChecked(False)
        self.row.set_config(dialog.get_config())
        self.assertEqual(self.row.volume_slider.value(), 50)
        self.assertNotIn('master_volume', self.row.get_config())
