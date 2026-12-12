from math import ceil, cos, isfinite
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.logic.mvp_banner_layout import BANNER_HEIGHT, BANNER_WIDTH
from .mvp_banner_painting import BannerPainting, PALETTES, artwork_reader


def normalized_scale(value):
    value = float(value)
    return round(max(.1, min(3., value if isfinite(value) else 1.)), 4)


def artwork_signature(*paths):
    result = []
    for path in paths:
        try:
            stat = Path(path).stat() if path else None
            result.append((path, stat.st_size, stat.st_mtime_ns) if stat else (path, None, None))
        except OSError:
            result.append((path, None, None))
    return tuple(result)


MOSAIC_STEP = BANNER_WIDTH / 36
MOSAIC_TILES = [
    (QRectF(column * MOSAIC_STEP + 1, 5 + row * MOSAIC_STEP,
            MOSAIC_STEP - 2, MOSAIC_STEP - 2),
     column * .37 + row * .73, column * .76 - row * 1.21,
     ((row * 53 + column * 37 + row * column * 17) % 29) / 29 * .34,
     min(1, (column + .5) / 5.4, (35.5 - column) / 5.4))
    for row in range(5) for column in range(36)
]


class MvpBanner(QWidget, BannerPainting):
    playback_finished = Signal()
    WIDTH = BANNER_WIDTH
    HEIGHT = BANNER_HEIGHT
    EXPAND_MS = 235
    REVEAL_MS = 265
    INTRO_MS = 415
    MOSAIC_INTERVAL_MS = 33
    BAND_TOP = 4
    BAND_HEIGHT = 88
    DEFAULT_FONT_FAMILY = 'Microsoft YaHei UI'

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._avatar_path = None
        self._avatar = QPixmap()
        self._cover_path = None
        self._cover = QPixmap()
        self._mvp_count = None
        self._gif_size = QSize()
        self._avatar_movie = None
        self._text = ('', '', '')
        self._font_family = ''
        self._palette = PALETTES['CT']
        self._last_update_ms = None
        self._panel_cache_key = None
        self._panel_background = QPixmap()
        self._panel_details = QPixmap()
        self._panel_award = QPixmap()
        self._award_cache_key = None
        self._artwork_signature = None
        self._ease = QEasingCurve(QEasingCurve.Type.InOutCubic)
        self._animation = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=self.INTRO_MS)
        self._animation.setCurrentTime(self.INTRO_MS)
        self._animation.valueChanged.connect(self._update_animation_frame)
        self._animation.finished.connect(self.playback_finished)

    def sizeHint(self):
        return QSize(self.WIDTH, self.HEIGHT)

    def play(self, duration_ms):
        self.stop()
        self._last_update_ms = None
        self._animation.setCurrentTime(0)
        self._animation.setDuration(duration_ms)
        self._animation.start()
        self.update()

    def stop(self):
        self._animation.stop()
        self._stop_avatar_movie()

    def is_playing(self):
        return self._animation.state() == QVariantAnimation.State.Running

    def _pixel_scale(self):
        return normalized_scale(min(self.width() / self.WIDTH, self.height() / self.HEIGHT)
                                * self.devicePixelRatioF())

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)

    def set_content(self, avatar, name, music, award, team='CT', font_family='', music_cover='', mvp_count=None):
        count = mvp_count if type(mvp_count) is int and mvp_count >= 0 else None
        if count != self._mvp_count:
            self._panel_cache_key = None
        self._mvp_count = count
        text = (award, name, music)
        palette = PALETTES.get(team, PALETTES['CT'])
        signature = artwork_signature(avatar, music_cover)
        if (signature, name, music, font_family, palette) != (
                self._artwork_signature, self._text[1], self._text[2], self._font_family, self._palette):
            self._panel_cache_key = None
        if (award, font_family, palette) != (self._text[0], self._font_family, self._palette):
            self._award_cache_key = None
        assets_changed = signature != self._artwork_signature
        if avatar != self._avatar_path or assets_changed:
            self._load_avatar(avatar)
        if music_cover != self._cover_path or assets_changed:
            self._cover_path = music_cover
            self._cover = QPixmap.fromImage(self._artwork_reader(music_cover, 128).read()) if music_cover else QPixmap()
        self._artwork_signature = signature
        self._text = text
        self._font_family = font_family
        self._palette = palette
        self.setAccessibleName(' · '.join(self._text) + (f' · 本地 MVP {count}' if count is not None else ''))
        self.update()

    def _load_avatar(self, path):
        self._stop_avatar_movie()
        self._avatar_path = path
        self._avatar = QPixmap()
        self._gif_size = QSize()
        if not path:
            return

        reader = self._artwork_reader(path, 256)
        is_gif = reader.format() == b'gif'
        image = reader.read()
        if not image.isNull():
            self._avatar = QPixmap.fromImage(image)
            if is_gif:
                self._gif_size = image.size()
                self._start_avatar_movie()

    @staticmethod
    def _artwork_reader(path, maximum):
        return artwork_reader(path, maximum)

    def _start_avatar_movie(self):
        if (not self._gif_size.isValid() or self._avatar_movie is not None or not self.isVisible()
                or self._animation.currentTime() < self.REVEAL_MS):
            return
        movie = QMovie(self._avatar_path, parent=self)
        movie.setCacheMode(QMovie.CacheNone)
        movie.setScaledSize(self._gif_size)
        movie.frameChanged.connect(self._update_avatar_frame)
        self._avatar_movie = movie
        movie.start()

    def _stop_avatar_movie(self):
        if self._avatar_movie is not None:
            movie, self._avatar_movie = self._avatar_movie, None
            movie.stop()
            movie.setFileName('')
            movie.deleteLater()

    def _update_animation_frame(self, _):
        if not self.isVisible():
            return
        self._start_avatar_movie()
        elapsed = self._animation.currentTime()
        previous = self._last_update_ms
        if (previous is None or elapsed < self.INTRO_MS or previous < self.INTRO_MS
                or elapsed // self.MOSAIC_INTERVAL_MS != previous // self.MOSAIC_INTERVAL_MS):
            self._last_update_ms = elapsed
            self.update()

    def _update_avatar_frame(self, _):
        # While the banner is animating, its regular updates present the latest GIF frame too.
        if not self.is_playing():
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._last_update_ms = None
        self._start_avatar_movie()

    def hideEvent(self, event):
        self._stop_avatar_movie()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        scale = min(self.width() / self.WIDTH, self.height() / self.HEIGHT)
        painter.translate((self.width() - self.WIDTH * scale) / 2, (self.height() - self.HEIGHT * scale) / 2)
        painter.scale(scale, scale)

        elapsed = self._animation.currentTime()
        if elapsed >= self.REVEAL_MS:
            self._draw_panel(painter, elapsed, scale * self.devicePixelRatioF())
        if elapsed < self.INTRO_MS:
            spread = self._ease.valueForProgress(min(1, elapsed / self.EXPAND_MS))
            width = max(1, self.WIDTH * spread)
            reveal = max(0, (elapsed - self.REVEAL_MS) / (self.INTRO_MS - self.REVEAL_MS))
            painter.setOpacity(1 - self._ease.valueForProgress(reveal))
            self._draw_band(painter, (self.WIDTH - width) / 2, width, '#fcfcfa', 255)

    def _draw_panel(self, painter, elapsed, pixel_scale):
        pixel_scale = normalized_scale(pixel_scale)
        if self._panel_cache_key != pixel_scale:
            self._cache_panel(pixel_scale)
        rect = QRectF(0, 0, self.WIDTH, self.HEIGHT)
        source = QRectF(self._panel_background.rect())
        painter.drawPixmap(rect, self._panel_background, source)
        self._draw_mosaic(painter, elapsed)
        if self._gif_size.isValid():
            self._draw_avatar(painter)
        painter.drawPixmap(rect, self._panel_details, source)
        if self._award_cache_key != pixel_scale:
            self._panel_award = QPixmap(self._panel_background.size())
            self._panel_award.fill(Qt.transparent)
            with QPainter(self._panel_award) as award_painter:
                award_painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                award_painter.scale(pixel_scale, pixel_scale)
                self._draw_award(award_painter)
            self._award_cache_key = pixel_scale
        painter.drawPixmap(rect, self._panel_award, source)

    def _cache_panel(self, pixel_scale):
        size = QSize(ceil(self.WIDTH * pixel_scale), ceil(self.HEIGHT * pixel_scale))
        self._panel_background = QPixmap(size)
        self._panel_details = QPixmap(size)
        for layer in (self._panel_background, self._panel_details):
            layer.fill(Qt.transparent)
        with QPainter(self._panel_background) as painter:
            painter.scale(pixel_scale, pixel_scale)
            self._draw_band(painter, 0, self.WIDTH, self._palette.background, 244)
        with QPainter(self._panel_details) as painter:
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            painter.scale(pixel_scale, pixel_scale)
            if not self._gif_size.isValid():
                self._draw_avatar(painter)
            self._draw_details(painter)
        self._panel_cache_key = pixel_scale

    def _draw_mosaic(self, painter, elapsed):
        # Two moving waves light up clusters of squares on a fixed grid.
        seconds = elapsed / 1000
        phase_a = seconds * 3.7
        phase_b = seconds * 2.4
        tiles_by_alpha = {}
        for rect, offset_a, offset_b, variation, edge in MOSAIC_TILES:
            light = cos(offset_a - phase_a) * .55 + cos(offset_b + phase_b) * .31 + variation
            alpha = int(light * edge * 64)
            if alpha > 0:
                tiles_by_alpha.setdefault(alpha, []).append(rect)
        tile = QColor(self._palette.mosaic)
        painter.setPen(Qt.NoPen)
        for alpha, rects in tiles_by_alpha.items():
            tile.setAlpha(alpha)
            painter.setBrush(tile)
            painter.drawRects(rects)
