import unittest
from unittest.mock import Mock

from PySide6.QtGui import QColor, QImage, QPainter

from app.logic import music_round_clock as clock


class ClockCropTests(unittest.TestCase):
    geometry = (-1440, 20, 1440, 900)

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
