import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import importlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from PySide6.QtGui import QImage, QColor
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


def wait_for(predicate, seconds=4):
    deadline = time.monotonic()+seconds
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate(): return True
        time.sleep(.01)
    return bool(predicate())


class GameBarBridgeTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.gamebar_bridge'))
        self.api = importlib.import_module('app.logic.gamebar_bridge')
        self.directory = tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)/'ToolkitBridge'
        self.bridge = self.api.GameBarBridge(root=self.root, auto_timer=False)
        self.addCleanup(lambda: self.bridge.close(wait=True))
        self.image = QImage(32, 20, QImage.Format_ARGB32); self.image.fill(QColor(255, 0, 0, 128))

    def configure(self):
        self.bridge.configure(True, True, (1920, 1080))

    def flush(self):
        self.bridge.tick()
        self.assertTrue(wait_for(lambda: self.bridge.stats()['pending'] == 0))

    def state(self):
        self.flush()
        return json.loads((self.root/'state.json').read_text(encoding='utf-8'))

    def feedback(self, **changes):
        state=self.state()
        data=dict(schema=1,session=state['session'],updated_at_ms=int(time.time()*1000),
                  pinned=True,click_through=True,ready=True,applied_revision=state['revision'])
        data.update(changes)
        (self.root/'consumer.json').write_text(json.dumps(data),encoding='utf-8')
        self.flush();self.bridge.tick();APP.processEvents()

    def test_disabled_bridge_does_not_create_files(self):
        self.bridge.configure(False, True, (1920, 1080)); self.flush()
        self.assertFalse(self.root.exists())
        self.assertFalse(self.bridge.active)

    def test_repeated_focus_updates_do_not_stop_enabled_heartbeat(self):
        self.bridge._auto_timer=True
        ticks=[]
        self.bridge._timer.timeout.connect(lambda: ticks.append(time.monotonic()))
        self.configure()
        for _ in range(24):
            self.configure()
            QTest.qWait(20)
        self.assertGreaterEqual(len(ticks),3)

    def test_new_content_keeps_desktop_fallback_until_consumer_acknowledges_it(self):
        self.configure()
        self.bridge.present_image('flash',self.image,(0,0,1920,1080))
        self.feedback();self.assertTrue(self.bridge.active)
        replacement=QImage(self.image);replacement.fill(Qt.green)
        self.bridge.present_image('flash',replacement,(0,0,1920,1080))
        self.assertFalse(self.bridge.active)
        self.feedback();self.assertTrue(self.bridge.active)

    def test_image_has_safe_local_asset_and_requires_fresh_pinned_matching_feedback(self):
        self.configure()
        self.bridge.present_image('flash',self.image,(0,0,1920,1080))
        state=self.state()
        self.assertEqual(state['schema'],1);self.assertTrue(state['enabled'])
        self.assertRegex(state['session'],r'^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$')
        channel=state['channels'][0]
        self.assertEqual(channel['id'],'flash')
        path=channel['media']['paths'][0]
        self.assertRegex(path,r'^assets/[a-f0-9]{64}\.png$')
        self.assertTrue((self.root/path).is_file())
        self.feedback(); self.assertTrue(self.bridge.active)
        self.feedback(pinned=False); self.assertFalse(self.bridge.active)
        self.feedback(session='another-session');self.assertFalse(self.bridge.active)
        self.feedback(updated_at_ms=1);self.assertFalse(self.bridge.active)

    def test_background_clears_visible_effects_without_deleting_assets(self):
        self.configure(); self.bridge.present_image('kill',self.image,(800,800,320,200))
        state=self.state();asset=state['channels'][0]['media']['paths'][0]
        self.bridge.configure(True,False,(1920,1080));state=self.state()
        self.assertFalse(state['enabled']);self.assertTrue((self.root/asset).exists())

    def test_high_dpi_canvas_and_geometry_are_published_in_physical_pixels(self):
        self.bridge.configure(True,True,(1280,720),pixel_ratio=1.5)
        self.bridge.present_image('flash',self.image,(0,0,1280,720))
        state=self.state()
        self.assertEqual(state['canvas'],dict(width=1920,height=1080))
        self.assertEqual(state['channels'][0]['geometry'],[0,0,1920,1080])
        self.bridge.update_layer('flash',geometry=[40,20,120,100])
        self.assertEqual(self.state()['channels'][0]['geometry'],[60,30,180,150])

    def test_canvas_origin_is_published_in_physical_pixels_for_local_viewport(self):
        self.bridge.configure(True, True, (1280, 720), origin=(40, 20), pixel_ratio=1.5)
        self.bridge.present_image('kill', self.image, (100, 200, 320, 320))
        state = self.state()
        self.assertEqual(state['canvas'], {'width': 1920, 'height': 1080, 'origin': [40, 20]})
        self.assertEqual(state['channels'][0]['geometry'], [150, 300, 480, 480])

    def test_origin_changes_refresh_the_published_state(self):
        self.configure(); self.state()
        self.bridge.configure(True, True, (1920, 1080), origin=(-1920, 0))
        state = self.state()
        self.assertEqual(state['canvas'].get('origin'), [-1920, 0])

    def test_invalid_origin_is_not_published(self):
        self.configure()
        self.bridge.configure(True, True, (1920, 1080), origin=('bad', 0))
        self.assertNotIn('origin', self.state()['canvas'])
        self.bridge.configure(True, True, (1920, 1080), origin=(0, 999999))
        self.assertNotIn('origin', self.state()['canvas'])

    def test_large_kill_sequence_is_not_duplicated_into_preload_state(self):
        self.configure()
        paths = [f'assets/{number:064x}.png' for number in range(512)]
        self.bridge._channels['kill'] = dict(
            id='kill', visible=True, opacity=1, geometry=[0, 0, 10, 10],
            media=dict(kind='sequence', paths=paths, duration_ms=4000, started_at_ms=1))
        self.bridge._preload = list(paths)
        snapshot = self.bridge._snapshot()
        self.assertEqual(snapshot['preload'], [])
        encoded = json.dumps(snapshot, separators=(',', ':')).encode('utf-8')
        self.assertLess(len(encoded), 65536)

    def test_late_export_cannot_resurrect_a_cleared_channel(self):
        self.configure();self.flush()
        gate=threading.Event(); original=self.bridge._export_image
        def slow(image):
            gate.wait(2);return original(image)
        with patch.object(self.bridge,'_export_image',side_effect=slow):
            self.bridge.present_image('kill',self.image,(800,800,320,200))
            self.bridge.clear('kill');gate.set();state=self.state()
        self.assertFalse(any(channel['visible'] for channel in state['channels']))

    def test_native_sequence_exports_once_and_keeps_frame_timing(self):
        self.configure()
        frames=[self.image,QImage(self.image)];frames[1].fill(Qt.blue)
        self.bridge.present_frames('kill',frames,240,(800,800,320,200),frame_durations_ms=[120,120])
        state=self.state();media=state['channels'][0]['media']
        self.assertEqual(media['kind'],'sequence');self.assertEqual(media['frame_durations_ms'],[120,120])
        self.assertEqual(len(media['paths']),2)
        self.assertEqual(media['duration_ms'],240)

    def test_gif_export_plays_both_frames_once_and_does_not_loop(self):
        from tests.test_kill_icon_gif import two_frame_gif
        source=Path(self.directory.name)/'two.gif';source.write_bytes(two_frame_gif(loop=0))
        self.configure();self.bridge.present_path('kill',str(source),(800,800,320,320),max_ms=3000)
        media=self.state()['channels'][0]['media']
        self.assertEqual(media['kind'],'sequence');self.assertEqual(len(media['paths']),2)
        self.assertEqual(media['duration_ms'],240)
        self.assertFalse(media.get('loop',False))

    def test_single_frame_gif_uses_a_timed_sequence_not_an_untimed_image(self):
        from tests.test_kill_icon_gif import two_frame_gif
        source=Path(self.directory.name)/'single.gif';source.write_bytes(two_frame_gif(loop=0,colours=(1,)))
        self.configure();self.bridge.present_path('kill',str(source),(800,800,320,320))
        media=self.state()['channels'][0]['media']
        self.assertEqual(media['kind'],'sequence')
        self.assertEqual(len(media['paths']),1)
        self.assertEqual(sum(media['frame_durations_ms']),media['duration_ms'])

    def test_exported_asset_cache_is_bounded_and_keeps_current_frame(self):
        self.configure()
        with patch.object(self.api,'MAX_DISK_BYTES',10000):
            for number in range(20):
                image=QImage(32,20,QImage.Format_ARGB32);image.fill(QColor(number*10,60,150))
                self.bridge.present_image('flash',image,(0,0,1920,1080));state=self.state()
            total=sum(path.stat().st_size for path in (self.root/'assets').iterdir())
            self.assertLessEqual(total,10000)
            self.assertTrue((self.root/state['channels'][0]['media']['paths'][0]).is_file())


if __name__ == '__main__':unittest.main()
