"""Runtime regressions without creating GL contexts or installing input hooks."""
import ctypes
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from app.logic import hotkey_manager, pet3d_manager

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self, **values):
        self.data = {'pet3d': dict(values)}
    def get(self, key, default=None):
        return self.data.get(key, default)
    def set(self, key, value):
        self.data[key] = value


class Renderer:
    def __init__(self):
        self.scene = None
        self.current_animation = ''
        self.animation_names = ['idle', 'action']
        self.loop = True
        self.time = 0.0
        self.animation_finished = False
        self.frames = 0
        self.loads = 0
    def load(self, path, width, height):
        self.loads += 1
        self.scene = object()
    def resize(self, *args): pass
    def set_outline(self, *args): pass
    def set_zoom(self, *args): pass
    def set_vertical_offset(self, *args): pass
    def set_transition_duration(self, *args): pass
    def set_animation(self, name, loop=True):
        if name != self.current_animation:
            self.time = 0.0
        self.current_animation = name
        self.loop = loop
        self.animation_finished = False
        return True
    def restart_animation(self, loop=None):
        self.time = 0.0
        if loop is not None:
            self.loop = loop
        self.animation_finished = False
    def finish_current_cycle(self):
        self.loop = False
    def advance(self, dt):
        self.time += dt
        if self.time >= 1.0:
            if self.loop:
                self.time %= 1.0
            else:
                self.animation_finished = True
    def render_frame(self):
        self.frames += 1
        return QImage(64, 64, QImage.Format.Format_ARGB32)
    def close(self): pass


class Window:
    def __init__(self): self.visible = False
    def set_size(self, size): pass
    def set_position(self, *args): pass
    def set_edit_mode(self, enabled): pass
    def devicePixelRatioF(self): return 1.0
    def hide_pet(self): self.visible = False
    def hide_output_shell(self): self.visible = False
    def show_output_shell(self): self.visible = True
    def set_frame(self, frame): self.visible = True
    def ensure_on_top(self): pass
    def hide(self): self.visible = False
    def deleteLater(self): pass


class Poller(QObject):
    pressed = Signal(str)
    released = Signal(str)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = False
        self.down = set()
    def set_keys(self, keys): self.keys = keys
    def set_enabled(self, enabled): self.enabled = enabled
    def is_down(self, key): return key in self.down


