"""One bounded, account-scoped banner cache prepared off the GUI thread.

Workers paint private QImages only; widgets, QPixmaps and GIF playback stay
on the GUI thread. See https://doc.qt.io/qt-6/threads-modules.html.
"""
from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path
import time

from PySide6.QtCore import QObject, QRunnable, QSize, QThreadPool, QTimer, Signal, Slot, Qt
from PySide6.QtGui import QImage, QPainter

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


def cache_key(owner, content, scale):
    return (owner, normalized_scale(scale), content.get('name', ''), content.get('music', ''),
            content.get('font_family', ''), artwork_signature(content.get('avatar', ''),
                                                            content.get('music_cover', '')))


@dataclass
class PreparedBanner:
    key: tuple
    avatar: QImage
    cover: QImage
    gif_size: QSize
    panels: dict
    render_ms: float

    @property
    def byte_size(self):
        return (self.avatar.sizeInBytes() + self.cover.sizeInBytes()
                + sum(image.sizeInBytes() for layers in self.panels.values() for image in layers))


def prepare_banner(key, content, scale):
    started = time.monotonic()
    painter_state = BannerPainting()
    avatar, is_gif = QImage(), False
    if content.get('avatar'):
        reader = artwork_reader(content['avatar'], 256)
        is_gif = reader.format() == b'gif'
        avatar = reader.read()
    cover = artwork_reader(content['music_cover'], 128).read() if content.get('music_cover') else QImage()
    gif_size = avatar.size() if is_gif and not avatar.isNull() else QSize()
    painter_state._avatar, painter_state._cover = avatar, cover
    painter_state._avatar_movie = None
    painter_state._font_family = content.get('font_family', '')
    painter_state._text = (content.get('award', 'MVP'), content.get('name', ''), content.get('music', ''))
    size = QSize(ceil(painter_state.WIDTH * scale), ceil(painter_state.HEIGHT * scale))
    panels = {}
    for team, palette in PALETTES.items():
        painter_state._palette = palette
        layers = [QImage(size, QImage.Format_ARGB32_Premultiplied) for _ in range(2)]
        for image in layers:
            image.fill(Qt.transparent)
        with QPainter(layers[0]) as painter:
            painter.scale(scale, scale)
            painter_state._draw_band(painter, 0, painter_state.WIDTH, palette.background, 244)
        with QPainter(layers[1]) as painter:
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            painter.scale(scale, scale)
            if not gif_size.isValid():
                painter_state._draw_avatar(painter)
            painter_state._draw_details(painter)
        # Prime the badge font and digits without freezing a previous round's award.
        scratch = QImage(size, QImage.Format_ARGB32_Premultiplied)
        scratch.fill(Qt.transparent)
        with QPainter(scratch) as painter:
            painter_state._draw_award(painter)
            painter.setFont(painter_state._font(15, True, 21))
            painter.drawText(0, 20, '0123456789')
        panels[team] = tuple(layers)
    return PreparedBanner(key, avatar, cover, gif_size, panels, (time.monotonic() - started) * 1000)


class _WorkerSignals(QObject):
    done = Signal(object, object)


class _PrepareWorker(QRunnable):
    def __init__(self, request):
        super().__init__()
        self.request = request
        self.signals = _WorkerSignals()

    def run(self):
        key, content, scale = self.request
        try:
            result = prepare_banner(key, content, scale)
        except Exception:
            result = None  # Visible rendering remains the fallback.
        self.signals.done.emit(key, result)


class MvpBannerCache(QObject):
    prepared = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ready = self._wanted = self._job = None
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._start)

    def request(self, owner, content, scale):
        if self._closed:
            return
        key = cache_key(owner, content, scale)
        self._wanted = (key, dict(content), key[1])
        if self._ready is not None and self._ready.key == key:
            return
        self._ready = None
        if self._job is None:
            self._timer.start(0)

    def lookup(self, owner, content, scale):
        if self._ready is not None and owner and self._ready.key == cache_key(owner, content, scale):
            return self._ready
        return None

    @Slot()
    def _start(self):
        if self._closed or self._job is not None or self._wanted is None:
            return
        self._job = _PrepareWorker(self._wanted)
        self._job.signals.done.connect(self._completed)
        QThreadPool.globalInstance().start(self._job, -1)

    @Slot(object, object)
    def _completed(self, key, result):
        self._job = None
        if self._closed or self._wanted is None:
            return
        wanted, content, scale = self._wanted
        current = cache_key(wanted[0], content, scale)
        if current != wanted:
            self._wanted = (current, content, scale)
        if key == current:
            self._ready = result
            if result is not None:
                self.prepared.emit()
        else:
            self._timer.start(0)

    def close(self):
        self._closed = True
        self.cancel()

    def cancel(self):
        self._timer.stop()
        self._ready = self._wanted = None
