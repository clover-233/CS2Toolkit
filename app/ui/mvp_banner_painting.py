"""Shared raster drawing for visible banners and offscreen QImage preparation."""
from dataclasses import dataclass
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QImageReader, QLinearGradient
from app.logic.mvp_banner_layout import BANNER_WIDTH, BANNER_HEIGHT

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


AVATAR_RECT = QRectF(137, 13, 70, 70)
COVER_RECT = QRectF(184, 55, 28, 28)


def artwork_reader(path, maximum):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if max(size.width(), size.height()) > maximum:
        size.scale(maximum, maximum, Qt.KeepAspectRatio)
        reader.setScaledSize(size.expandedTo(QSize(1, 1)))
    return reader


class BannerPainting:
    WIDTH = BANNER_WIDTH
    HEIGHT = BANNER_HEIGHT
    BAND_TOP = 4
    BAND_HEIGHT = 88
    DEFAULT_FONT_FAMILY = 'Microsoft YaHei UI'

    def _draw_band(self, painter, left, width, color, alpha):
        gradient = QLinearGradient(left, 0, left + width, 0)
        color = QColor(color)
        for position, opacity in ((0, 0), (.15, alpha), (.85, alpha), (1, 0)):
            color.setAlpha(opacity)
            gradient.setColorAt(position, color)
        painter.fillRect(QRectF(left, self.BAND_TOP, width, self.BAND_HEIGHT), gradient)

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

        _, name, music = self._text
        self._draw_text(painter, QRectF(215, 34, 356, 27), name, 25, palette.name, True)
        count = getattr(self, '_mvp_count', None)
        self._draw_text(painter, QRectF(215, 60 if count is not None else 67, 356, 17), music, 13, palette.music)
        if count is not None:
            # The game's MVPMusicKitStatTrak is a separate line under the kit name.
            self._draw_text(painter, QRectF(215, 77, 356, 12), f'StatTrak™  MVP: {count:,}', 9, palette.music, True)

    @staticmethod
    def _draw_square_artwork(painter, rect, pixmap):
        side = min(pixmap.width(), pixmap.height())
        crop = QRectF((pixmap.width() - side) // 2, (pixmap.height() - side) // 2, side, side)
        if isinstance(pixmap, QImage):
            painter.drawImage(rect, pixmap, crop)
        else:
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

    def _draw_award(self, painter):
        palette = self._palette
        award = self._text[0]
        badge_font = self._font(15, True, 21)
        badge_width = min(356, QFontMetrics(badge_font).horizontalAdvance(award) + 14)
        painter.fillRect(QRectF(215, 12, badge_width, 21), QColor(palette.badge))
        self._draw_text(painter, QRectF(222, 12, badge_width - 14, 21), award, 15, palette.badge_text, True)