def snapshot(kills=0, *, steamid='self', map_name='de_dust2', **player_fields):
    player = {'steamid': steamid, 'activity': 'playing', 'team': 'CT',
              'state': {'health': 100, 'flashed': 0}, 'match_stats': {'kills': kills}}
    player.update(player_fields)
    return {'provider': {'steamid': 'self'}, 'map': {'name': map_name},
            'round': {'phase': 'live'}, 'player': player}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.foreground = True
        for name, value in [('Pet3DRenderer', Renderer), ('Pet3DOverlay', Window),
                            ('Pet3DCaptureWindow', Window), ('HotkeyPoller', Poller)]:
            p = patch.object(pet3d_manager, name, value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(pet3d_manager, 'game_in_foreground',
                         side_effect=lambda: self.foreground, create=True)
        p.start(); self.addCleanup(p.stop)
        p = patch.object(pet3d_manager.Pet3DManager, '_resolve_model_path', return_value='fake.glb')
        p.start(); self.addCleanup(p.stop)

    def manager(self, **values):
        options = {'enabled': True, 'idle_animation': 'idle', 'display_mode': 'game',
                   'bindings': [{'key': 'W', 'animation': 'action', 'loop': True,
                                 'interruptible': False},
                                {'key': 'WheelUp', 'animation': 'action'}]}
        options.update(values)
        manager = pet3d_manager.Pet3DManager(Config(**options))
        self.addCleanup(manager.shutdown)
        manager.refresh_config()
        return manager

    def test_first_snapshot_is_a_baseline_not_a_new_kill(self):
        manager = self.manager()
        with patch.object(manager, '_trigger_event') as events:
            manager.process_gsi(snapshot(12))
        events.assert_not_called()

    def test_kill_counter_rollback_builds_new_baseline(self):
        manager = self.manager()
        with patch.object(manager, '_trigger_event') as events:
            for kills in [0, 1, 2, 0, 1]: manager.process_gsi(snapshot(kills))
        self.assertEqual([call.args[0] for call in events.call_args_list], ['kill', 'kill', 'kill'])

    def test_map_identity_and_missing_state_reset_kill_baseline(self):
        for reset in ['map', 'identity', 'missing']:
            with self.subTest(reset=reset):
                manager = self.manager()
                with patch.object(manager, '_trigger_event') as events:
                    manager.process_gsi(snapshot(0))
                    manager.process_gsi(snapshot(1))
                    if reset == 'missing': manager.process_gsi({})
                    if reset == 'identity':
                        manager.process_gsi(snapshot(50, steamid='other'))
                    new_map = 'de_nuke' if reset == 'map' else 'de_dust2'
                    manager.process_gsi(snapshot(20, map_name=new_map))
                    manager.process_gsi(snapshot(21, map_name=new_map))
                self.assertEqual([c.args[0] for c in events.call_args_list], ['kill', 'kill'])

    def test_spectator_target_and_mismatched_player_never_trigger(self):
        for fields in [{'spectarget': '42'}, {'spectarget': 1}, {'steamid': 'other'}]:
            with self.subTest(fields=fields):
                manager = self.manager()
                manager.process_gsi(snapshot(0))
                with patch.object(manager, '_trigger_event') as events:
                    manager.process_gsi(snapshot(1, **fields))
                events.assert_not_called()

    def test_noninterruptible_loop_finishes_current_cycle_after_release(self):
        manager = self.manager()
        manager.hotkeys.down.add('W')
        manager._on_key_pressed('W')
        manager.renderer.advance(0.7)
        manager.hotkeys.down.clear()
        manager._on_key_released('W')
        self.assertEqual(manager.renderer.current_animation, 'action')
        self.assertAlmostEqual(manager.renderer.time, 0.7)
        manager.renderer.advance(0.31)
        manager._on_frame()
        self.assertEqual(manager.renderer.current_animation, 'idle')
        self.assertIsNone(manager._active_override)

    def test_release_binding_cannot_leave_noninterruptible_loop_stuck(self):
        manager = self.manager(bindings=[
            {'key': 'W', 'animation': 'action', 'loop': True, 'interruptible': False},
            {'key': 'W', 'trigger': 'release', 'animation': 'idle'}])
        manager.hotkeys.down.add('W')
        manager._on_key_pressed('W')
        manager.renderer.advance(0.7)
        manager.hotkeys.down.clear()
        manager._on_key_released('W')
        manager.renderer.advance(0.31)
        manager._on_frame()
        self.assertIsNone(manager._active_override)
        self.assertEqual(manager.renderer.current_animation, 'idle')

    def test_disabled_handlers_cannot_restart_rendering(self):
        manager = self.manager()
        manager._on_key_pressed('W')
        manager.set_enabled(False)
        manager._on_key_pressed('WheelUp')
        manager._on_key_released('W')
        manager._on_frame()
        self.assertFalse(manager._frame_timer.isActive())
        self.assertIsNone(manager._active_override)
        self.assertEqual(manager._held_keys, [])

    def test_disabled_start_and_background_start_do_not_load_model(self):
        for enabled, foreground in [(False, True), (True, False)]:
            with self.subTest(enabled=enabled, foreground=foreground):
                self.foreground = foreground
                manager = self.manager(enabled=enabled)
                self.assertEqual(manager.renderer.loads, 0)
                self.assertFalse(manager.hotkeys.enabled)
                self.assertFalse(manager._frame_timer.isActive())

    def test_explicit_disable_stops_preview_and_rejects_late_input(self):
        manager = self.manager()
        manager._on_key_pressed('W')
        manager.preview('action')
        manager.set_enabled(False)
        frames = manager.renderer.frames
        manager._on_key_pressed('WheelUp')
        manager._on_key_released('W')
        manager._on_frame()
        self.assertFalse(manager._previewing)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertFalse(manager._foreground_timer.isActive())
        self.assertFalse(manager.hotkeys.enabled)
        self.assertFalse(manager.overlay.visible)
        self.assertIsNone(manager._active_override)
        self.assertEqual(manager._held_keys, [])
        self.assertEqual(manager.renderer.frames, frames)
        # Explicit preview remains available after the runtime has been disabled.
        manager.preview('action')
        self.assertTrue(manager._previewing)
        self.assertTrue(manager._frame_timer.isActive())

    def test_external_disabled_config_stops_preview_without_model_fallback(self):
        manager = self.manager(display_mode='capture')
        manager._on_key_pressed('W')
        manager.preview('action')
        manager.config_manager.set('pet3d', {'enabled': False, 'model': ''})
        with patch.object(manager, '_ensure_model_loaded', wraps=manager._ensure_model_loaded) as load:
            manager.apply_external_config()
        load.assert_not_called()
        self.assertFalse(manager._previewing)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertFalse(manager._foreground_timer.isActive())
        self.assertFalse(manager.hotkeys.enabled)
        self.assertFalse(manager.capture_window.visible)
        self.assertIsNone(manager._active_override)
        self.assertEqual(manager._held_keys, [])

    def test_game_background_pauses_render_and_input_then_foreground_resumes(self):
        manager = self.manager()
        manager._on_frame()
        self.assertTrue(manager.overlay.visible)
        self.foreground = False
        manager._on_foreground_check()
        frames = manager.renderer.frames
        manager._on_key_pressed('W')
        manager._on_frame()
        self.assertEqual(manager.renderer.frames, frames)
        self.assertFalse(manager.overlay.visible)
        self.assertFalse(manager.hotkeys.enabled)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertTrue(manager._foreground_timer.isActive())
        self.assertGreaterEqual(manager._foreground_timer.interval(), 250)
        self.foreground = True
        manager._on_foreground_check()
        self.assertTrue(manager._frame_timer.isActive())
        self.assertTrue(manager.hotkeys.enabled)
        manager._on_frame()
        self.assertTrue(manager.overlay.visible)

    def test_capture_and_explicit_preview_work_without_game_foreground(self):
        self.foreground = False
        manager = self.manager(display_mode='capture')
        manager._on_frame()
        self.assertTrue(manager.capture_window.visible)
        self.assertTrue(manager._frame_timer.isActive())
        preview = self.manager(enabled=False)
        preview.preview('action')
        self.assertTrue(preview._frame_timer.isActive())
        preview.stop_preview()
        self.assertFalse(preview._frame_timer.isActive())

    def test_preview_completion_restores_background_gate_for_enabled_pet(self):
        manager = self.manager()
        manager.preview('action')
        self.foreground = False
        manager.renderer.advance(1.1)
        manager._on_frame()
        self.assertFalse(manager._previewing)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertTrue(manager._foreground_timer.isActive())

    def test_focus_changed_before_poll_rejects_queued_key_delivery(self):
        manager = self.manager()
        self.foreground = False
        manager._on_key_pressed('WheelUp')
        self.assertIsNone(manager._active_override)

    def test_followup_health_flash_and_round_edges_still_fire(self):
        manager = self.manager()
        with patch.object(manager, '_trigger_event') as events:
            manager.process_gsi(snapshot())
            update = snapshot(state={'health': 20, 'flashed': 100})
            update['round']['phase'] = 'freezetime'
            manager.process_gsi(update)
            manager.process_gsi(update)
            manager.process_gsi(snapshot(state={'health': 0, 'flashed': 0}))
        self.assertEqual([c.args[0] for c in events.call_args_list],
                         ['flashed', 'low_health', 'round_start', 'death'])


class WheelQueueTests(unittest.TestCase):
    def test_queued_wheel_is_discarded_after_disable_even_if_reenabled(self):
        poller = hotkey_manager.HotkeyPoller()
        self.addCleanup(poller.close)
        pending = []
        emitted = []
        poller.pressed.connect(emitted.append)
        info = hotkey_manager._MSLLHOOKSTRUCT()
        info.mouseData = 120 << 16
        with patch.object(poller, '_install_wheel_hook'), patch.object(poller, '_remove_wheel_hook'), \
                patch.object(hotkey_manager.QTimer, 'singleShot', side_effect=lambda delay, callback: pending.append(callback)):
            poller.set_keys(['WheelUp'])
            poller.set_enabled(True)
            poller._wheel_callback(0, hotkey_manager._WM_MOUSEWHEEL, ctypes.addressof(info))
            self.assertEqual(len(pending), 1)
            poller.set_enabled(False)
            poller.set_enabled(True)
            pending.pop()()
            self.assertEqual(emitted, [])
            poller._wheel_callback(0, hotkey_manager._WM_MOUSEWHEEL, ctypes.addressof(info))
            pending.pop()()
            self.assertEqual(emitted, ['WheelUp'])


if __name__ == '__main__':
    unittest.main()
