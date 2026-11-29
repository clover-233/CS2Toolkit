from dataclasses import dataclass
from math import ceil, cos

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImageReader, QLinearGradient, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.logic.mvp_banner_layout import BANNER_HEIGHT, BANNER_WIDTH


@dataclass(frozen=True)
class BannerPalette:
    background: str
    mosaic: str
    avatar_border: str
    avatar_background: str
    badge: str
    badge_text: str
    name: str
    music: str


PALETTES = {
    'CT': BannerPalette(
        background='#132f42', mosaic='#92cbe9', avatar_border='#85b8ce', avatar_background='#153546',
        badge='#9bc7e5', badge_text='#17364e', name='#daf1ff', music='#b7d6e8',
    ),
    'T': BannerPalette(
        background='#463917', mosaic='#d7ad49', avatar_border='#b89850', avatar_background='#3b3016',
        badge='#edc362', badge_text='#35280e', name='#f4d280', music='#e6c477',
    ),
}


MOSAIC_STEP = BANNER_WIDTH / 36
MOSAIC_TILES = [
    (QRectF(column * MOSAIC_STEP + 1, 5 + row * MOSAIC_STEP,
            MOSAIC_STEP - 2, MOSAIC_STEP - 2),
     column * .37 + row * .73, column * .76 - row * 1.21,
     ((row * 53 + column * 37 + row * column * 17) % 29) / 29 * .34,
     min(1, (column + .5) / 5.4, (35.5 - column) / 5.4))
    for row in range(5) for column in range(36)
]
AVATAR_RECT = QRectF(137, 13, 70, 70)
COVER_RECT = QRectF(184, 55, 28, 28)


class MvpBanner(QWidget):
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
        self._gif_size = QSize()
        self._avatar_movie = None
        self._text = ('', '', '')
        self._font_family = ''
        self._palette = PALETTES['CT']
        self._last_update_ms = None
        self._panel_cache_key = None
        self._panel_background = QPixmap()
        self._panel_details = QPixmap()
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

    def set_content(self, avatar, name, music, award, team='CT', font_family='', music_cover=''):
        text = (award, name, music)
        palette = PALETTES.get(team, PALETTES['CT'])
        if (avatar, music_cover, text, font_family, palette) != (
                self._avatar_path, self._cover_path, self._text, self._font_family, self._palette):
            self._panel_cache_key = None
        if avatar != self._avatar_path:
            self._load_avatar(avatar)
        if music_cover != self._cover_path:
            self._cover_path = music_cover
            self._cover = QPixmap.fromImage(self._artwork_reader(music_cover, 128).read()) if music_cover else QPixmap()
        self._text = text
        self._font_family = font_family
        self._palette = palette
        self.setAccessibleName(' · '.join(self._text))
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
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if max(size.width(), size.height()) > maximum:
            size.scale(maximum, maximum, Qt.KeepAspectRatio)
            reader.setScaledSize(size.expandedTo(QSize(1, 1)))
        return reader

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

    def _draw_band(self, painter, left, width, color, alpha):
        gradient = QLinearGradient(left, 0, left + width, 0)
        color = QColor(color)
        for position, opacity in ((0, 0), (.15, alpha), (.85, alpha), (1, 0)):
            color.setAlpha(opacity)
            gradient.setColorAt(position, color)
        painter.fillRect(QRectF(left, self.BAND_TOP, width, self.BAND_HEIGHT), gradient)

    def _draw_panel(self, painter, elapsed, pixel_scale):
        if self._panel_cache_key != pixel_scale:
            self._cache_panel(pixel_scale)
        rect = QRectF(0, 0, self.WIDTH, self.HEIGHT)
        source = QRectF(0, 0, self.WIDTH * pixel_scale, self.HEIGHT * pixel_scale)
        painter.drawPixmap(rect, self._panel_background, source)
        self._draw_mosaic(painter, elapsed)
        if self._gif_size.isValid():
            self._draw_avatar(painter)
        painter.drawPixmap(rect, self._panel_details, source)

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

    def _draw_avatar(self, painter):
        palette = self._palette
        painter.fillRect(AVATAR_RECT.adjusted(-1, -1, 1, 1), QColor(palette.avatar_border))
        painter.fillRect(AVATAR_RECT, QColor(palette.avatar_background))
        avatar = self._avatar_movie.currentPixmap() if self._avatar_movie is not None else self._avatar
        if avatar.isNull():
            avatar = self._avatar
        if avatar.isNull():
            self._draw_text(painter, AVATAR_RECT, 'MVP', 20, palette.name, True, Qt.AlignCenter)
        else:
            self._draw_square_artwork(painter, AVATAR_RECT, avatar)

    def _draw_details(self, painter):
        palette = self._palette
        if not self._cover.isNull():
            painter.fillRect(COVER_RECT.adjusted(-1, -1, 1, 1), QColor(palette.avatar_background))
            self._draw_square_artwork(painter, COVER_RECT, self._cover)

        award, name, music = self._text
        badge_font = self._font(15, True, 21)
        badge_width = min(356, QFontMetrics(badge_font).horizontalAdvance(award) + 14)
        painter.fillRect(QRectF(215, 12, badge_width, 21), QColor(palette.badge))
        self._draw_text(painter, QRectF(222, 12, badge_width - 14, 21), award, 15, palette.badge_text, True)
        self._draw_text(painter, QRectF(215, 34, 356, 27), name, 25, palette.name, True)
        self._draw_text(painter, QRectF(215, 67, 356, 17), music, 13, palette.music)

    @staticmethod
    def _draw_square_artwork(painter, rect, pixmap):
        side = min(pixmap.width(), pixmap.height())
        crop = QRectF((pixmap.width() - side) // 2, (pixmap.height() - side) // 2, side, side)
        painter.drawPixmap(rect, pixmap, crop)

    def _font(self, size, bold, line_height=None):
        font = QFont(self.DEFAULT_FONT_FAMILY)
        if self._font_family and self._font_family != self.DEFAULT_FONT_FAMILY:
            font.setFamilies([self._font_family, self.DEFAULT_FONT_FAMILY])
        font.setPixelSize(size)
        font.setBold(bold)
        if self._font_family not in ('', self.DEFAULT_FONT_FAMILY) and line_height is not None:
            height = QFontMetrics(font).height()
            if height > line_height:
                font.setPixelSize(max(1, int(size * line_height / height)))
        return font

    def _draw_text(self, painter, rect, text, size, color, bold=False, alignment=Qt.AlignLeft | Qt.AlignVCenter):
        font = self._font(size, bold, rect.height())
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(rect, alignment, QFontMetrics(font).elidedText(text, Qt.ElideRight, int(rect.width())))
