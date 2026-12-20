import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QWidget
from app.logic.visual_handler import VisualHandler
from app.ui.pages.visual_page import VisualConfigDialog
from tests.test_visual_settings import ConfigFixture

APP = QApplication.instance() or QApplication([])


class FlashViewTests(unittest.TestCase):
    def setUp(self):
        self.cfg = ConfigFixture()
        self.visual = self.cfg.values['visual']
        self.visual.update(flash_enabled=True, flash_reduce_volume_enabled=True)
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *_: None,
                                  foreground_game=lambda: None, place_overlay=lambda *_: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            self.handler = VisualHandler(self.cfg)
        self.addCleanup(self.handler.deleteLater)
        self.addCleanup(self.handler.cleanup)
        audio = patch.object(self.handler.audio_session_controller, 'request_reduction')
        self.audio = audio.start()
        self.addCleanup(audio.stop)
        self.events = []
        self.handler.signals.update_flash.connect(self.events.append)

    def send(self, who='self', team='CT', flash=0, mode='competitive', name='de_test', **extra):
        state = {'health': 100}
        if flash is not None:
            state['flashed'] = flash
        self.handler.process_gsi(dict(provider={'steamid': 'self'}, map={'name': name, 'mode': mode},
            round={'phase': 'live'}, player={'steamid': who, 'team': team, 'activity': 'playing',
            'state': state}, **extra))

    def test_default_local_only(self):
        self.send(flash=180)
        self.send('mate', flash=200)
        self.send('other', flash=200, mode='demo')
        self.assertEqual(self.events, [1, 0])
        self.audio.assert_called_with()

    def test_teammate_does_not_enable_enemy_demo_or_crosshair(self):
        self.visual['flash_teammate_enabled'] = True
        self.send()
        self.send('mate', flash=120)
        self.send('mate', flash=80)
        self.assertFalse(self.handler.overlay._capture_scene_active)
        self.assertTrue(self.handler.overlay._flash_observer_capture)
        self.send('enemy', team='T', flash=100)
        self.send('mate', flash=200, mode='demo')
        self.assertEqual(self.events, [1, 0])
        self.audio.assert_called_with()

    def test_team_clears_on_map_change_and_tracks_side_swap(self):
        self.visual['flash_teammate_enabled'] = True
        self.send()
        self.send('mate', flash=120, name='de_other')
        self.send(team='T')
        self.send('mate', flash=120)
        self.assertFalse(self.events)
        self.send('newmate', team='T', flash=90)
        self.assertEqual(self.events, [1])

    def test_demo_and_full_observer_only_use_viewed_player(self):
        self.visual['flash_demo_enabled'] = True
        self.send()
        self.send('mate', flash=200)
        self.assertFalse(self.events)
        self.send('other', team='T', flash=170, mode='demo')
        self.send('other', team='T', flash=None, mode='demo')
        self.send('view', flash=170, phase_countdowns={'phase': 'live', 'phase_ends_in': '50'})
        self.send('view', flash=0, phase_countdowns={'phase': 'live', 'phase_ends_in': '49'})
        self.assertEqual(self.events, [1, 0, 1, 0])

    def test_config_off_clears_flash_and_restores_audio_without_next_packet(self):
        self.visual['flash_demo_enabled'] = True
        self.send('view', flash=220, mode='gotv')
        self.assertTrue(self.handler.is_flashed)
        self.visual['flash_demo_enabled'] = False
        self.handler._update_config()
        self.assertEqual(self.events, [1, 0])
        self.assertFalse(self.handler.overlay._flash_observer_capture)
        self.audio.assert_called_with()

    def test_switches_are_independent_and_persist(self):
        parent = QWidget()
        parent.resize(740, 740)
        self.addCleanup(parent.deleteLater)
        dialog = VisualConfigDialog(self.cfg, 'flash', parent)
        self.assertFalse(dialog.flash_teammate_switch.isChecked())
        self.assertFalse(dialog.flash_demo_switch.isChecked())
        dialog.flash_teammate_switch.setChecked(True)
        dialog.flash_demo_switch.setChecked(True)
        dialog.flash_teammate_switch.setChecked(False)
        reopened = VisualConfigDialog(self.cfg, 'flash', parent)
        self.assertFalse(reopened.flash_teammate_switch.isChecked())
        self.assertTrue(reopened.flash_demo_switch.isChecked())
        self.assertTrue(self.visual['flash_enabled'])

    def test_spectarget_uses_only_selected_roster_entry_and_clears_on_leave(self):
        self.visual['flash_demo_enabled'] = True
        target = {'team': 'CT', 'state': {'health': 100, 'flashed': 255}}
        observer = {'steamid': 'self', 'team': 'SPEC', 'activity': 'spectating', 'spectarget': 'a'}
        packet = {'map': {'name': 'de_test'}, 'provider': {'steamid': 'self'}, 'player': observer,
                  'allplayers': {'a': target, 'b': {'team': 'T', 'state': {'flashed': 0}}}}
        self.handler.process_gsi(packet)
        observer['spectarget'] = 'b'
        self.handler.process_gsi(packet)
        self.assertEqual(self.events, [1, 0])
        self.handler.process_gsi({})
        self.assertFalse(self.handler.overlay._flash_observer_capture)

    def test_demo_aimed_at_recording_account_respects_demo_switch(self):
        self.send(flash=210, mode='demo')
        self.assertEqual(self.events, [])
        self.visual['flash_demo_enabled'] = True
        self.send(flash=210, mode='demo')
        self.assertEqual(self.events, [1])

    def test_switch_between_flashed_teammates_clears_old_background(self):
        self.visual['flash_teammate_enabled'] = True
        self.send()
        self.send('first', flash=140)
        with patch.object(self.handler.overlay, 'reset_flash_view') as reset:
            self.send('second', flash=100)
            reset.assert_called_once()
        self.send('second', flash=0)
        self.assertEqual(self.events, [1, 0, 1, 0])

    def test_demo_without_player_flash_uses_matching_roster_only(self):
        self.visual['flash_demo_enabled'] = True
        roster = {'view': {'team': 'T', 'state': {'flashed': 155}},
                  'other': {'team': 'CT', 'state': {'flashed': 255}}}
        self.send('view', team='T', flash=None, allplayers=roster)
        self.send('view', team='T', flash=0, allplayers=roster)
        self.assertEqual(self.events, [1, 0])
