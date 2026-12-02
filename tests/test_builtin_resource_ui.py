import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from PySide6.QtCore import QObject,Signal
from PySide6.QtWidgets import QApplication,QWidget
from app.main_window import CS2Tool
from app.ui.pages.visual_page import VisualPage
from app.ui.integrated_sound_page import IntegratedSoundPage

APP=QApplication.instance() or QApplication([])


class BuiltinResourceUiTests(unittest.TestCase):
    def test_paths_are_rebound_before_pages_capture_them_and_regular_saves_keep_new_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'cache'
            class Config:
                work_dir=directory
                config={'visual':{'kill_icon_path':r'E:\old\_internal\app\builtin_media\icons\fixture.png'},
                        'gsi_events':[{'weapon':'全局事件','event':'kill','sound':r'E:\old\_internal\app\builtin_media\audio\fixture.wav','volume':50}]}
                save_config=Mock()
                def get(self,key,default=None):return self.config.get(key,default)
                def set(self,key,value):self.config[key]=value
            class Pending(QObject):
                ready=Signal();failed=Signal(str)
                cache=SimpleNamespace(root=root,files={'icons/fixture.png':{},'audio/fixture.wav':{}})
                def close(self):pass
            window=QWidget();config=Config();controller=Pending(window)
            window.config_manager=config;window.visual_handler=Mock()
            window.visual_handler.flash_status.return_value='fixture'
            window._builtin_resources_ready=lambda:CS2Tool._builtin_resources_ready(window)
            window._builtin_resources_failed=Mock()
            try:
                with patch('app.main_window.configure_resources',return_value=controller):
                    CS2Tool._configure_builtin_resources(window)
                visual=VisualPage(config,window)
                sound=IntegratedSoundPage(None,config,window)
                CS2Tool._builtin_resources_ready(window)
                expected_icon=str(root/'icons/fixture.png');expected_audio=str(root/'audio/fixture.wav')
                self.assertEqual(visual.visual_config['kill_icon_path'],expected_icon)
                self.assertEqual(sound._runtime_events[0]['sound'],expected_audio)
                self.assertEqual(sound._collect_events_from_ui()[0]['sound'],expected_audio)
                visual._on_flash_switch_changed(True)
                sound._on_event_config_changed();sound._flush_debounced_save()
                self.assertEqual(config.config['visual']['kill_icon_path'],expected_icon)
                self.assertEqual(config.config['gsi_events'][0]['sound'],expected_audio)
            finally:
                for timer in window.findChildren(__import__('PySide6.QtCore',fromlist=['QTimer']).QTimer):timer.stop()
                window.close();window.deleteLater();APP.processEvents()


if __name__=='__main__':unittest.main()
