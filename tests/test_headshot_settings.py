import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import unittest
from PySide6.QtWidgets import QApplication,QWidget
from PySide6.QtGui import QImage

APP=QApplication.instance() or QApplication([])


class Config:
    def __init__(self):self.data={'visual':{'kill_icon_path':'ordinary.png'}}
    def get(self,key,default=None):return self.data.get(key,default)
    def set(self,key,value):self.data[key]=copy.deepcopy(value)


class HeadshotSettingsTests(unittest.TestCase):
    def test_cf_keeps_streak_art_for_headshots_and_other_styles_keep_headshot_art(self):
        from app.logic import builtin_media
        from app.logic.kill_effect_presets import effective_kill_settings,select_builtin_icon
        from app.logic.kill_feedback import select_kill_icon
        from app.logic.builtin_effects import render_effect
        config=Config();config.data['visual']['kill_icon_headshot_path']='private.gif'
        select_builtin_icon(config,builtin_media.find_entry('icon','preset:crossfire'))
        active=effective_kill_settings(config.get('visual'))
        for count in (1,2,3,4,5,6,9):
            ordinary=select_kill_icon(active,count,False)
            self.assertIn(f'badge_multi{min(count,6)}__native.killfx',ordinary)
            self.assertEqual(select_kill_icon(active,count,True),ordinary)
            effect=render_effect(ordinary,(64,64))
            rgba=effect.frames[len(effect.frames)//2].convertToFormat(QImage.Format_RGBA8888)
            self.assertGreater(max(bytes(rgba.constBits())[3::4]),0)

    def test_builtin_headshot_series_does_not_inherit_private_custom_media(self):
        from app.logic import builtin_media
        from app.logic.kill_effect_presets import effective_kill_settings,select_builtin_icon
        config=Config();config.data['visual']['kill_icon_headshot_path']='private.gif'
        select_builtin_icon(config,builtin_media.find_entry('icon','preset:deltaforce'))
        active=effective_kill_settings(config.get('visual'))
        self.assertIn('headshot__native.killfx',active.get('kill_icon_headshot_path',''))
        self.assertEqual(config.get('visual')['kill_icon_headshot_path'],'private.gif')
        self.assertTrue(active.get('kill_icon_headshot_series'))

    def test_cf_slot_does_not_fall_back_to_another_styles_global_headshot(self):
        from app.logic import builtin_media
        from app.logic.kill_effect_presets import effective_kill_settings,select_builtin_icon
        from app.logic.kill_feedback import select_kill_icon
        config=Config();select_builtin_icon(config,builtin_media.find_entry('icon','preset:deltaforce'))
        visual=config.get('visual');visual['kill_icon_builtin'].update(advanced=True,icons_1_5=['preset:crossfire'])
        active=effective_kill_settings(visual)
        self.assertEqual(select_kill_icon(active,1,True),select_kill_icon(active,1,False))
        self.assertIn('badge_multi1',select_kill_icon(active,1,True))

    def test_global_and_per_streak_headshot_controls_preserve_normal_assets_and_named_schemes(self):
        from app.ui.pages.visual_page import KillIconDialog
        from app.logic import kill_icon_schemes
        config=Config();parent=QWidget();self.addCleanup(parent.deleteLater)
        dialog=KillIconDialog(config,parent);self.addCleanup(dialog.deleteLater)
        self.assertTrue(hasattr(dialog,'_apply_headshot'), 'Headshot media controls are missing')
        self.assertTrue(hasattr(dialog,'global_headshot_label'))
        self.assertEqual(len(dialog.headshot_labels),5)
        dialog._apply_headshot('global.gif')
        dialog._apply_headshot('second.gif',1)
        visual=config.get('visual')
        self.assertEqual(visual['kill_icon_path'],'ordinary.png')
        self.assertEqual(visual['kill_icon_headshot_path'],'global.gif')
        self.assertEqual(visual['kill_icons_1_5'][1]['headshot_path'],'second.gif')
        original=visual['kill_icon_custom_id']
        second=dialog._add_scheme('另一套')
        self.assertNotEqual(original,second)
        self.assertFalse(config.get('visual').get('kill_icon_headshot_path'))
        kill_icon_schemes.activate(dialog.visual_config,original)
        config.set('visual',dialog.visual_config);dialog._refresh_scheme_controls()
        self.assertEqual(config.get('visual')['kill_icon_headshot_path'],'global.gif')
        self.assertEqual(config.get('visual')['kill_icons_1_5'][1]['headshot_path'],'second.gif')
        dialog.close()


if __name__=='__main__':unittest.main()
