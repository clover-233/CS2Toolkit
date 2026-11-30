import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import copy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from PySide6.QtGui import QImage
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QWidget
from app.ui.pages.visual_page import KillIconDialog
from app.ui.event_dialog import AddEventDialog
from app.ui.integrated_sound_page import IntegratedSoundPage
from app.logic.visual_handler import VisualHandler

APP=QApplication.instance() or QApplication([])

class Config:
    def __init__(self,visual):self.values={'visual':copy.deepcopy(visual)}
    def get(self,key,default=None):return self.values.get(key,default)
    def set(self,key,value):self.values[key]=copy.deepcopy(value)

class MoreKillSlotsTests(unittest.TestCase):
    def test_icon_settings_keep_ten_slots_and_allow_adding_more(self):
        config=Config({'kill_icon_is_advanced':True,'kill_icons_1_5':[{'path':f'{i}.png'} for i in range(10)]})
        parent=QWidget();self.addCleanup(parent.deleteLater)
        dialog=KillIconDialog(config,parent);self.addCleanup(dialog.deleteLater)
        self.assertEqual(len(dialog.adv_labels),10)
        self.assertEqual(len(config.get('visual')['kill_icons_1_5']),10)
        dialog.add_kill_slot_btn.click()
        self.assertEqual(len(dialog.adv_labels),11)
        dialog.close()

    def test_audio_editor_round_trips_ten_slots_and_allows_another(self):
        parent=QWidget();self.addCleanup(parent.deleteLater)
        dialog=AddEventDialog(parent);self.addCleanup(dialog.deleteLater)
        slots=[{'path':f'{i}.wav','volume':i+1} for i in range(10)]
        dialog.set_config({'event':'kill','weapon':'global','is_advanced':True,'sounds_1_5':slots})
        self.assertEqual(len(dialog.advanced_inputs),10)
        self.assertEqual(dialog.get_config()['sounds_1_5'],slots)
        dialog.add_kill_slot_btn.click();self.assertEqual(len(dialog.advanced_inputs),11)
        dialog.close()

    def test_custom_audio_tenth_kill_and_above_use_tenth_asset(self):
        with tempfile.TemporaryDirectory() as folder:
            sounds=[]
            for number in range(10):
                path=Path(folder)/f'{number}.wav';path.write_bytes(b'fixture')
                sounds.append({'path':str(path),'volume':number+1})
            page=SimpleNamespace(config_manager=Config({}),sound_player=Mock(),_runtime_events=[
                {'event':'kill','is_advanced':True,'sound':'','sounds_1_5':sounds}])
            for count in (10,15):
                IntegratedSoundPage._play_kill_sound(page,'kill',None,count)
                self.assertEqual(page.sound_player.play_sound.call_args.args,(sounds[-1]['path'],10))

    def test_visual_tenth_kill_and_above_use_tenth_image(self):
        with tempfile.TemporaryDirectory() as folder:
            paths=[]
            for number in range(10):
                path=Path(folder)/f'{number}.png';image=QImage(4,4,QImage.Format_ARGB32);image.fill(Qt.red);image.save(str(path));paths.append(str(path))
            config=Config({'flash_enabled':False,'kill_icon_enabled':True,'kill_icon_is_advanced':True,
                           'kill_icons_1_5':[{'path':path} for path in paths]})
            tracker=SimpleNamespace(hwnd=None,find=lambda:None,client_geometry=lambda *a:None,foreground_game=lambda:None,place_overlay=lambda *a:None)
            with patch('app.logic.visual_handler.GameWindowTracker',return_value=tracker):handler=VisualHandler(config)
            events=[];handler.signals.show_kill_icon.connect(events.append)
            def packet(count):
                handler.process_gsi({'provider':{'steamid':'self'},'round':{'phase':'live'},'player':
                    {'steamid':'self','team':'T','activity':'playing','state':{'health':100},'match_stats':{'kills':count}}})
            try:
                packet(0);packet(10);packet(15)
                self.assertEqual(events,[paths[-1],paths[-1]])
            finally:handler.cleanup();handler.deleteLater();APP.processEvents()

if __name__=='__main__':unittest.main()
