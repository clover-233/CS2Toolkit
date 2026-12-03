"""Tester regressions: real animation clock, isolated rendering/input boundaries."""
import copy
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QEvent
from app.logic import pet3d_manager
from app.logic.pet3d.renderer import Pet3DRenderer
from app.ui import pet3d_setting_widget as ui
from test_pet3d_runtime import APP, Config, Renderer, Window, Poller


class PlaybackRenderer(Renderer):
    """Real renderer playback; no GL allocations, system hooks, or desktop windows."""
    def __init__(self):
        super().__init__()
        self.clock = Pet3DRenderer()
    def load(self, *args):
        super().load(*args)
        self.clock.scene = SimpleNamespace(animations=[
            SimpleNamespace(name=name, duration=1.0) for name in ['idle', 'action']])
    def set_animation(self, *args, **kwargs): return self.clock.set_animation(*args, **kwargs)
    def restart_animation(self, *args, **kwargs): return self.clock.restart_animation(*args, **kwargs)
    def advance(self, dt): self.clock.advance(dt)
    def finish_current_cycle(self): self.clock.finish_current_cycle()
    @property
    def animation_finished(self): return self.clock.animation_finished
    @animation_finished.setter
    def animation_finished(self, value): pass
    @property
    def current_animation(self): return self.clock.current_animation
    @current_animation.setter
    def current_animation(self, value): pass


class EditableWindow(Window):
    def __init__(self):
        super().__init__()
        self.offset_x = self.offset_y = 50
        self.editing = False
    def set_position(self, x, y): self.offset_x, self.offset_y = x, y
    def set_edit_mode(self, enabled): self.editing = enabled


class FeedbackRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.foreground = False
        for name, value in [('Pet3DRenderer', PlaybackRenderer),
                            ('Pet3DOverlay', EditableWindow),
                            ('Pet3DCaptureWindow', EditableWindow), ('HotkeyPoller', Poller)]:
            p = patch.object(pet3d_manager, name, value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(pet3d_manager, 'game_in_foreground', side_effect=lambda: self.foreground)
        p.start(); self.addCleanup(p.stop)
        p = patch.object(pet3d_manager.Pet3DManager, '_resolve_model_path', return_value='fixture.glb')
        p.start(); self.addCleanup(p.stop)
    def manager(self, **values):
        options = dict(enabled=False, idle_animation='idle', display_mode='game')
        options.update(values)
        manager = pet3d_manager.Pet3DManager(Config(**options))
        self.addCleanup(manager.shutdown)
        manager.refresh_config()
        return manager
    def tick(self, manager, dt):
        manager._last_tick = time.monotonic()
        manager.renderer.advance(dt)
        manager._on_frame()
    def test_repeated_idle_preview_restarts_real_clock_every_time(self):
        manager = self.manager()
        for repeat in range(3):
            manager.preview('idle')
            self.assertAlmostEqual(manager.renderer.clock._time, 0.0)
            self.tick(manager, .65)
            self.assertTrue(manager._previewing)
            self.tick(manager, .36)
            self.assertFalse(manager._previewing)
    def test_preview_does_not_inherit_progress_of_running_idle(self):
        self.foreground = True
        manager = self.manager(enabled=True)
        manager.renderer.advance(.8)
        manager.preview('idle')
        self.assertAlmostEqual(manager.renderer.clock._time, 0.0)
        self.tick(manager, .3)
        self.assertTrue(manager._previewing)
    def test_loop_preview_survives_many_cycles_and_stops_explicitly(self):
        manager = self.manager(preview_loop=True)
        manager.preview('action')
        for _ in range(10): self.tick(manager, .3)
        self.assertTrue(manager._previewing)
        self.assertTrue(manager._frame_timer.isActive())
        manager.stop_preview()
        self.assertFalse(manager._frame_timer.isActive())
        self.assertFalse(manager.overlay.visible)
    def test_toggling_loop_mid_preview_keeps_progress_then_finishes_current_cycle(self):
        manager = self.manager(preview_loop=True)
        manager.preview('action')
        manager.renderer.advance(.6)
        manager.config_manager.data['pet3d']['preview_loop'] = False
        manager.refresh_config()
        self.assertAlmostEqual(manager.renderer.clock._time,.6)
        self.tick(manager,.41)
        self.assertFalse(manager._previewing)
    def test_preview_ignores_bound_keys_and_game_events(self):
        self.foreground = True
        manager = self.manager(enabled=True, bindings=[{'key':'W','animation':'idle'}])
        manager.preview('action')
        manager._on_key_pressed('W')
        self.assertEqual(manager.renderer.current_animation, 'action')
        manager._trigger_event('kill')
        self.assertEqual(manager.renderer.current_animation, 'action')
    def test_global_display_keeps_rendering_outside_game_and_can_return_to_game_only(self):
        manager = self.manager(enabled=True, show_globally=True)
        self.assertTrue(manager._frame_timer.isActive())
        manager._on_frame()
        self.assertTrue(manager.overlay.visible)
        manager.config_manager.data['pet3d']['show_globally'] = False
        manager.refresh_config()
        self.assertFalse(manager._frame_timer.isActive())
        self.assertFalse(manager.overlay.visible)
    def test_global_display_does_not_enable_a_disabled_pet(self):
        manager = self.manager(show_globally=True)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertEqual(manager.renderer.loads, 0)
    def test_previewing_unavailable_binding_does_not_stop_running_idle(self):
        self.foreground = True
        manager = self.manager(enabled=True)
        manager.preview('missing_on_this_model')
        manager.renderer.advance(2.1)
        self.assertFalse(manager.renderer.animation_finished)
        self.assertFalse(manager._previewing)
    def test_edit_shows_real_frame_when_disabled_and_saves_position_before_closing(self):
        manager = self.manager()
        manager.set_edit_mode(True)
        manager._on_frame()
        self.assertTrue(manager.overlay.visible)
        self.assertTrue(manager.overlay.editing)
        manager.overlay.offset_x, manager.overlay.offset_y = 850, -120
        manager.set_edit_mode(False)
        self.assertEqual(manager.config_manager.get('pet3d')['offset_x'], 850)
        self.assertEqual(manager.config_manager.get('pet3d')['offset_y'], -120)
        self.assertFalse(manager._frame_timer.isActive())
        self.assertFalse(manager.overlay.visible)
    def test_edit_temporarily_uses_overlay_in_capture_mode(self):
        manager = self.manager(enabled=True, display_mode='capture')
        manager.set_edit_mode(True)
        manager._on_frame()
        self.assertTrue(manager.overlay.visible)
        self.assertFalse(manager.capture_window.visible)
        manager.set_edit_mode(False)
        manager._on_frame()
        self.assertFalse(manager.overlay.visible)
        self.assertTrue(manager.capture_window.visible)
    def test_disable_also_cancels_edit_mode(self):
        manager = self.manager()
        manager.set_edit_mode(True)
        manager.set_enabled(False)
        self.assertFalse(manager.overlay.editing)
        self.assertFalse(manager.overlay.visible)
        self.assertFalse(manager._frame_timer.isActive())


class FeedbackSettingsTests(unittest.TestCase):
    def widget(self, values, names=None):
        config = Config(**copy.deepcopy(values))
        names = names or {'a.glb': ['01_Idle','01_Walk','Special'], 'b.glb':['02_Idle','02_Walk']}
        for target, value in [('list_models', list(names)), ('model_path', None)]:
            p = patch.object(ui.models_store, target, return_value=value) if value is not None else patch.object(ui.models_store, target, side_effect=lambda name:name)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(ui.glb_meta, 'read_animation_list', side_effect=lambda name: [{'name':n} for n in names[name]])
        p.start(); self.addCleanup(p.stop)
        widget = ui.Pet3DSettingWidget(config, embedded=True)
        def dispose():
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.addCleanup(dispose)
        return config, widget
    def test_model_switch_transfers_compatible_bindings_without_erasing_unmatched(self):
        config, widget = self.widget(dict(model='a.glb',idle_animation='01_Idle',bindings=[
            dict(key='W',animation='01_Walk',loop=True),
            dict(key='Space',animation='Special',loop=False)],
            events=[dict(type='kill',animation='Special')]))
        widget.model_combo.setCurrentIndex(widget.model_combo.findData('b.glb'))
        saved = config.get('pet3d')
        self.assertEqual(saved['idle_animation'], '02_Idle')
        self.assertEqual([b['animation'] for b in saved['bindings']], ['02_Walk','Special'])
        self.assertEqual(widget._binding_rows[1].current_animation(), 'Special')
        widget._on_fps_changed(45)
        widget.reload_from_config()
        self.assertEqual(config.get('pet3d')['bindings'][1]['animation'], 'Special')
    def test_each_models_edits_are_restored_on_switch_back(self):
        config, widget = self.widget(dict(model='a.glb',bindings=[dict(key='W',animation='01_Walk')]))
        widget.model_combo.setCurrentIndex(widget.model_combo.findData('b.glb'))
        row = widget._binding_rows[0]
        # Change the binding through the same signal path as the action dropdown.
        row.animation_combo.setCurrentIndex(row.animation_combo.findData('02_Idle'))
        widget.model_combo.setCurrentIndex(widget.model_combo.findData('a.glb'))
        self.assertEqual(config.get('pet3d')['bindings'][0]['animation'],'01_Walk')
        widget.model_combo.setCurrentIndex(widget.model_combo.findData('b.glb'))
        self.assertEqual(config.get('pet3d')['bindings'][0]['animation'],'02_Idle')
    def test_loading_settings_does_not_clip_saved_pixel_position(self):
        config, widget = self.widget(dict(model='a.glb',offset_x=850,offset_y=-120))
        self.assertEqual(config.get('pet3d')['offset_x'],850)
        self.assertEqual(config.get('pet3d')['offset_y'],-120)
    def test_loop_option_is_saved_and_stop_preview_is_available(self):
        config, widget = self.widget(dict(model='a.glb'))
        checkbox = getattr(widget,'preview_loop_check',None)
        self.assertIsNotNone(checkbox,'Missing loop-preview control')
        checkbox.setChecked(True)
        self.assertTrue(config.get('pet3d').get('preview_loop'))
        requested=[]
        widget.previewRequested.connect(requested.append)
        widget.stop_preview_button.click()
        self.assertEqual(requested,[''])
    def test_ambiguous_new_clips_do_not_silently_replace_a_binding(self):
        config, widget = self.widget(dict(model='a.glb',bindings=[dict(key='W',animation='03_Walk')]),
            {'a.glb':['03_Walk'], 'b.glb':['01_Walk','02_Walk']})
        widget.model_combo.setCurrentIndex(widget.model_combo.findData('b.glb'))
        self.assertEqual(config.get('pet3d')['bindings'][0]['animation'],'03_Walk')
        self.assertIn('当前模型无此动作',widget._binding_rows[0].animation_combo.currentText())


class ProfileIsolationTests(unittest.TestCase):
    def test_switching_profiles_does_not_share_model_action_snapshots(self):
        from app.logic.pet3d import profiles
        config = dict(model='a.glb',model_actions={'a.glb':{'bindings':[{'animation':'Walk'}]}})
        first=profiles.profiles(config)[0]
        second=profiles.add(config,'Second')
        profiles.activate(config,second['id'])
        self.assertEqual(config['model_actions'],{})
        config['model_actions']['b.glb']={'bindings':[]}
        profiles.activate(config,first['id'])
        self.assertNotIn('b.glb',config['model_actions'])
        config['model_actions']['a.glb']['bindings'][0]['animation']='Idle'
        self.assertEqual(first['model_actions']['a.glb']['bindings'][0]['animation'],'Walk')


if __name__ == '__main__': unittest.main()
