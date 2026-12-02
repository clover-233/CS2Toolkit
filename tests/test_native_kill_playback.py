import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import importlib
import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


class NativeHistoryTests(unittest.TestCase):
    def history(self):
        module = importlib.import_module('app.logic.native_kill_playback')
        return module.NativeHistory()

    def test_parallel_icons_keep_real_ages_instead_of_restarting_every_icon(self):
        history = self.history()
        history.push('deltaforce', 'normal', 10.0, 3550, 7)
        result = history.push('deltaforce', 'headshot', 10.2, 3550, 7)
        self.assertEqual([item['image_id'] for item in result], ['normal', 'headshot'])
        self.assertEqual([item['age_ms'] for item in result], [200, 0])

    def test_expired_kills_do_not_reappear_because_the_round_count_is_high(self):
        history = self.history()
        history.push('deltaforce', 'first', 0.0, 3550, 7)
        result = history.push('deltaforce', 'later', 4.0, 3550, 7)
        self.assertEqual(result, ({'image_id': 'later', 'age_ms': 0},))

    def test_switching_style_and_round_clear_discard_old_parallel_state(self):
        history = self.history()
        history.push('deltaforce', 'first', 0, 3550, 7)
        self.assertEqual(len(history.push('battlefield5', 'second', .1, 3550, 7)), 1)
        history.clear()
        self.assertEqual(len(history.push('battlefield5', 'third', .2, 3550, 7)), 1)

    def test_visible_queue_is_bounded_without_an_arbitrary_five_kill_limit(self):
        history = self.history()
        for count in range(15):
            result = history.push('battlefield2042', str(count), count * .1, 3550, 10)
        self.assertEqual(len(result), 10)
        self.assertEqual(result[0]['image_id'], '5')
        self.assertEqual(result[-1]['image_id'], '14')

    def test_backward_clock_does_not_create_negative_event_ages(self):
        history = self.history()
        history.push('deltaforce', 'old', 10.0, 3550, 7)
        self.assertEqual(history.push('deltaforce', 'new', 9.0, 3550, 7),
                         ({'image_id': 'new', 'age_ms': 0},))


