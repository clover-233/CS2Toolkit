import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication
from app.logic.visual_handler import VisualHandler
from app.ui.integrated_sound_page import IntegratedSoundPage

APP = QApplication.instance() or QApplication([])


class Config:
    def get(self, key, default=None):
        return {'kill_icon_enabled': True} if key == 'visual' else default
    def set(self, *args): pass


def packet(kills, map_name='de_test', activity='playing'):
    return {'provider': {'steamid': 'self'}, 'map': {'name': map_name},
            'round': {'phase': 'live'}, 'player': {'steamid': 'self', 'team': 'T',
            'activity': activity, 'state': {'health': 100}, 'match_stats': {'kills': kills}}}


class KillSessionResetTests(unittest.TestCase):
    def test_leaving_map_clears_visual_counter_and_display_even_with_retained_stats(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *a: None,
                                  foreground_game=lambda: None, place_overlay=lambda *a: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker), \
                patch('app.logic.visual_handler.record'):
            handler = VisualHandler(Config())
            try:
                handler.process_gsi(packet(0))
                handler.process_gsi(packet(4))
                self.assertEqual(handler._last_match_kills-handler._round_start_kills, 4)
                with patch.object(handler.overlay, 'clear_kill_icon') as clear:
                    handler.process_gsi({'player': packet(4)['player']})
                    self.assertEqual(handler._last_match_kills, -1)
                    self.assertEqual(handler._round_start_kills, 0)
                    clear.assert_called_once()
                handler.process_gsi(packet(4))  # first snapshot is a baseline, not four new kills
                self.assertEqual(handler._last_match_kills-handler._round_start_kills, 0)
                handler.process_gsi(packet(5))
                self.assertEqual(handler._last_match_kills-handler._round_start_kills, 1)
            finally:
                handler.cleanup(); handler.deleteLater(); APP.processEvents()

    def test_map_change_resets_visual_baseline_but_buy_menu_does_not(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *a: None,
                                  foreground_game=lambda: None, place_overlay=lambda *a: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker), \
                patch('app.logic.visual_handler.record'):
            handler = VisualHandler(Config())
            try:
                handler.process_gsi(packet(0)); handler.process_gsi(packet(4))
                handler.process_gsi(packet(4, activity='menu'))
                self.assertEqual(handler._last_match_kills-handler._round_start_kills, 4)
                handler.process_gsi(packet(4, map_name='de_other'))
                self.assertEqual(handler._last_match_kills-handler._round_start_kills, 0)
            finally:
                handler.cleanup(); handler.deleteLater(); APP.processEvents()

    def test_leaving_map_clears_audio_streak_and_next_map_only_baselines(self):
        page = SimpleNamespace(config_manager=None, previous_kills=4, round_kills=4,
                               previous_round_kills=4, previous_weapon_states={'weapon': 'active'},
                               previous_deaths=0, previous_observer_slot=None, previous_round_phase='live',
                               previous_observing_state=False, previous_is_alive=True,
                               _kill_session_map='de_test', _process_weapon_events=Mock(),
                               _process_kill_events=Mock())
        IntegratedSoundPage.process_game_state(page, {'player': packet(4)['player']})
        self.assertEqual(page.round_kills, 0)
        self.assertEqual(page.previous_round_kills, 0)
        self.assertFalse(page.previous_weapon_states)
        page._process_kill_events.assert_not_called()
        IntegratedSoundPage.process_game_state(page, packet(4))
        self.assertEqual(page.previous_kills, 4)
        page._process_kill_events.assert_not_called()

    def test_audio_partial_join_waits_for_local_statistics_before_starting_first_streak(self):
        page = IntegratedSoundPage()
        try:
            with patch.object(page, '_play_kill_sound') as play:
                page.process_game_state({'map': {'name': 'de_test'}})
                page.process_game_state(packet(4))
                play.assert_not_called()
                page.process_game_state(packet(5))
                play.assert_called_once_with('kill', None, 1)
        finally:
            page._save_timer.stop(); page.close(); page.deleteLater(); APP.processEvents()


if __name__ == '__main__': unittest.main()
