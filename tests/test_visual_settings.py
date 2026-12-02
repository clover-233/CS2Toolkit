import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget, QLabel
from qfluentwidgets import PushSettingCard

from app.ui.pages.visual_page import CompatibilityDialog, VisualPage, VisualSettingCard


APP = QApplication.instance() or QApplication([])


class ConfigFixture:
    def __init__(self):
        self.values = {
            'visual': {},
            'launch_borderless': False,
            'launch_use_vulkan': True,
        }

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class VisualSettingsTests(unittest.TestCase):
    def setUp(self):
        self.config = ConfigFixture()
        self.parent = QWidget()
        self.page = VisualPage(self.config, self.parent)

    def tearDown(self):
        self.page.status_timer.stop()
        self.parent.close()

    def test_flash_preview_is_next_to_settings_and_kill_icons_follow_flash(self):
        self.assertEqual(self.page.flash_card.preview_btn.text(), '预览闪光')
        card_layout = self.page.flash_card.hBoxLayout
        self.assertLess(card_layout.indexOf(self.page.flash_card.preview_btn),
                        card_layout.indexOf(self.page.flash_card.setting_btn))
        cards = [child for child in self.page.practical_group.children()
                 if isinstance(child, (VisualSettingCard, PushSettingCard))]
        self.assertEqual(cards, [self.page.flash_card, self.page.kill_icon_card,
                                 self.page.compatibility_card])
        self.assertFalse(hasattr(self.page, 'flash_test_card'))

    def test_compatibility_modal_replaces_vulkan_with_gamebar_tutorial(self):
        dialog = CompatibilityDialog(self.config, self.parent)
        self.assertFalse(dialog.borderless_switch.isChecked())
        self.assertFalse(hasattr(dialog,'vulkan_switch'))
        self.assertFalse(dialog.gamebar_switch.isChecked())
        text='\n'.join(label.text() for label in dialog.findChildren(QLabel))
        for word in ('Win+G','CS2 工具箱 · 击杀图标','图钉','鼠标穿透'):
            self.assertIn(word,text)

        dialog.borderless_switch.setChecked(True)
        dialog.gamebar_switch.setChecked(True)

        self.assertTrue(self.config.values['launch_borderless'])
        self.assertTrue(self.config.values['visual']['gamebar_enabled'])
        with patch('app.ui.pages.visual_page.QDesktopServices.openUrl',return_value=True) as opened:
            dialog.open_gamebar_btn.click()
            self.assertEqual(opened.call_args.args[0].scheme(),'ms-gamebar')
        dialog.close()


if __name__ == '__main__':
    unittest.main()
