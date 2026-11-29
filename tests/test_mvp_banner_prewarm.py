import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QThreadPool, Qt
from PySide6.QtGui import QFontDatabase, QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from app.ui.mvp_banner import MvpBanner
from app.logic.visual_handler import OverlayWindow
from test_kill_icon_gif import two_frame_gif
import test_music_finish_before_switch as music_fixture

APP = QApplication.instance() or QApplication([])


def wait_until(predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    return bool(predicate())


class BannerPrewarmTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        font = QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc')
        if font >= 0:
            self.addCleanup(QFontDatabase.removeApplicationFont, font)
        self.banner = MvpBanner()
        self.banner.resize(640, 96)
        self.addCleanup(self.finish)
        self.content = dict(avatar='', music_cover='', name='Own player', music='Kit',
                            award='MVP 1', font_family='')

    def finish(self):
        self.banner.close()
        QThreadPool.globalInstance().waitForDone(4000)
        APP.processEvents()

    def prepare(self, owner='self', content=None, scale=1):
        self.assertTrue(callable(getattr(self.banner, 'prewarm', None)),
                        'MVP banner must prepare its cache before becoming visible')
        content = self.content if content is None else content
        self.banner.prewarm(owner, content, scale)
        cache = self.banner._prewarm_cache
        self.assertTrue(wait_until(lambda: cache.lookup(owner, content, scale) is not None))
        return cache.lookup(owner, content, scale)

    def test_hidden_prewarm_decodes_avatar_once_and_starts_no_gif_animation(self):
        avatar = Path(self.temp.name) / 'avatar.gif'
        avatar.write_bytes(two_frame_gif(loop=0))
        self.content['avatar'] = str(avatar)
        prepared = self.prepare()
        self.assertTrue(self.banner.isHidden())
        self.assertFalse(self.banner.is_playing())
        self.assertIsNone(self.banner._avatar_movie)
        with patch.object(self.banner, '_load_avatar', side_effect=AssertionError('cold avatar decode')):
            self.banner.set_content(**self.content)
        self.assertEqual(self.banner._avatar.toImage().pixelColor(1, 1).name(), '#ff0000')
        self.prepare()
        self.assertIs(self.banner._prewarm_cache.lookup('self', self.content, 1), prepared)

    def test_prepared_team_layers_are_reused_but_round_award_is_fresh(self):
        prepared = self.prepare()
        self.banner.set_content(**self.content, team='T')
        self.banner.play(5000)
        self.banner._animation.setCurrentTime(500)
        first = self.banner.grab().toImage()
        details = self.banner._panel_details.cacheKey()
        self.assertEqual(first.pixelColor(218, 13).name(), '#edc362')
        self.assertEqual(self.banner._panel_details.toImage(), prepared.panels['T'][1])
        changed = dict(self.content, award='MVP 9')
        self.banner.set_content(**changed, team='T')
        second = self.banner.grab().toImage()
        self.assertEqual(self.banner._panel_details.cacheKey(), details)
        self.assertNotEqual(first.copy(215, 12, 200, 21), second.copy(215, 12, 200, 21))
        self.banner.set_content(**changed, team='CT')
        self.assertEqual(self.banner.grab().toImage().pixelColor(218, 13).name(), '#9bc7e5')

    def test_same_account_changed_artwork_or_scale_rebuilds_bounded_cache(self):
        avatar = Path(self.temp.name) / 'avatar.png'
        image = QImage(32, 32, QImage.Format_RGB32)
        image.fill(Qt.red)
        image.save(str(avatar))
        self.content['avatar'] = str(avatar)
        old = self.prepare()
        image.fill(Qt.blue)
        image.save(str(avatar))
        os.utime(avatar, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        new = self.prepare()
        self.assertIsNot(new, old)
        self.banner.set_content(**self.content)
        self.assertEqual(self.banner._avatar.toImage().pixelColor(0, 0).name(), '#0000ff')
        scaled = self.prepare(scale=2)
        self.assertEqual(scaled.panels['CT'][0].width(), 1280)
        huge = self.prepare(scale=20)
        self.assertLessEqual(huge.byte_size, 16 * 1024 * 1024)

    def test_account_change_rejects_stale_worker_and_renders_only_latest_owner(self):
        self.assertTrue(callable(getattr(self.banner, 'prewarm', None)))
        from app.ui.mvp_banner_cache import prepare_banner
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        thread_ids = []

        def delayed(key, content, scale):
            thread_ids.append(threading.get_ident())
            if key[0] == 'old':
                entered.set()
                release.wait(2)
            return prepare_banner(key, content, scale)

        cache = self.banner._prewarm_cache
        with patch('app.ui.mvp_banner_cache.prepare_banner', side_effect=delayed):
            self.banner.prewarm('old', self.content, 1)
            self.assertTrue(wait_until(entered.is_set))
            newest = dict(self.content, name='New account')
            self.banner.prewarm('new', newest, 1)
            self.assertIsNone(cache.lookup('old', self.content, 1))
            release.set()
            self.assertTrue(wait_until(lambda: cache.lookup('new', newest, 1) is not None))
        self.assertTrue(all(ident != threading.get_ident() for ident in thread_ids))
        self.assertIsNone(cache.lookup('old', self.content, 1))
        self.assertIsNone(cache.lookup('new', dict(newest, font_family='Arial'), 1))


class BannerPrewarmControllerTests(unittest.TestCase):
    setUp = music_fixture.FinishBeforeSwitchTests.setUp
    assign = music_fixture.FinishBeforeSwitchTests.assign

    def test_lobby_and_map_entry_prepare_owner_not_spectated_player(self):
        self.assertTrue(hasattr(self.controller, 'mvp_banner_prepare_requested'))
        self.controller.set_mvp_banner({'enabled': True})
        requests = []
        self.controller.mvp_banner_prepare_requested.connect(lambda *args: requests.append(args))
        lobby = {'provider': {'steamid': 'self'},
                 'player': {'steamid': 'self', 'name': 'Own name', 'activity': 'menu'}}
        self.controller.process_gsi(lobby)
        self.controller.process_gsi(lobby)
        self.assertEqual(len(requests), 1)
        self.assertEqual((requests[0][0], requests[0][1]['name']), ('self', 'Own name'))
        watching = dict(lobby, player={'steamid': 'other', 'name': 'Observed name', 'activity': 'spectating'},
                        map={'name': 'de_dust2', 'phase': 'live'})
        self.controller.process_gsi(watching)
        self.assertEqual(len(requests), 2)
        self.assertEqual((requests[-1][0], requests[-1][1]['name']), ('self', 'Own name'))
        other = dict(lobby, provider={'steamid': 'new'}, player={'steamid': 'new', 'name': 'New name'})
        self.controller.process_gsi(other)
        self.assertEqual((requests[-1][0], requests[-1][1]['name']), ('new', 'New name'))

    def test_disabled_banner_stays_cold_and_setting_change_prepares_new_content(self):
        self.assertTrue(hasattr(self.controller, 'mvp_banner_prepare_requested'))
        requests = []
        self.controller.mvp_banner_prepare_requested.connect(lambda *args: requests.append(args))
        self.controller.process_gsi({'provider': {'steamid': 'self'},
                                     'player': {'steamid': 'self', 'name': 'Name', 'activity': 'menu'}})
        self.assertEqual(requests, [])
        self.controller.set_mvp_banner({'enabled': True, 'name': 'Custom'})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[-1][1]['name'], 'Custom')
        self.controller.set_mvp_banner({'enabled': True, 'name': 'Changed'})
        self.assertEqual(requests[-1][1]['name'], 'Changed')
        self.controller.set_enabled(False)
        self.controller.process_gsi({'provider': {'steamid': 'self'}, 'map': {'name': 'de_nuke'}})
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[-1], ('', {}, {}))

