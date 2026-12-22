import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFont, QFontDatabase, QImage, QMovie
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.logic.mvp_banner_layout import DEFAULT_MVP_BANNER_LAYOUT, mvp_banner_rect, normalize_mvp_banner_layout
from app.logic.visual_handler import OverlayWindow
from app.ui.mvp_banner import MvpBanner
from app.ui.mvp_banner_placement import MvpBannerPlacementDialog
from app.ui.pages.music_box_page import MusicBoxPage, MvpBannerDialog
from test_kill_icon_gif import two_frame_gif
import test_music_finish_before_switch as music_fixture


class MvpBannerTests(unittest.TestCase):
    setUp = music_fixture.FinishBeforeSwitchTests.setUp
    assign = music_fixture.FinishBeforeSwitchTests.assign

    def packet(self, phase, total, mvps=0, round_number=1, round_kills=None, player='self', team='T'):
        state = {'health': 100}
        if round_kills is not None:
            state['round_kills'] = round_kills
        self.controller.process_gsi({
            'provider': {'steamid': 'self'},
            'map': {'name': 'de_dust2', 'phase': 'live', 'round': round_number},
            'round': {'phase': phase, 'win_team': 'T' if phase == 'over' else ''},
            'player': {
                'steamid': player, 'team': team, 'activity': 'playing', 'name': '游戏名称',
                'state': state, 'match_stats': {'kills': total, 'mvps': mvps},
            },
        })

    def watch_banner(self, **settings):
        self.controller.set_mvp_banner(dict(enabled=True, **settings))
        shown = []
        self.controller.mvp_banner_requested.connect(
            lambda content, duration, layout: shown.append((content, duration, layout)))
        return shown

    def test_late_mvp_uses_ending_round_and_ignores_observed_player(self):
        shown = self.watch_banner(seconds=7)
        self.packet('freezetime', 10, round_kills=4)
        self.packet('live', 12, round_kills=2)
        self.packet('over', 99, mvps=9, round_kills=9, player='observer')
        self.packet('over', 13, mvps=1, round_number=2, round_kills=0)
        self.packet('over', 13, mvps=1, round_number=2, round_kills=0)
        self.assertEqual(shown, [({
            'avatar': '', 'music_cover': '', 'name': '游戏名称', 'music': 'test', 'award': '最多击杀 MVP（3杀）',
            'team': 'T', 'font_family': '',
        }, 7000, DEFAULT_MVP_BANNER_LAYOUT)])

        hidden = []
        self.controller.mvp_banner_hidden.connect(lambda: hidden.append(True))
        self.packet('freezetime', 13, mvps=1, round_number=2)
        self.assertEqual(hidden, [True])
        self.packet('over', 14, mvps=2, round_number=3)
        self.assertEqual(shown[-1][0]['award'], '最多击杀 MVP（1杀）')

    def test_missing_round_baseline_and_display_overrides(self):
        shown = self.watch_banner()
        self.packet('live', 13, team='CT')
        self.packet('over', 15, mvps=1, team='')
        self.assertEqual(shown[0][0]['award'], '回合 MVP')
        self.assertEqual(shown[0][0]['team'], 'CT')

        self.controller.set_mvp_banner({
            'enabled': True, 'avatar': 'avatar.png', 'name': '自定义姓名',
            'music': '自定义乐曲', 'award': '本回合高光 / {kills} 杀', 'kills': 8, 'font_family': ' Arial ',
        })
        self.packet('freezetime', 15, mvps=1, round_number=2)
        self.packet('over', 16, mvps=2, round_number=2)
        self.assertEqual(shown[-1][0], {
            'avatar': 'avatar.png', 'music_cover': '', 'name': '自定义姓名',
            'music': '自定义乐曲', 'award': '本回合高光 / 8 杀', 'team': 'T', 'font_family': 'Arial',
        })
        self.controller.set_enabled(False)
        self.packet('over', 16, mvps=3, round_number=2)
        self.assertEqual(len(shown), 2)

    def test_same_banner_renders_avatar_and_live_dialog_edits(self):
        parent = QWidget()
        parent.resize(800, 640)
        self.addCleanup(parent.close)
        dialog = MvpBannerDialog(self.controller, parent)
        self.addCleanup(dialog.close)
        avatar_path = Path(self.temp.name) / 'avatar.png'
        avatar = QImage(40, 30, QImage.Format_RGB32)
        avatar.fill(Qt.red)
        self.assertTrue(avatar.save(str(avatar_path)))
        cover_path = Path(self.temp.name) / 'cover.png'
        cover = QImage(240, 180, QImage.Format_RGB32)
        cover.fill(Qt.blue)
        self.assertTrue(cover.save(str(cover_path)))

        dialog.avatar_path = str(avatar_path)
        dialog.name.setText('玩家名')
        dialog.music.setText('曲目 · 音乐盒')
        dialog.award.setText('高光 {kills} 杀')
        dialog.kills.setValue(5)
        self.assertEqual(dialog.banner.accessibleName(), '高光 5 杀 · 玩家名 · 曲目 · 音乐盒')
        dialog.banner.resize(640, 80)
        self.assertEqual(dialog.banner.grab().toImage().pixelColor(197, 40).name(), '#ff0000')
        with patch('app.ui.pages.music_box_page.QFileDialog.getOpenFileName', return_value=(str(cover_path), '')):
            dialog._choose_cover()
        image = dialog.banner.grab().toImage()
        self.assertEqual(image.pixelColor(217, 58).name(), '#0000ff')
        self.assertEqual(image.pixelColor(197, 40).name(), '#ff0000')
        self.assertEqual(dialog.banner.grab().toImage().pixelColor(235, 13).name(), '#9bc7e5')
        dialog.preview_team.setCurrentIndex(1)
        self.assertEqual(dialog.banner.grab().toImage().pixelColor(235, 13).name(), '#edc362')
        self.assertNotIn('team', dialog.settings())
        dialog.banner_layout = {'center_x': 52.5, 'top': 27.2, 'width': 34.8}
        self.controller.set_mvp_banner(dialog.settings())
        self.controller._save()
        saved = self.controller.current_mvp_banner()
        self.assertEqual(saved['kills'], 5)
        self.assertEqual(Path(saved['music_cover']).read_bytes(), cover_path.read_bytes())
        self.assertEqual(saved['layout'], dialog.banner_layout)
        self.assertEqual(self.config.get('music_box')['mvp_banner']['avatar'], str(avatar_path))
        dialog._clear_cover()
        self.assertEqual(dialog.banner.grab().toImage().pixelColor(217, 58).name(), '#ff0000')

    def test_font_picker_changes_preview_and_persists_the_selected_family(self):
        font_ids = [QFontDatabase.addApplicationFont(f'C:/Windows/Fonts/{filename}')
                    for filename in ('msyh.ttc', 'cour.ttf')]
        for font_id in font_ids:
            if font_id >= 0:
                self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
        families = QFontDatabase.families()
        if len(families) < 2:
            self.skipTest('At least two font families are needed to verify the rendered text')
        parent = QWidget()
        parent.resize(800, 700)
        self.addCleanup(parent.close)
        dialog = MvpBannerDialog(self.controller, parent)
        self.addCleanup(dialog.close)
        dialog.name.setText('MVP Preview 123')
        dialog.banner.resize(640, 80)
        before = dialog.banner.grab().toImage()
        chosen = 'Courier New' if 'Courier New' in families else families[-1]
        dialog.font_picker.setCurrentFont(QFont(chosen))
        self.assertEqual(dialog.settings()['font_family'], chosen)
        self.assertEqual(dialog.banner._font(25, True).families()[0], chosen)
        self.assertNotEqual(dialog.banner.grab().toImage(), before)
        self.controller.set_mvp_banner(dialog.settings())
        self.controller.reload_library()
        self.assertEqual(self.controller.current_mvp_banner()['font_family'], chosen)
        dialog._reset_font()
        self.assertEqual(dialog.settings()['font_family'], '')
        self.assertEqual(dialog.banner.grab().toImage(), before)

    def test_music_kit_round_trip_includes_banner_and_cover_but_excludes_local_avatar(self):
        root = Path(self.temp.name)
        avatar = root / 'private-avatar.gif'
        avatar.write_bytes(two_frame_gif(loop=0))
        cover = root / 'my-cover.png'
        image = QImage(32, 24, QImage.Format_RGB32)
        image.fill(Qt.blue)
        self.assertTrue(image.save(str(cover)))
        cover_bytes = cover.read_bytes()
        original_id = self.kit['id']
        self.controller.set_mvp_banner({
            'enabled': True, 'avatar': str(avatar), 'music_cover': str(cover),
            'name': '显示名', 'music': '音乐名', 'award': '高光 {kills} 杀',
            'font_family': 'Arial', 'kills': 8, 'seconds': 13,
            'layout': {'center_x': 55, 'top': 26.6, 'width': 42},
        })
        expected = self.controller.current_mvp_banner()
        cover.unlink()
        self.controller.visual_monitor.status = ''
        page = MusicBoxPage(self.controller)
        self.addCleanup(page.close)
        output = root / 'kit.zip'
        with patch('app.ui.pages.music_box_page.QFileDialog.getSaveFileName', return_value=(str(output), '')), \
                patch.object(page, '_run_job') as run:
            page._export()
            run.call_args.args[0]()

        incoming = root / 'incoming.zip'
        with ZipFile(output) as archive, ZipFile(incoming, 'w') as nested:
            manifest = archive.read('kit.json')
            data = json.loads(manifest)
            self.assertNotIn('avatar', data['mvp_banner'])
            self.assertNotIn(str(avatar).encode(), manifest)
            self.assertFalse(any(path.lower().endswith('.gif') for path in archive.namelist()))
            self.assertEqual(archive.read(data['mvp_banner']['music_cover']), cover_bytes)
            for path in archive.namelist():
                if path != 'kit.json':
                    nested.writestr(f'package/{path}', archive.read(path))
            data['mvp_banner']['avatar'] = 'private-avatar.gif'
            nested.writestr('package/kit.json', json.dumps(data))
            nested.writestr('package/private-avatar.gif', avatar.read_bytes())

        local_avatar = root / 'recipient-avatar.gif'
        local_avatar.write_bytes(two_frame_gif(colours=(2, 3)))
        local_settings = dict(expected, avatar=str(local_avatar), name='本机音乐盒', enabled=False)
        self.controller.set_mvp_banner(local_settings)
        imported = self.controller.library.import_zip(incoming)
        self.assertNotIn('avatar', imported['mvp_banner'])
        self.assertFalse((self.controller.library.directory(imported['id']) / 'package/private-avatar.gif').exists())
        with patch('app.ui.pages.music_box_page.InfoBar.success'):
            page._completion = ('音乐盒已导入', True)
            page._job_done(imported)
        actual = self.controller.current_mvp_banner()
        self.assertTrue(page.mvp_enable.isChecked())
        self.assertEqual(actual['avatar'], str(local_avatar))
        self.assertEqual(Path(actual['music_cover']).read_bytes(), cover_bytes)
        self.assertEqual(actual, dict(expected, music_cover=actual['music_cover'], avatar=str(local_avatar)))
        self.controller.library.rename(imported['id'], '已导入')
        self.controller.reload_library()
        self.assertEqual(self.controller.current_mvp_banner(), actual)
        self.controller.select_kit(original_id)
        self.assertEqual(self.controller.current_mvp_banner(), local_settings)
        self.assertFalse(page.mvp_enable.isChecked())

    def test_legacy_music_kit_keeps_local_banner_and_rejects_cover_escape(self):
        root = Path(self.temp.name)
        self.controller.select_kit('')
        self.controller.set_mvp_banner({'enabled': True, 'name': '本机设置', 'avatar': 'local.gif'})
        expected = self.controller.current_mvp_banner()
        for data in ({'tracks': {}}, {'Name': 'CS-Jukebox-V2', 'MVPSong': {'Path': 'clip.wav'}}):
            with self.subTest(data=data):
                archive_path = root / 'old.zip'
                with ZipFile(archive_path, 'w') as archive:
                    archive.writestr('kit.json', json.dumps(data))
                    archive.write(self.audio, 'clip.wav')
                kit = self.controller.library.import_zip(archive_path)
                self.assertNotIn('mvp_banner', kit)
                self.controller.select_kit(kit['id'])
                self.assertEqual(self.controller.current_mvp_banner(), expected)

        migrated = root / 'migrated.zip'
        self.controller.library.export(kit['id'], migrated, mvp_banner=expected)
        with ZipFile(migrated) as archive:
            banner = json.loads(archive.read('kit.json'))['mvp_banner']
        self.assertEqual(banner, {key: value for key, value in expected.items() if key != 'avatar'})

        invalid = root / 'invalid.zip'
        with ZipFile(invalid, 'w') as archive:
            archive.writestr('kit.json', json.dumps({'tracks': {}, 'mvp_banner': {'music_cover': '../cover.png'}}))
        with self.assertRaisesRegex(ValueError, '不安全的文件路径'):
            self.controller.library.import_zip(invalid)

    def test_gif_avatar_advances_in_preview_and_restarts_on_replay(self):
        path = Path(self.temp.name) / '头像.GIF'
        path.write_bytes(two_frame_gif(loop=0, delay_cs=30))
        parent = QWidget()
        parent.resize(800, 700)
        parent.show()
        self.addCleanup(parent.close)
        dialog = MvpBannerDialog(self.controller, parent)
        self.addCleanup(dialog.close)
        with patch('app.ui.pages.music_box_page.QFileDialog.getOpenFileName', return_value=(str(path), '')) as select:
            dialog._choose_avatar()
        self.assertIn('*.gif', select.call_args.args[-1])
        self.assertEqual(dialog.settings()['avatar'], str(path))
        dialog.show()
        banner = dialog.banner
        movie = banner._avatar_movie
        self.assertIsNotNone(movie)

        def avatar_pixel():
            image = banner.grab().toImage()
            scale = min(image.width() / banner.WIDTH, image.height() / banner.HEIGHT)
            x = round(image.width() / 2 + (172 - banner.WIDTH / 2) * scale)
            return image.pixelColor(x, image.height() // 2).name()

        self.assertEqual(avatar_pixel(), '#ff0000')
        frames = QSignalSpy(movie.frameChanged)
        self.assertTrue(frames.wait(1500))
        self.assertEqual(avatar_pixel(), '#00ff00')
        dialog._replay_preview()
        self.assertIsNone(banner._avatar_movie)
        banner._animation.setCurrentTime(banner.INTRO_MS)
        self.assertEqual(avatar_pixel(), '#ff0000')
        dialog._clear_avatar()
        self.assertIsNone(banner._avatar_movie)
        self.assertTrue(banner._avatar.isNull())
        dialog.avatar_path = str(path)
        dialog._update_preview()
        self.assertIsNotNone(banner._avatar_movie)
        finished = QSignalSpy(dialog.finished)
        dialog.close()
        self.assertTrue(finished.wait(1000))
        self.assertIsNone(banner._avatar_movie)
        QTest.qWait(5)

    def test_placement_preview_import_drag_width_and_reset(self):
        parent = QWidget()
        parent.resize(800, 640)
        parent.show()
        self.addCleanup(parent.close)
        content = self.controller.mvp_banner_content({}, '玩家', 3)
        dialog = MvpBannerPlacementDialog(content, DEFAULT_MVP_BANNER_LAYOUT, parent)
        self.addCleanup(dialog.close)
        dialog.show()
        QApplication.processEvents()

        screenshot_path = Path(self.temp.name) / 'game.png'
        image = QImage(800, 600, QImage.Format_RGB32)
        image.fill(Qt.red)
        self.assertTrue(image.save(str(screenshot_path)))
        preview = dialog.preview
        self.assertTrue(preview.load_screenshot(str(screenshot_path)))
        viewport = preview._viewport()
        self.assertEqual((viewport.width(), viewport.height()), (352, 264))
        before = preview.banner.geometry()
        self.assertEqual(before.width(), round(viewport.width() * .35))
        self.assertEqual(before.top() - viewport.top(), round(viewport.height() * .26))
        start = before.center()
        end = start + QPoint(26, 34)
        QTest.mousePress(preview, Qt.LeftButton, pos=start)
        QTest.mouseMove(preview, end)
        QTest.mouseRelease(preview, Qt.LeftButton, pos=end)
        self.assertEqual(preview.banner.pos(), before.topLeft() + QPoint(26, 34))
        self.assertGreater(dialog.placement()['top'], 26)
        dialog._fields['width'].setValue(52.5)
        self.assertEqual(preview.banner.width(), round(viewport.width() * .525))
        dialog._reset()
        self.assertEqual(dialog.placement(), DEFAULT_MVP_BANNER_LAYOUT)
        self.assertEqual(preview.banner.geometry(), before)

    def test_placement_bounds_and_invalid_saved_values(self):
        layout = normalize_mvp_banner_layout({'center_x': 112, 'top': 100, 'width': 5})
        self.assertEqual(layout, {'center_x': 100, 'top': 100, 'width': 10})
        self.assertEqual(mvp_banner_rect(QRect(10, 20, 1920, 1080), layout), QRect(1738, 1071, 192, 29))
        self.assertEqual(normalize_mvp_banner_layout({'center_x': True, 'top': '34', 'width': float('inf')}),
                         DEFAULT_MVP_BANNER_LAYOUT)

    def test_animation_expands_from_center_and_reveals_a_moving_mosaic(self):
        banner = MvpBanner()
        self.addCleanup(banner.close)
        banner.setAttribute(Qt.WA_TranslucentBackground)
        banner.resize(banner.sizeHint())
        banner.set_content('', '玩家', '音乐盒', 'MVP', team='T')
        banner.play(1000)

        def frame(elapsed):
            banner._animation.setCurrentTime(elapsed)
            return banner.grab().toImage()

        early = frame(90)
        self.assertEqual(early.pixelColor(320, 43).name(), '#fcfcfa')
        self.assertEqual(early.pixelColor(160, 43).alpha(), 0)
        expanded = frame(banner.EXPAND_MS)
        self.assertEqual(expanded.pixelColor(160, 43).name(), '#fcfcfa')
        settled = frame(banner.INTRO_MS)
        self.assertEqual(settled.pixelColor(218, 13).name(), '#edc362')
        self.assertNotEqual(settled.copy(400, 4, 150, 88), frame(800).copy(400, 4, 150, 88))
        banner.play(1000)
        self.assertEqual(banner._animation.currentTime(), 0)

    def test_static_panel_cache_reuses_frames_and_refreshes_when_content_or_scale_changes(self):
        banner = MvpBanner()
        self.addCleanup(banner.close)
        banner.resize(banner.sizeHint())
        banner.set_content('', 'First', 'Music', 'MVP 1')
        banner.play(1000)
        banner._animation.setCurrentTime(500)
        first = banner.grab().toImage()
        cache_key = banner._panel_details.cacheKey()
        banner._animation.setCurrentTime(700)
        self.assertNotEqual(banner.grab().toImage(), first)
        self.assertEqual(banner._panel_details.cacheKey(), cache_key)

        banner._animation.setCurrentTime(500)
        banner.set_content('', 'Second', 'Music', 'MVP 2')
        updated = banner.grab().toImage()
        text = QRect(215, 12, 140, 50)
        self.assertNotEqual(updated.copy(text), first.copy(text))
        self.assertNotEqual(banner._panel_details.cacheKey(), cache_key)
        banner.resize(banner.WIDTH * 2, banner.HEIGHT * 2)
        banner.grab()
        self.assertEqual(banner._panel_details.width(), round(banner.width() * banner.devicePixelRatioF()))

    def test_overlay_uses_existing_game_focus_and_hide_lifecycle(self):
        tracker = SimpleNamespace(hwnd=None, find=lambda: None, client_geometry=lambda *args: None,
                                  foreground_game=lambda: tracker.hwnd, place_overlay=lambda *args: None)
        with patch('app.logic.visual_handler.GameWindowTracker', return_value=tracker):
            overlay = OverlayWindow()
        self.addCleanup(overlay.close)
        overlay.geometry_timer.stop()
        overlay.focus_timer.stop()
        overlay.resize(1280, 720)
        content = self.controller.mvp_banner_content({}, '玩家', 3)
        overlay.show_mvp_banner(content, 5000)
        self.assertTrue(overlay.mvp_banner.isHidden())
        tracker.hwnd = 1
        overlay._check_game_focus()
        self.assertTrue(overlay.isVisible())
        self.assertFalse(overlay.mvp_banner.isHidden())
        self.assertEqual(overlay.mvp_banner.geometry(), QRect(416, 187, 448, 67))
        overlay.hide_mvp_banner()
        self.assertTrue(overlay.mvp_banner.isHidden())
        self.assertFalse(overlay.mvp_banner.is_playing())

        self.controller.mvp_banner_requested.connect(overlay.show_mvp_banner)
        path = Path(self.temp.name) / 'overlay.gif'
        path.write_bytes(two_frame_gif(loop=0, delay_cs=100))
        self.watch_banner(avatar=str(path), font_family='Arial', seconds=1,
                          layout={'center_x': 55, 'top': 33.5, 'width': 40})
        self.packet('live', 0)
        self.packet('over', 2, mvps=1)
        self.assertEqual(overlay.mvp_banner.geometry(), QRect(448, 241, 512, 77))
        banner = overlay.mvp_banner
        banner._animation.setCurrentTime(banner.INTRO_MS)
        self.assertEqual(banner._font(25, True).families()[0], 'Arial')
        self.assertEqual(banner._avatar_movie.state(), QMovie.Running)
        overlay.resize(1920, 1080)
        self.assertEqual(banner.geometry(), QRect(672, 362, 768, 115))
        tracker.hwnd = None
        overlay._check_game_focus()
        self.assertFalse(overlay.isVisible())
        self.assertIsNone(banner._avatar_movie)
        tracker.hwnd = 1
        overlay._check_game_focus()
        self.assertIsNotNone(banner._avatar_movie)
        banner._animation.setCurrentTime(1000)
        self.assertTrue(banner.isHidden())
        self.assertFalse(banner.is_playing())
        self.assertIsNone(banner._avatar_movie)
        QTest.qWait(5)
