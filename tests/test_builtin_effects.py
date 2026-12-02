import importlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


def pump_until(condition, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if condition():
            return True
        time.sleep(.005)
    return condition()


class BuiltinEffectTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.builtin_effects'),
                             'Background native effect renderer is missing')
        self.api = importlib.import_module('app.logic.builtin_effects')
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.root = Path(folder.name); (self.root / 'icons').mkdir()
        self.source = self.root / 'icons/source.png'
        image = QImage(20, 10, QImage.Format_ARGB32); image.fill(Qt.red)
        image.save(str(self.source))
        self.items = [dict(id='source', kind='icon', style='fixture', name='source', file='icons/source.png')]
        self.write_catalog()
        self.effect = self.descriptor('pop')
        self.cache = self.api.EffectCache(root=self.root)
        self.addCleanup(lambda: self.cache.shutdown(wait=True))

    def write_catalog(self):
        (self.root / 'catalog.json').write_text(json.dumps({'version': 1, 'items': self.items}), encoding='utf-8')

    def descriptor(self, kind, **options):
        path = self.root / f'icons/{kind}.killfx'
        document = dict(version=1, image_id='source', animation=dict(type=kind, duration_ms=180, fps=24, **options))
        path.write_text(json.dumps(document), encoding='utf-8')
        return path

    def ready(self, path=None, size=(96, 64)):
        path = path or self.effect
        self.cache.request(path, size)
        self.assertTrue(pump_until(lambda: self.cache.stats()['pending'] == 0))
        return self.cache.request(path, size)

    def test_cold_request_never_renders_on_gui_and_warm_request_reuses_frames(self):
        threads = []
        original = self.api.render_effect
        def render(*args, **kwargs):
            threads.append(threading.get_ident())
            return original(*args, **kwargs)
        with patch.object(self.api, 'render_effect', side_effect=render):
            self.assertIsNone(self.cache.request(self.effect, (96, 64)))
            self.assertTrue(pump_until(lambda: self.cache.stats()['pending'] == 0))
            first = self.cache.request(self.effect, (96, 64))
            self.assertIsNotNone(first)
            self.assertIs(first, self.cache.request(self.effect, (96, 64)))
        self.assertTrue(threads)
        self.assertTrue(all(thread != threading.get_ident() for thread in threads))
        self.assertTrue(all(isinstance(frame, QImage) for frame in first.frames))

    def test_size_and_content_changes_get_distinct_prepared_frames(self):
        first = self.ready()
        second = self.ready(size=(80, 120))
        self.assertEqual(second.frames[0].size(), QSize(80, 120))
        self.assertNotEqual(first.key, second.key)
        image = QImage(20, 10, QImage.Format_ARGB32); image.fill(Qt.blue); image.save(str(self.source))
        self.assertIsNone(self.cache.request(self.effect, (96, 64)))
        third = self.ready()
        self.assertNotEqual(first.key, third.key)

    def test_render_limits_dimensions_frames_and_lru_memory(self):
        path = self.descriptor('pulse')
        data = json.loads(path.read_text()); data['animation'].update(duration_ms=99999, fps=99999)
        path.write_text(json.dumps(data))
        result = self.ready(path, (4096, 2048))
        self.assertLessEqual(len(result.frames), 30)
        self.assertEqual(result.frames[0].size(), QSize(512, 256))
        small = self.api.EffectCache(root=self.root, max_bytes=200000)
        self.addCleanup(lambda: small.shutdown(wait=True))
        for width in (40, 50, 60, 70, 80):
            small.request(self.effect, (width, 64))
            self.assertTrue(pump_until(lambda: small.stats()['pending'] == 0))
            self.assertLessEqual(small.stats()['bytes'], 200000)
        self.assertLess(small.stats()['items'], 5)

    def test_touching_unchanged_source_does_not_leave_cache_permanently_cold(self):
        first = self.ready()
        value = self.source.stat()
        os.utime(self.source, ns=(value.st_atime_ns, value.st_mtime_ns + 10000000))
        refreshed = self.ready()
        self.assertIsNotNone(refreshed)
        self.assertEqual(first.key, refreshed.key)
        self.assertIs(refreshed, self.cache.request(self.effect, (96, 64)))

    def test_atlas_frames_use_each_cell_and_play_in_order(self):
        image = QImage(20, 10, QImage.Format_ARGB32); image.fill(Qt.red)
        for x in range(10, 20):
            for y in range(10): image.setPixelColor(x, y, Qt.blue)
        image.save(str(self.source))
        result = self.ready(self.descriptor('atlas', columns=2, rows=1, frames=2), (20, 20))
        self.assertEqual(len(result.frames), 2)
        self.assertEqual(result.frames[0].pixelColor(10, 10), Qt.red)
        self.assertEqual(result.frames[1].pixelColor(10, 10), Qt.blue)

    def test_long_atlas_keeps_final_frame_instead_of_only_first_thirty_cells(self):
        image = QImage(80, 50, QImage.Format_ARGB32); image.fill(Qt.red)
        for x in range(70, 80):
            for y in range(40, 50): image.setPixelColor(x, y, Qt.blue)
        image.save(str(self.source))
        result = self.ready(self.descriptor('atlas', columns=8, rows=5, frames=40), (20, 20))
        self.assertLessEqual(len(result.frames), 30)
        self.assertEqual(result.frames[-1].pixelColor(10, 10), Qt.blue)

    def test_composition_places_layers_and_invalidates_when_a_secondary_image_changes(self):
        secondary = self.root / 'icons/secondary.png'
        image = QImage(10, 10, QImage.Format_ARGB32); image.fill(Qt.blue); image.save(str(secondary))
        self.items.append(dict(id='secondary', kind='icon', file='icons/secondary.png'))
        self.write_catalog()
        data = {'version': 1, 'animation': {'type': 'layers', 'duration_ms': 500, 'fps': 10},
                'layers': [{'image_id': 'source', 'rect': [0, 0, .5, 1]},
                           {'image_id': 'secondary', 'rect': [.5, 0, .5, 1]}]}
        effect = self.root/'icons/composition.killfx'; effect.write_text(json.dumps(data))
        first = self.ready(effect, (40, 20))
        self.assertIsNotNone(first)
        self.assertEqual(first.frames[2].pixelColor(10, 10).red(), 255)
        self.assertEqual(first.frames[2].pixelColor(30, 10).blue(), 255)
        image.fill(Qt.green); image.save(str(secondary))
        self.assertIsNone(self.cache.request(effect, (40, 20)))
        second = self.ready(effect, (40, 20))
        self.assertNotEqual(first.key, second.key)
        self.assertEqual(second.frames[2].pixelColor(30, 10).green(), 255)

    def test_unknown_recursive_and_path_sources_are_rejected(self):
        for source in ('../secret.png', str(self.source), 'recursive'):
            self.items.append(dict(id='recursive', kind='icon', style='fixture', name='bad', file='icons/pop.killfx'))
            self.write_catalog()
            data = json.loads(self.effect.read_text()); data['image_id'] = source
            self.effect.write_text(json.dumps(data))
            self.assertIsNone(self.ready())
        self.assertEqual(self.cache.stats()['items'], 0)

    def test_pending_queue_is_bounded_and_shutdown_drops_late_results(self):
        gate = threading.Event()
        original = self.api.render_effect
        def paused(*args, **kwargs):
            gate.wait(2)
            return original(*args, **kwargs)
        cache = self.api.EffectCache(root=self.root, max_pending=2)
        self.addCleanup(lambda: cache.shutdown(wait=True))
        with patch.object(self.api, 'render_effect', side_effect=paused):
            for width in range(40, 140): cache.request(self.effect, (width, 64))
            self.assertLessEqual(cache.stats()['pending'], 2)
            cache.shutdown(wait=False)
            gate.set()
            self.assertTrue(pump_until(lambda: cache.stats()['pending'] == 0))
        self.assertEqual(cache.stats()['items'], 0)

    def test_game_prewarm_cannot_evict_the_immediate_next_already_warm_effect(self):
        from app.logic.visual_handler import VisualHandler
        from types import SimpleNamespace
        paths=[]
        for number in range(9):
            path=self.root/f'icons/slot{number}.killfx'
            path.write_text(json.dumps(dict(version=1,image_id='source',animation=
                dict(type='pop',duration_ms=180+number*10,fps=24))),encoding='utf-8')
            paths.append(str(path))
        cost=self.api.render_effect(paths[1],(96,64),self.root).byte_count
        cache=self.api.EffectCache(root=self.root,max_bytes=cost*2)
        self.addCleanup(lambda:cache.shutdown(wait=True))
        cache.request(paths[1],(96,64));self.assertTrue(pump_until(lambda:cache.stats()['pending']==0))
        self.assertIsNotNone(cache.request(paths[1],(96,64)))
        handler=SimpleNamespace(visual_master_enabled=True,kill_icon_enabled=True,kill_icon_is_advanced=True,
             kill_icons_1_5=[{'path':path} for path in paths],overlay=SimpleNamespace(
                 gamebar_enabled=False,kill_icon_width=96,kill_icon_height=64,
                 _native_kill_playback=SimpleNamespace(prewarm_sources=lambda paths:None),
                 kill_icon_label=SimpleNamespace(prewarm_media=cache.prewarm)))
        VisualHandler._prewarm_kill_effects(handler,2)
        self.assertTrue(pump_until(lambda:cache.stats()['pending']==0))
        self.assertIsNotNone(cache.request(paths[1],(96,64)))

    def label(self):
        from app.ui.kill_icon_label import KillIconLabel
        label = KillIconLabel(); label.resize(96, 64)
        self.addCleanup(label.deleteLater)
        self.addCleanup(label.close)
        return label

    def test_cold_label_never_revives_when_worker_finishes_and_next_event_animates_once(self):
        label = self.label(); finished = []; label.finished.connect(lambda: finished.append(True))
        with patch('app.ui.kill_icon_label.effect_cache', return_value=self.cache):
            self.assertFalse(label.set_media(self.effect))
            label.hide()
            self.assertTrue(pump_until(lambda: self.cache.stats()['pending'] == 0))
            self.assertTrue(label.isHidden())
            self.assertIsNone(label._effect)
            self.assertTrue(label.set_media(self.effect)); label.show()
            self.assertIsNotNone(label._effect)
            self.assertTrue(pump_until(label.isHidden))
            self.assertEqual(finished, [True])
            time.sleep(.2); APP.processEvents()
            self.assertEqual(finished, [True])

    def test_hide_and_static_replacement_cancel_native_completion(self):
        self.assertIsNotNone(self.ready())
        label = self.label(); finished = []; label.finished.connect(lambda: finished.append(True))
        with patch('app.ui.kill_icon_label.effect_cache', return_value=self.cache):
            label.set_media(self.effect); label.show(); label.hide()
            label.show(); label.set_media(self.source)
            self.assertTrue(pump_until(lambda: self.cache.stats()['pending'] == 0))
            time.sleep(.25); APP.processEvents()
            self.assertFalse(label.isHidden())
            self.assertEqual(label.pixmap().toImage().pixelColor(0, 0), Qt.red)
            self.assertEqual(finished, [])


if __name__ == '__main__': unittest.main()