class BannerPrewarmOverlayTests(unittest.TestCase):
    setUp = music_fixture.FinishBeforeSwitchTests.setUp
    assign = music_fixture.FinishBeforeSwitchTests.assign

    def test_disabling_banner_cancels_preparation_and_resize_does_not_restart_it(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                  foreground_game=lambda: None, place_overlay=lambda *args: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            overlay = OverlayWindow()
        self.addCleanup(lambda: QThreadPool.globalInstance().waitForDone(4000))
        self.addCleanup(overlay.close)
        overlay.geometry_timer.stop()
        overlay.focus_timer.stop()
        overlay.resize(1280, 720)
        self.controller.mvp_banner_prepare_requested.connect(overlay.prepare_mvp_banner)
        self.controller.set_mvp_banner({'enabled': True})
        self.controller.process_gsi({'provider': {'steamid': 'self'},
                                     'player': {'steamid': 'self', 'name': 'Name', 'activity': 'menu'}})
        cache = overlay.mvp_banner._prewarm_cache
        self.assertTrue(wait_until(lambda: cache._ready is not None))
        self.controller.set_enabled(False)
        overlay.resize(1920, 1080)
        APP.processEvents()
        self.assertIsNone(cache._wanted)
        self.assertIsNone(cache._ready)

    def test_hidden_overlay_prepares_layout_scale_and_releases_cache_on_close(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                  foreground_game=lambda: None, place_overlay=lambda *args: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            overlay = OverlayWindow()
        self.addCleanup(overlay.close)
        self.addCleanup(lambda: QThreadPool.globalInstance().waitForDone(4000))
        overlay.geometry_timer.stop()
        overlay.focus_timer.stop()
        overlay.resize(1280, 720)
        content = dict(avatar='', music_cover='', name='Name', music='Kit', award='MVP', font_family='')
        layout = dict(center_x=50., top=26., width=35.)
        overlay.prepare_mvp_banner('self', content, layout)
        scale = min(448 / 640, 67 / 96) * overlay.devicePixelRatioF()
        cache = overlay.mvp_banner._prewarm_cache
        self.assertTrue(wait_until(lambda: cache.lookup('self', content, scale) is not None))
        self.assertTrue(overlay.mvp_banner.isHidden())
        self.assertFalse(overlay.mvp_banner.is_playing())
        overlay.close()
        self.assertIsNone(cache.lookup('self', content, scale))

