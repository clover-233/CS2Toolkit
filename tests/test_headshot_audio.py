import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from PySide6.QtWidgets import QApplication,QWidget
from tests.test_kill_feedback import packet

APP=QApplication.instance() or QApplication([])

class HeadshotAudioTests(unittest.TestCase):
    def test_event_editor_exposes_and_round_trips_global_headshot_sound(self):
        from app.ui.event_dialog import AddEventDialog
        from app.ui.components import REALTIME_EVENT_MAPPING
        parent=QWidget();parent.resize(900,800);dialog=AddEventDialog(parent)
        try:
            self.assertIn('headshot',REALTIME_EVENT_MAPPING.values())
            dialog.set_config({'event':'headshot','weapon':'全局事件','sound':'hs.wav','volume':65})
            config=dialog.get_config()
            self.assertEqual(config['event'],'headshot')
            self.assertEqual(config['weapon'],'全局事件')
            self.assertTrue(dialog.weapon_name_input.isHidden())
            self.assertFalse(dialog.advanced_checkbox.isHidden())
        finally:dialog.close();dialog.deleteLater();parent.deleteLater()

    def run_kills(self,has_clip=True):
        from app.ui.integrated_sound_page import IntegratedSoundPage
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        clip=Path(folder.name)/'hs.wav'
        if has_clip:clip.write_bytes(b'fixture')
        page=IntegratedSoundPage();page.config_manager=Mock(get=lambda key,default=None:default)
        page.sound_player=Mock();page._runtime_events=[{'event':'headshot','weapon':'全局事件',
            'sound':str(clip),'volume':65}]
        self.addCleanup(page.deleteLater);self.addCleanup(page.close);self.addCleanup(page._save_timer.stop)
        with patch('app.ui.integrated_sound_page.builtin_audio_override',return_value=('paired.wav',50)), \
             patch('app.ui.integrated_sound_page.builtin_audio_rate',return_value=1.):
            for value in (packet(),packet(),packet(1,1),packet(1,1)):
                page.process_game_state(value)
            calls=list(page.sound_player.play_sound.call_args_list)
            page.process_game_state(packet(2,1))
        return clip,calls,page.sound_player.play_sound.call_args_list

    def test_saved_event_row_keeps_headshot_type_and_hides_weapon_filter(self):
        from app.ui.components import EventConfigWidget
        widget=EventConfigWidget()
        try:
            widget.set_config({'event':'headshot','weapon':'全局事件','sound':'hs.wav','volume':65})
            saved=widget.get_config()
            self.assertEqual(saved['event'],'headshot')
            self.assertEqual(saved['weapon'],'全局事件')
            self.assertEqual(saved['sound'],'hs.wav')
            self.assertTrue(widget.weapon_name_input.isHidden())
        finally:widget.deleteLater()

    def test_headshot_custom_sound_replaces_paired_kill_once_and_normal_keeps_paired_sound(self):
        clip,first,all_calls=self.run_kills()
        self.assertEqual(len(first),1)
        self.assertEqual(first[0].args,(str(clip),65))
        self.assertEqual(first[0].kwargs,{'channel':'kill'})
        self.assertEqual(len(all_calls),2)
        self.assertEqual(all_calls[1].args,('paired.wav',50))

    def test_missing_headshot_clip_falls_back_to_existing_paired_kill_sound(self):
        _,first,_=self.run_kills(False)
        self.assertEqual(len(first),1)
        self.assertEqual(first[0].args,('paired.wav',50))

    def test_legacy_sound_pack_does_not_double_play_when_custom_headshot_owns_event(self):
        from app.logic.gsi_sound_handler import GSISoundHandler
        with tempfile.TemporaryDirectory() as folder:
            clip=Path(folder)/'hs.wav';clip.write_bytes(b'fixture')
            events=[{'event':'headshot','sound':str(clip),'volume':50}]
            config=Mock(get=lambda key,default=None: events if key=='gsi_events' else
                {'kill_icon_scheme':'builtin','kill_icon_builtin':{'icon_id':'preset:crossfire'}} if key=='visual' else default)
            handler=GSISoundHandler(config);handler.sound_player=Mock();handler.last_game_state=packet()
            handler._check_kill_events(packet(1,1))
            handler.sound_player.play_sound.assert_not_called()

    def test_sparse_advanced_headshot_clips_and_disabled_events_fall_back_safely(self):
        from app.logic.kill_feedback import configured_headshot_sound
        with tempfile.TemporaryDirectory() as folder:
            clip=Path(folder)/'hs.wav';clip.write_bytes(b'fixture')
            event={'event':'headshot','is_advanced':True,'sounds_1_5':[None,{'path':str(clip),'volume':37}]}
            self.assertIsNone(configured_headshot_sound([event],1))
            self.assertEqual(configured_headshot_sound([event],2),(str(clip),37))
            self.assertEqual(configured_headshot_sound([event],20),(str(clip),37))
            event['enabled']=False
            self.assertIsNone(configured_headshot_sound([event],2))
