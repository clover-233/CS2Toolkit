import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from PySide6.QtGui import QImage, QColor
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from app.logic.visual_handler import OverlayWindow

APP=QApplication.instance() or QApplication([])


class GameBarOverlayTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'image.png'
        image=QImage(32,20,QImage.Format_ARGB32);image.fill(Qt.red);image.save(str(self.path))
        self.bridge=Mock(active=True)
        self.tracker=SimpleNamespace(hwnd=1,find=lambda:1,client_geometry=lambda *a:(40,20,1280,720),
                                     foreground_game=lambda:1,place_overlay=lambda *a:True)
        self.patches=[patch('app.logic.visual_handler.GameWindowTracker',return_value=self.tracker),
                      patch('app.logic.visual_handler.GameBarBridge',return_value=self.bridge,create=True),
                      patch('app.logic.visual_handler.record')]
        for item in self.patches:item.start();self.addCleanup(item.stop)
        self.overlay=OverlayWindow();self.overlay.resize(1280,720)
        self.overlay.flash_label.setGeometry(0,0,1280,720)
        self.overlay._game_focused=True;self.overlay.gamebar_enabled=True
        self.overlay._game_origin=(40,20)

    def tearDown(self):
        self.overlay.close();self.overlay.deleteLater();APP.processEvents()

    def test_desktop_startup_leaves_no_mapped_overlay(self):
        self.tracker.foreground_game = lambda: None
        self.tracker.place_overlay = Mock()
        idle = OverlayWindow()
        try:
            self.assertFalse(idle.isVisible())
            self.assertFalse(idle.flash_label.isVisible())
            self.tracker.place_overlay.assert_not_called()
        finally:
            idle.close()
            idle.deleteLater()

    def test_alt_tab_unmaps_both_surfaces_even_without_a_flash(self):
        self.overlay._check_game_focus()
        self.tracker.foreground_game = lambda: None
        self.overlay._check_game_focus()
        self.assertFalse(self.overlay.isVisible())
        self.assertFalse(self.overlay.flash_label.isVisible())

    def test_background_flash_and_resize_cannot_raise_hidden_windows(self):
        self.overlay.set_flash_image(str(self.path))
        self.tracker.foreground_game = lambda: None
        self.overlay._check_game_focus()
        self.tracker.place_overlay = Mock()
        self.tracker.client_geometry = lambda *_: (0, 0, 1920, 1080)
        with patch.object(self.overlay.flash_label, 'raise_') as raised:
            self.overlay.update_flash(1)
            self.overlay._update_geometry_to_game()
            raised.assert_not_called()
        self.tracker.place_overlay.assert_not_called()
        self.assertFalse(self.overlay.flash_label.isVisible())
        self.tracker.foreground_game = lambda: 1
        self.overlay._check_game_focus()
        self.assertTrue(self.overlay.flash_label.isVisible())
        self.assertEqual(self.overlay.flash_label.windowOpacity(), 1)
        self.tracker.place_overlay.assert_any_call(self.overlay.flash_label.winId(), (0, 0, 1920, 1080))

    def test_active_flash_survives_focus_change_without_leaking_onto_desktop(self):
        self.overlay.set_flash_image(str(self.path))
        self.overlay.update_flash(1)
        self.tracker.foreground_game = lambda: None
        self.overlay._check_game_focus()
        self.assertFalse(self.overlay.flash_label.isVisible())
        self.overlay.update_flash(0)
        self.overlay.current_opacity = 0.01
        self.overlay._fade_out_step()
        self.tracker.foreground_game = lambda: 1
        self.overlay._check_game_focus()
        self.assertEqual(self.overlay.flash_label.windowOpacity(), 0)

    def test_desktop_preview_ends_with_no_visible_fullscreen_window(self):
        self.tracker.foreground_game = lambda: None
        self.overlay._check_game_focus()
        self.assertTrue(self.overlay.preview_flash(str(self.path)))
        self.assertTrue(self.overlay.flash_label.isVisible())
        self.overlay._finish_flash_preview()
        self.assertFalse(self.overlay.isVisible())
        self.assertFalse(self.overlay.flash_label.isVisible())

    def test_switching_away_preserves_active_kill_image_until_timeout(self):
        self.overlay.gamebar_enabled = False
        self.overlay.show_kill_icon(str(self.path))
        self.tracker.foreground_game = lambda: None
        self.overlay._check_game_focus()
        self.assertFalse(self.overlay.isVisible())
        self.tracker.foreground_game = lambda: 1
        self.overlay._check_game_focus()
        self.assertTrue(self.overlay.kill_icon_label.isVisible())
        self.assertFalse(self.overlay.kill_icon_label.pixmap().isNull())

    def test_focus_reports_game_origin_to_the_bridge(self):
        self.overlay._check_game_focus()
        kwargs=self.bridge.configure.call_args.kwargs
        self.assertEqual(kwargs['origin'],(40,20))
        self.assertTrue(self.bridge.configure.call_args.args[0])

    def test_flash_stays_on_qt_and_is_never_exported_to_game_bar(self):
        self.overlay.set_flash_image(str(self.path));self.overlay.update_flash(1)
        self.bridge.present_image.assert_not_called()
        self.assertFalse(self.overlay.flash_label.pixmap().isNull())
        # A connected kill overlay must not zero the Qt flash surface.
        self.assertEqual(self.overlay.flash_label.windowOpacity(),1)

    def test_aspect_fit_flash_keeps_transparent_margins_in_the_qt_surface(self):
        square=QImage(20,20,QImage.Format_ARGB32);square.fill(Qt.red);square.save(str(self.path))
        self.overlay.set_flash_image(str(self.path),'keep_aspect')
        self.overlay.update_flash(1)
        exported=self.overlay.flash_label.grab().toImage()
        self.assertEqual((exported.width(),exported.height()),(1280,720))
        self.assertEqual(exported.pixelColor(0,360).alpha(),0)
        self.assertEqual(exported.pixelColor(640,360),QColor(Qt.red))

    def test_transparent_flash_composes_the_frozen_scene_on_the_qt_surface(self):
        artwork=QImage(32,20,QImage.Format_ARGB32);artwork.fill(QColor(255,0,0,128));artwork.save(str(self.path))
        background=QImage(32,20,QImage.Format_ARGB32);background.fill(Qt.blue)
        self.overlay.set_flash_image(str(self.path))
        self.overlay.flash_freeze_background_enabled=True
        with patch.object(self.overlay.background_cache,'freeze',return_value=background):
            self.overlay.update_flash(1);self.overlay.update_flash(1)
        exported=self.overlay.flash_label.pixmap().toImage()
        pixel=exported.pixelColor(640,360)
        self.assertEqual(pixel.alpha(),255)
        self.assertGreater(pixel.red(),120);self.assertGreater(pixel.blue(),120)
        self.bridge.present_image.assert_not_called()

    def test_active_flash_resize_repaints_the_qt_surface_without_exporting(self):
        self.overlay.set_flash_image(str(self.path),'center');self.overlay.update_flash(1)
        self.overlay.flash_label.resize(1920,1080);self.overlay._render_flash_artwork()
        exported=self.overlay.flash_label.pixmap().toImage()
        self.assertEqual((exported.width(),exported.height()),(1920,1080))
        self.bridge.present_image.assert_not_called()

    def test_kill_clear_relinquishes_the_gamebar_channel(self):
        self.overlay.show_kill_icon(str(self.path))
        self.bridge.present_path.assert_called_once()
        self.assertEqual(self.bridge.present_path.call_args.args[0],'kill')
        self.assertGreaterEqual(self.bridge.present_path.call_args.kwargs['max_ms'],3500)
        self.overlay.clear_kill_icon()
        self.bridge.clear.assert_any_call('kill')

    def test_natural_gif_end_clears_the_gamebar_kill_channel(self):
        self.overlay._gamebar_kill_until=time.monotonic()+5
        self.overlay._on_kill_gif_finished()
        self.bridge.clear.assert_any_call('kill')
        self.assertEqual(self.overlay._gamebar_kill_until,0.0)

    def test_kill_is_not_routed_to_game_bar_without_a_game_origin(self):
        self.overlay._game_origin=None
        self.overlay.show_kill_icon(str(self.path))
        self.bridge.present_path.assert_not_called()

    def test_gamebar_can_show_prepared_kill_when_qt_cache_is_cold(self):
        with patch.object(self.overlay.kill_icon_label,'set_media',return_value=False):
            self.overlay.show_kill_icon(str(self.path))
        updates=[call for call in self.bridge.update_layer.call_args_list if call.args[0]=='kill']
        self.assertTrue(updates[-1].kwargs['visible'])
        self.assertGreater(updates[-1].kwargs['opacity'],0)

    def test_routed_kill_masks_only_kill_widgets(self):
        self.overlay._gamebar_kill_until=time.monotonic()+5
        self.overlay._sync_media_visibility()
        self.assertTrue(self.overlay.kill_icon_label.property('_gamebarMasked'))
        self.assertTrue(self.overlay.kill_video_widget.property('_gamebarMasked'))
        self.assertFalse(self.overlay.mvp_banner.property('_gamebarMasked'))

    def test_qt_crosshair_survives_gamebar_kill_and_hides_when_game_loses_focus(self):
        self.overlay.crosshair.configure({'crosshair_enabled':True,'crosshair_path':str(self.path),'crosshair_size':64})
        self.overlay._capture_scene_active=True
        self.overlay._gamebar_kill_until=time.monotonic()+5
        self.overlay._sync_media_visibility()
        self.assertFalse(self.overlay.crosshair.isHidden())
        self.assertEqual(self.overlay.windowOpacity(),1.)
        self.assertFalse(self.overlay.crosshair.property('_gamebarMasked'))
        self.overlay._game_focused=False;self.overlay._sync_media_visibility()
        self.assertTrue(self.overlay.crosshair.isHidden())

    def test_switch_to_cf_streak_stops_old_native_scene_and_removes_old_layers(self):
        from app.logic.native_kill_playback import NativePlayback
        from app.logic.builtin_effects import PreparedEffect
        from app.ui.kill_icon_label import KillIconLabel
        playback=NativePlayback(self.overlay);self.addCleanup(playback.close)
        playback.labels=[KillIconLabel(self.overlay)]
        playback.scene=SimpleNamespace(profile='apex')
        playback._scene_timer.start(3000)
        frame=QImage(32,32,QImage.Format_ARGB32);frame.fill(Qt.green)
        effect=PreparedEffect('cf',(frame,),1000,Path('fixture'),None)
        playback._ready((playback.generation,time.monotonic(),effect))
        self.assertFalse(playback._scene_timer.isActive())
        self.assertEqual(playback.labels,[])
        self.assertIsNone(playback.scene)
        self.assertIs(self.overlay.kill_icon_label._effect,effect)

    def test_mvp_banner_stays_on_qt_and_is_never_exported_to_game_bar(self):
        self.overlay.show_mvp_banner(
            {'avatar':'','name':'Example','music':'Music','award':'MVP'}, 3000)
        self.assertTrue(self.overlay.mvp_banner.is_playing())
        self.assertFalse(self.overlay.mvp_banner.property('_gamebarMasked'))
        self.bridge.present_generated.assert_not_called()
        self.overlay.hide_mvp_banner()
        self.assertFalse(self.overlay.mvp_banner.is_playing())
        self.bridge.clear.assert_not_called()

    def test_losing_gamebar_ready_restores_qt_kill_pixels(self):
        self.overlay.show_kill_icon(str(self.path))
        self.overlay._sync_media_visibility()
        self.assertTrue(self.overlay.kill_icon_label.property('_gamebarMasked'))
        self.bridge.active=False
        self.overlay._sync_media_visibility()
        self.assertFalse(self.overlay.kill_icon_label.property('_gamebarMasked'))
        self.assertEqual(self.overlay.windowOpacity(),1)

    def test_death_media_does_not_restore_duplicate_qt_kill_pixels(self):
        death=Path(self.temp.name)/'death.png'
        image=QImage(32,20,QImage.Format_ARGB32);image.fill(Qt.blue);image.save(str(death))
        self.overlay.set_death_media(str(death));self.overlay.show_kill_icon(str(self.path))
        self.overlay.kill_icon_fade_in.stop();self.overlay.kill_icon_opacity_effect.setOpacity(1)
        self.overlay.show_death();APP.processEvents()
        center=self.overlay.kill_icon_label.geometry().center()
        self.assertEqual(self.overlay.grab().toImage().pixelColor(center),QColor(Qt.blue))
        self.assertFalse(self.overlay.kill_icon_label.isHidden())
        self.assertFalse(self.overlay.kill_icon_label.pixmap().isNull())
        self.bridge.active=False;self.overlay._sync_media_visibility();APP.processEvents()
        self.overlay.kill_icon_label.raise_()
        self.assertEqual(self.overlay.grab().toImage().pixelColor(center),QColor(Qt.red))


if __name__=='__main__':unittest.main()
