import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QAbstractAnimation
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from app.logic.visual_handler import VisualHandler
from app.logic.gsi_sound_handler import GSISoundHandler
from app.ui.integrated_sound_page import IntegratedSoundPage

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self): self.values = {}
    def get(self, key, default=None): return self.values.get(key, default)
    def set(self, key, value): self.values[key] = copy.deepcopy(value)
    def bind(self, enabled):
        self.set('killconfirm_binding', {'enabled': enabled, 'protocol': 'killconfirm-v5'})


class KillConfirmOwnershipTests(unittest.TestCase):
    def test_visual_ownership_keeps_counting_without_replaying_on_unbind(self):
        with tempfile.TemporaryDirectory() as folder:
            icon = Path(folder) / 'kill.png'
            image = QImage(4, 4, QImage.Format_ARGB32); image.fill(Qt.red); image.save(str(icon))
            config = Config()
            config.set('visual', {'flash_enabled': False, 'kill_icon_enabled': True, 'kill_icon_path': str(icon)})
            tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                      foreground_game=lambda: None, place_overlay=lambda *args: None)
            with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
                handler = VisualHandler(config)
            events = []
            handler.signals.show_kill_icon.connect(events.append)
            def packet(kills):
                handler.process_gsi({'provider': {'steamid': 'self'}, 'round': {'phase': 'live'},
                    'map': {'name': 'de_dust2', 'round': 1, 'phase': 'live'},
                    'player': {'steamid': 'self', 'team': 'T', 'activity': 'playing',
                               'state': {'health': 100}, 'match_stats': {'kills': kills, 'deaths': 0}}})
            try:
                packet(0)
                config.bind(True); packet(1); packet(1)
                self.assertEqual(events, [], 'Bound tool must exclusively own kill visuals')
                config.bind(False); packet(1)
                self.assertEqual(events, [], 'Unbinding must not replay kills consumed externally')
                packet(2); packet(2)
                self.assertEqual(events, [str(icon)])
            finally:
                handler.cleanup(); handler.deleteLater(); APP.processEvents()

    def test_modern_global_and_weapon_audio_is_suppressed_without_changing_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            sound = Path(folder) / 'kill.wav'; sound.write_bytes(b'fixture')
            config = Config(); config.bind(True)
            player = Mock()
            page = SimpleNamespace(config_manager=config, sound_player=player,
                                   _runtime_events=[{'event': 'kill', 'sound': str(sound)}])
            before = copy.deepcopy(page._runtime_events)
            IntegratedSoundPage._play_kill_sound(page, 'kill', None, 1)
            IntegratedSoundPage._play_kill_sound(page, 'weapon_kill', 'weapon_ak47', 1)
            player.play_sound.assert_not_called()
            self.assertEqual(page._runtime_events, before)
            config.bind(False)
            IntegratedSoundPage._play_kill_sound(page, 'kill', None, 2)
            player.play_sound.assert_called_once_with(str(sound), 50, channel='kill')

    def test_legacy_audio_pack_cannot_bypass_external_ownership(self):
        config = Config(); config.bind(True)
        handler = SimpleNamespace(config_manager=config, last_game_state={'player': {'match_stats': {'kills': 0}}},
                                  _play_sound=Mock())
        data = {'player': {'match_stats': {'kills': 1}}}
        GSISoundHandler._check_kill_events(handler, data)
        handler._play_sound.assert_not_called()
        config.bind(False)
        GSISoundHandler._check_kill_events(handler, data)
        handler._play_sound.assert_called_once_with('kill')

    def test_handoff_clear_stops_all_local_media_without_a_fade(self):
        from app.logic.visual_handler import OverlayWindow
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                  foreground_game=lambda: None, place_overlay=lambda *args: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            overlay = OverlayWindow()
        try:
            self.assertTrue(hasattr(overlay, 'clear_kill_icon'), 'Immediate kill media handoff is missing')
            with tempfile.TemporaryDirectory() as folder:
                icon = Path(folder) / 'active.png'
                image = QImage(4, 4, QImage.Format_ARGB32); image.fill(Qt.red); image.save(str(icon))
                overlay.show_kill_icon(str(icon))
                self.assertTrue(overlay.kill_icon_timer.isActive())
            overlay.clear_kill_icon()
            self.assertTrue(overlay.kill_icon_label.isHidden())
            self.assertTrue(overlay.kill_video_widget.isHidden())
            self.assertTrue(overlay.kill_media_player.source().isEmpty())
            self.assertFalse(overlay.kill_icon_timer.isActive())
            self.assertEqual(overlay.kill_icon_fade_out.state(), QAbstractAnimation.Stopped)
        finally:
            overlay.focus_timer.stop(); overlay.geometry_timer.stop(); overlay.close(); overlay.deleteLater()
            APP.processEvents()


if __name__ == '__main__':
    unittest.main()
