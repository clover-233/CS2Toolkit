"""Source-derived motion regressions: no generic pop can satisfy these."""
import importlib
import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])


class NativeProfileTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.native_effect_profiles'),
                             'Original-style native profiles are missing')
        self.api = importlib.import_module('app.logic.native_effect_profiles')
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        self.root = Path(directory.name); (self.root/'icons').mkdir()
        items = []
        for identity, color in [('red', Qt.red), ('blue', Qt.blue)]:
            image = QImage(32, 32, QImage.Format_ARGB32); image.fill(color)
            image.save(str(self.root/f'icons/{identity}.png'))
            items.append(dict(id=identity, kind='icon', file=f'icons/{identity}.png'))
        (self.root/'catalog.json').write_text(json.dumps(dict(version=1, items=items)))

    def render(self, style, events=(), size=(260, 150), image='red'):
        document = dict(version=1, image_id=image, animation=dict(type='native', profile=style))
        return self.api.render_native(document, json.dumps(document).encode(), size, self.root, events)

    def at(self, effect, elapsed):
        for frame, delay in zip(effect.frames, effect.frame_durations_ms):
            if elapsed < delay:
                return frame
            elapsed -= delay
        return effect.frames[-1]

    def bounds(self, image, channel='alpha'):
        points = [(x, y) for y in range(image.height()) for x in range(image.width())
                  if getattr(image.pixelColor(x, y), channel)() > 80
                  and (channel == 'alpha' or getattr(image.pixelColor(x, y), channel)() >
                       max(getattr(image.pixelColor(x,y),other)() for other in ('red','green','blue') if other != channel)+30)]
        return None if not points else (min(x for x,y in points), min(y for x,y in points),
                                        max(x for x,y in points), max(y for x,y in points))

    def test_delta_large_entry_shrinks_and_holds_until_original_fade(self):
        effect = self.render('deltaforce')
        self.assertEqual(effect.duration_ms, 3550)
        early, held = self.bounds(self.at(effect, 50)), self.bounds(self.at(effect, 1000))
        self.assertGreater(early[2]-early[0], (held[2]-held[0])*2)
        self.assertEqual(self.at(effect, 500), self.at(effect, 3200))
        self.assertLess(self.at(effect, 3450).pixelColor(130,75).alpha(), 110)
        self.assertLessEqual(max(effect.frame_durations_ms[:15]), 17)
        self.assertGreater(max(effect.frame_durations_ms), 2000)

    def test_delta_parallel_icons_have_independent_ages_and_move_older_right(self):
        events = (dict(image_id='red', age_ms=500), dict(image_id='blue', age_ms=0))
        effect = self.render('deltaforce', events)
        held = self.at(effect, 600)
        red, blue = self.bounds(held, 'red'), self.bounds(held, 'blue')
        self.assertGreater(red[0], blue[2])
        late = self.at(effect, 3000)
        self.assertLess(late.pixelColor((red[0]+red[2])//2, 75).alpha(),
                        late.pixelColor((blue[0]+blue[2])//2, 75).alpha())
        self.assertEqual(len(effect.dependencies), 1)
        self.assertNotEqual(effect.key, self.render('deltaforce').key)

    def test_apex_contracts_rebounds_then_shrinks_to_exit(self):
        effect = self.render('apex', size=(220,220))
        widths = [(lambda b:b[2]-b[0])(self.bounds(self.at(effect,t))) for t in (0,55,130,400,750)]
        self.assertLess(widths[1], widths[0])
        self.assertGreater(widths[2], widths[3])
        self.assertLess(widths[4], widths[1])
        self.assertEqual(effect.duration_ms, 820)

    def test_battlefield1_icon_waits_for_panel_fold_before_reveal(self):
        effect = self.render('battlefield1')
        self.assertIsNone(self.bounds(self.at(effect, 200), 'red'))
        self.assertIsNotNone(self.bounds(self.at(effect, 340), 'red'))
        self.assertEqual(effect.duration_ms, 4700)

    def test_all_profiles_obey_frame_memory_and_exact_duration_budgets(self):
        for style in ('deltaforce','battlefield5','battlefield2042','battlefield1','battlefield4',
                      'pubg','apex','modernwarfare2019','overwatch','dagoujiao'):
            with self.subTest(style=style):
                effect = self.render(style, size=(512,512))
                self.assertLessEqual(len(effect.frames),90)
                self.assertLessEqual(effect.byte_count,24*1024*1024)
                self.assertEqual(sum(effect.frame_durations_ms),effect.duration_ms)
                self.assertTrue(all(delay > 0 for delay in effect.frame_durations_ms))

    def test_invalid_sources_and_events_are_rejected(self):
        for identity in ('../secret.png', str(self.root/'icons/red.png'), 'unknown'):
            with self.assertRaises(ValueError): self.render('deltaforce', image=identity)
        for age in (-1, float('nan'), True):
            with self.assertRaises(ValueError):
                self.render('deltaforce', (dict(image_id='red',age_ms=age),))
        with self.assertRaises(ValueError): self.render('not-a-profile')


if __name__ == '__main__':
    unittest.main()