class PreparedPlaybackTests(unittest.TestCase):
    def test_ending_old_scene_does_not_cancel_the_next_kill_being_prepared(self):
        from PySide6.QtWidgets import QWidget
        from app.logic.native_kill_playback import NativePlayback
        overlay=QWidget();self.addCleanup(overlay.deleteLater)
        overlay._sync_media_visibility=Mock();overlay.gamebar=Mock()
        playback=NativePlayback(overlay);self.addCleanup(playback.close)
        pending=Future();playback._pending.append(pending);playback._owned.add(pending)
        generation=playback.generation
        playback._finish_scene()
        self.assertFalse(pending.cancelled())
        self.assertEqual(playback.generation,generation)

    def test_cold_builtin_headshot_waits_for_preparation_instead_of_dropping_the_effect(self):
        import tempfile,json
        from pathlib import Path
        from PySide6.QtWidgets import QWidget
        from app.logic.native_kill_playback import NativePlayback
        overlay=QWidget();self.addCleanup(overlay.deleteLater)
        overlay.kill_icon_label=QWidget(overlay)
        playback=NativePlayback(overlay);self.addCleanup(playback.close)
        shared=Future()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'headshot.killfx'
            path.write_text(json.dumps({'version':1,'image_id':'headshot',
                                       'animation':{'type':'pop','duration_ms':1000}}))
            with patch('app.logic.native_kill_playback.effect_cache',return_value=Mock(preparation=lambda *a:shared)):
                self.assertTrue(playback.play(path))
        self.assertIn(shared,playback._pending)

    def test_variable_frame_delays_preserve_hold_time_and_end_naturally(self):
        from app.ui.kill_icon_label import KillIconLabel
        from app.logic.builtin_effects import PreparedEffect
        from pathlib import Path
        images=[]
        for color in (Qt.red, Qt.blue, Qt.green):
            image=QImage(4,4,QImage.Format_ARGB32);image.fill(color);images.append(image)
        effect=PreparedEffect('test',tuple(images),230,Path('unused'),None,
                              frame_durations_ms=(10,200,20))
        label=KillIconLabel();self.addCleanup(label.close);self.addCleanup(label.deleteLater)
        label.set_prepared_effect(effect,elapsed_ms=50)
        label._effect_timer.stop()
        self.assertEqual(label._effect_frame,1)
        with patch.object(label,'_effect_clock',Mock(elapsed=lambda:170)):
            label._advance_effect()
        self.assertEqual(label._effect_frame,2)
        with patch.object(label,'_effect_clock',Mock(elapsed=lambda:181)):
            label._advance_effect()
        self.assertIsNone(label._effect)

    def test_preparation_future_reuses_a_warm_effect_without_new_render(self):
        from app.logic.builtin_effects import EffectCache
        cache=EffectCache();self.addCleanup(lambda:cache.shutdown(wait=True))
        prepared=object()
        with patch.object(cache,'request',return_value=prepared), patch.object(cache._executor,'submit') as submit:
            future=cache.preparation('effect.killfx',(64,64))
        self.assertIs(future.result(),prepared)
        submit.assert_not_called()

    def test_preparation_rechecks_when_worker_finishes_between_lookup_and_lock(self):
        from app.logic.builtin_effects import EffectCache
        cache=EffectCache();self.addCleanup(lambda:cache.shutdown(wait=True))
        prepared=object()
        with patch.object(cache,'request',side_effect=[None,prepared]):
            future=cache.preparation('effect.killfx',(64,64))
        self.assertIsNotNone(future)
        self.assertIs(future.result(),prepared)

    def test_runtime_uses_latest_kill_only_gamebar_api_and_keeps_parallel_duration(self):
        from PySide6.QtWidgets import QWidget
        from app.ui.kill_icon_label import KillIconLabel
        from app.logic.builtin_effects import PreparedEffect
        from app.logic.native_kill_playback import NativePlayback
        from pathlib import Path
        overlay=QWidget();self.addCleanup(overlay.close);self.addCleanup(overlay.deleteLater)
        overlay.kill_icon_label=KillIconLabel(overlay);overlay.kill_icon_label.resize(64,64)
        for name in ('kill_icon_fade_in','kill_icon_fade_out','kill_video_fade_in','kill_video_fade_out',
                     'kill_icon_timer','kill_video_widget','kill_media_player','kill_icon_opacity_effect'):
            setattr(overlay,name,Mock())
        overlay.gamebar_enabled=True;overlay._preview_active=False;overlay._game_origin=(0,0)
        overlay.gamebar=Mock(spec=['present_frames']);overlay._sync_media_visibility=Mock()
        playback=NativePlayback(overlay);self.addCleanup(playback.close)
        image=QImage(4,4,QImage.Format_ARGB32);image.fill(Qt.red)
        effect=PreparedEffect('test',(image,image),3550,Path('unused'),None,
                              frame_durations_ms=(300,3250))
        with patch('app.logic.native_kill_playback.time.monotonic',return_value=10.1):
            playback._ready((playback.generation,10.0,effect))
        call=overlay.gamebar.present_frames.call_args
        self.assertEqual(call.args[0],'kill')
        self.assertEqual(call.args[2],3450)
        self.assertEqual(sum(call.kwargs['frame_durations_ms']),3450)
        overlay.kill_icon_timer.stop.assert_called_once()
        overlay.kill_icon_label._effect_timer.stop()

    def test_remaining_frames_skip_elapsed_work_without_restarting_animation(self):
        from app.logic.native_kill_playback import _remaining
        from types import SimpleNamespace
        effect=SimpleNamespace(frames=('entry','hold','exit'),duration_ms=400,
                               frame_durations_ms=(50,300,50))
        self.assertEqual(_remaining(effect,120),(('hold','exit'),280,(230,50)))

    def test_clear_does_not_cancel_a_shared_global_prewarm_future(self):
        from PySide6.QtWidgets import QWidget
        from app.logic.native_kill_playback import NativePlayback
        overlay=QWidget();self.addCleanup(overlay.deleteLater)
        playback=NativePlayback(overlay);self.addCleanup(playback.close)
        shared=Future();playback._pending.append(shared)
        playback.clear()
        self.assertFalse(shared.cancelled())

    def test_fast_third_kill_is_queued_while_shared_prewarm_and_composite_are_running(self):
        import tempfile,json
        from pathlib import Path
        from PySide6.QtWidgets import QWidget
        from app.logic.native_kill_playback import NativePlayback
        overlay=QWidget();self.addCleanup(overlay.deleteLater)
        overlay.kill_icon_label=QWidget(overlay);overlay.kill_icon_label.resize(64,64)
        playback=NativePlayback(overlay);self.addCleanup(playback.close)
        shared,first_composite,next_composite=Future(),Future(),Future()
        shared.set_running_or_notify_cancel();first_composite.set_running_or_notify_cancel()
        playback._executor.shutdown(wait=True)
        playback._executor=Mock(submit=Mock(side_effect=[first_composite,next_composite]))
        cache=Mock(preparation=Mock(return_value=shared))
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'icon.killfx'
            path.write_text(json.dumps({'version':1,'image_id':'same',
                             'animation':{'type':'native','profile':'deltaforce'}}))
            with patch('app.logic.native_kill_playback.effect_cache',return_value=cache):
                for _ in range(3):self.assertTrue(playback.play(path))
        self.assertEqual(playback._executor.submit.call_count,2)
        self.assertIn(next_composite,playback._pending)

    def test_gamebar_prewarm_preserves_native_nonuniform_frame_clock(self):
        from app.logic.gamebar_bridge import GameBarBridge
        from app.logic.builtin_effects import PreparedEffect
        from pathlib import Path
        import tempfile
        image=QImage(4,4,QImage.Format_ARGB32);image.fill(Qt.red)
        effect=PreparedEffect('test',(image,image),310,Path('unused'),None,
                              frame_durations_ms=(10,300))
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'effect.killfx';source.write_text('{}')
            bridge=GameBarBridge(root=Path(directory)/'bridge',auto_timer=False)
            try:
                with patch('app.logic.gamebar_bridge.render_effect',return_value=effect):
                    media=bridge._export_path(source,(4,4),3000)
                self.assertEqual(media.get('frame_durations_ms'),[10,300])
            finally:bridge.close(wait=True)


if __name__ == '__main__':
    unittest.main()
