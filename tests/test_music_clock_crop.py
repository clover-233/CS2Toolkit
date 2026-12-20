import unittest
from unittest.mock import Mock

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter

from app.logic import music_round_clock as clock


def pixel_panel(text, red=True, top=46):
    # Five-column block numerals, two colon dots and a scoreboard underneath.
    glyphs = {
        '0': '01110 10001 10011 10101 11001 10001 01110',
        '1': '00100 01100 00100 00100 00100 00100 11111',
        '2': '01110 10001 00001 00110 01000 10001 11111',
        '3': '01110 10001 00001 00110 00001 10001 01110',
        '4': '00011 00101 01001 10001 11111 00001 00001',
        '5': '11111 10000 11110 00001 00001 10001 01110',
        ':': '0 1 1 0 0 1 1',
    }
    rows = ['0'.join(row) for row in zip(*(glyphs[c].split() for c in text))]
    ink = np.array([list(line) for line in rows]) == '1'
    ink = ink.repeat(3, axis=0).repeat(3, axis=1)
    pixels = np.zeros((90, 162, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    x = (162-ink.shape[1])//2
    pixels[top:top+21, x:x+ink.shape[1], :3][ink] = (245, 20, 20) if red else (240, 240, 240)
    pixels[75:, 55:66, :3] = 255
    return QImage(pixels.data, 162, 90, QImage.Format_RGBA8888).copy()


class ClockCropTests(unittest.TestCase):
    geometry = (-1440, 20, 1440, 900)

    @staticmethod
    def small_hud(text, height, top, stretch=False, red=False, mode=Qt.FastTransformation):
        image = QImage(86, 48, QImage.Format_RGB32)
        image.fill(Qt.black)
        w = round(19*height/7)
        digits = pixel_panel(text, red).copy(52, 46, 57, 21).scaled(w, height, Qt.IgnoreAspectRatio, mode)
        painter = QPainter(image)
        painter.drawImage((86-w)//2, top, digits)
        painter.fillRect(28, top+height+3, 6, 8, Qt.white)
        painter.end()
        if stretch:
            # 640x480 backbuffer stretched into a 1440x900 borderless window.
            return image.scaled(194, 90, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).copy(16, 0, 162, 90)
        return image

    def test_small_clock_survives_borderless_scaling_and_safe_zone_offsets(self):
        for height in range(7, 12):
            for top, stretched in ((2, False), (24, False), (21, True)):
                for text in ('1:55', '1:54', '0:15', '0:14', '0:11', '0:10'):
                    with self.subTest(height=height, top=top, text=text):
                        panel = self.small_hud(text, height, top, stretched)
                        self.assertEqual(clock.read_round_clock(None, panel, self.geometry), (text, 'pixel'))

    def test_small_frozen_clock_must_verify_and_resume_on_motion(self):
        for stretch in (False, True):
            analyzer, detector = clock.TimerAnalyzer(), clock.PauseTimerDetector()
            for now in range(5):
                view = analyzer.analyze(self.small_hud('0:03', 9, 24, stretch, True))
                value = view.pixel_seconds if detector.needs_clock_verification(view, now) else None
                detector.observe(view, now, value)
            self.assertTrue(detector.paused)
            moving = analyzer.analyze(self.small_hud('0:02', 9, 24, stretch, True))
            self.assertIsNone(detector.observe(moving, 5))
            self.assertIs(detector.observe(moving, 5.5), False)

    def test_softened_white_strokes_still_allow_pre_warning_recheck(self):
        for height in range(7, 12):
            readings = clock.ClockReadings()
            for now, text in enumerate(('0:13', '0:12')):
                panel = self.small_hud(text, height, 21, True)
                value, _ = clock.read_round_clock(None, panel, self.geometry)
                result = readings.observe(value, now)
            self.assertEqual(result, 12, height)

    def test_small_clock_missing_colon_not_read_as_time(self):
        panel = self.small_hud('0:10', 7, 24)
        painter = QPainter(panel)
        painter.fillRect(39, 24, 1, 7, Qt.black)
        painter.end()
        self.assertIsNone(clock.pixel_clock_view(panel))

    def test_extreme_hud_clock_uses_absolute_screen_row_for_live_rechecks(self):
        geometry = (0, 0, 640, 480)
        full = QImage(86, 72, QImage.Format_RGB32)
        full.fill(Qt.black)
        painter = QPainter(full)
        painter.drawImage(0, 26, self.small_hud('0:14', 10, 24))
        painter.end()
        frame = full.copy(0, 0, *clock.pause_timer_region(geometry)[2:])
        self.assertEqual(clock.read_round_clock(None, frame, geometry), ('0:14', 'pixel'))
        _, view = clock.TimerScanner().scan(frame, geometry)
        self.assertEqual(view.row_y, 50)

    def test_extreme_safe_zone_prefers_confirmed_upper_timer_to_lower_noise(self):
        image = QImage(86, 72, QImage.Format_RGB32)
        image.fill(Qt.black)
        painter = QPainter(image)
        painter.drawImage(0, 0, self.small_hud('1:55', 9, 2))
        painter.drawImage(0, 48, self.small_hud('0:10', 9, 2, red=True))
        painter.end()
        _, view = clock.TimerScanner().scan(image, (0, 0, 640, 480))
        self.assertEqual(view.pixel_seconds, 115)
        self.assertFalse(view.red)

    def test_extreme_safe_zone_and_wide_stretch_do_not_clip_minutes(self):
        for height, top, stretch in ((12, 21, True), (8, 36, False), (9, 35, True)):
            panel = self.small_hud('1:54', height, top, stretch)
            self.assertEqual(clock.read_round_clock(None, panel, self.geometry), ('1:54', 'pixel'))

    def test_pixel_clock_in_both_hud_positions_and_colors(self):
        for text in ('1:55', '0:14', '0:13', '0:12', '0:11', '0:10', '0:05'):
            for top in (4, 46):
                panel = pixel_panel(text, red=text == '0:05', top=top)
                reader = Mock()
                reader.read.return_value = ''
                self.assertEqual(clock.read_round_clock(reader, panel, self.geometry), (text, 'pixel'))
                view = clock.TimerAnalyzer().analyze(panel)
                self.assertEqual(view.pixel_seconds, clock.parse_clock(text))
                self.assertEqual(view.red, text == '0:05')

    def test_frozen_pixel_clock_verifies_pause_without_confirming_round_time(self):
        analyzer = clock.TimerAnalyzer()
        detector = clock.PauseTimerDetector()
        readings = clock.ClockReadings()
        for now in (0, 1, 2, 3, 4):
            panel = pixel_panel('0:05')
            view = analyzer.analyze(panel)
            seconds = view.pixel_seconds if detector.needs_clock_verification(view, now) else None
            detector.observe(view, now, seconds)
            self.assertIsNone(readings.observe(clock.read_round_clock(Mock(), panel, self.geometry)[0], now))
        self.assertTrue(detector.paused)
        self.assertIsNone(detector.observe(analyzer.analyze(pixel_panel('0:04')), 5))
        self.assertIs(detector.observe(analyzer.analyze(pixel_panel('0:04')), 5.5), False)

    def test_native_clock_requires_colon_and_does_not_need_windows_ocr(self):
        panel = pixel_panel('0:05')
        self.assertEqual(clock.read_round_clock(None, panel, self.geometry), ('0:05', 'pixel'))
        painter = QPainter(panel)
        painter.fillRect(70, 46, 5, 21, QColor('black'))
        painter.end()
        self.assertEqual(clock.read_round_clock(None, panel, self.geometry), ('', 'ocr_unavailable'))

    def test_pixel_clock_descending_pair_and_recheck(self):
        for a, b, expected in [('1:55', '1:54', 114), ('0:14', '0:13', 13), ('0:11', '0:10', 10)]:
            readings = clock.ClockReadings()
            self.assertIsNone(readings.observe(clock.read_round_clock(None, pixel_panel(a), self.geometry)[0], 1))
            self.assertEqual(readings.observe(clock.read_round_clock(None, pixel_panel(b), self.geometry)[0], 2), expected)

    def test_server_pause_requires_active_countdown_and_unpause_instruction(self):
        for text in ('暂停时间剩余35秒，输入.un解除暂停', '皙 停 时 间 余 35 秒 ， 输 人 un 解 除 皙 停'):
            self.assertTrue(clock.is_pause_banner(text))
        for text in ('输入.un解除暂停', '暂停时间剩余35秒', '投票暂停时间剩余35秒，输入.un解除暂停'):
            self.assertFalse(clock.is_pause_banner(text))

    def panel(self, color=None, top=23):
        _, _, w, h = clock.pause_timer_region(self.geometry)
        image = QImage(w, h, QImage.Format_RGB32)
        image.fill(QColor('#212121'))
        if color:
            painter = QPainter(image)
            for x in (-18, -7, 4, 15):
                painter.fillRect(w//2+x, top, 3, 16, QColor(color))
            painter.end()
        return image

    def test_centered_primary_uses_original_crop_once(self):
        reader = Mock()
        reader.read.return_value = '1:55'
        panel = self.panel('white', 8)
        text, method = clock.read_round_clock(reader, panel, self.geometry)
        self.assertEqual((text, method), ('1:55', 'fixed'))
        reader.read.assert_called_once_with(panel.copy(36, 0, 90, 31))

    def test_shifted_white_and_red_rows_get_one_full_color_retry(self):
        for color in ('white', 'red'):
            reader = Mock()
            reader.read.side_effect = ['', '0:13']
            text, method = clock.read_round_clock(reader, self.panel(color), self.geometry)
            self.assertEqual((text, method), ('0:13', 'adaptive'))
            self.assertEqual(reader.read.call_count, 2)
            crop = reader.read.call_args.args[0]
            self.assertLess(crop.width(), 90)
            self.assertEqual(sum(crop.pixelColor(crop.width()//2+4, y) == QColor(color)
                                 for y in range(crop.height())), 16)

    def test_blank_frame_stays_unknown_without_second_read(self):
        reader = Mock()
        reader.read.return_value = ''
        self.assertEqual(clock.read_round_clock(reader, self.panel(), self.geometry), ('', 'fixed'))
        self.assertEqual(reader.read.call_count, 1)

    def test_score_and_stationary_time_do_not_confirm_a_clock(self):
        readings = clock.ClockReadings()
        for i, value in enumerate(('10 10', '0:13', '0:13', '0:12')):
            reader = Mock()
            reader.read.side_effect = ['', value]
            text, _ = clock.read_round_clock(reader, self.panel('red'), self.geometry)
            self.assertEqual(readings.observe(text, i * .5), 12 if i == 3 else None)
