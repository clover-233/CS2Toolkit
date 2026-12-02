"""Bounded, on-demand native kill animations. Workers only create QImages.

The event path performs small stat/cache lookups, never image decoding or frame
generation. A cold request queues work and returns None; its caller may keep the
game's default effect. Completion populates the cache, never a widget.
"""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import math
import time
from pathlib import Path
from threading import RLock

from PySide6.QtCore import QBuffer, QIODevice, QRectF, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter, QColor

from app.logic import builtin_media

MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_PIXELS = 32 * 1024 * 1024
MAX_FRAMES = 30
MAX_CANVAS = 512
RAW_IMAGES = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}


def _stat(path):
    try:
        value = path.stat()
        return value.st_size, value.st_mtime_ns, value.st_ctime_ns, value.st_ino
    except OSError:
        return None


def _size(size):
    if isinstance(size, QSize):
        width, height = size.width(), size.height()
    else:
        width, height = size
    width, height = max(1, int(width)), max(1, int(height))
    ratio = min(1., MAX_CANVAS / max(width, height))
    return max(1, round(width * ratio)), max(1, round(height * ratio))


def _integer(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Invalid animation number')
    return max(low, min(high, int(value)))


def _read_bounded(path, limit):
    with path.open('rb') as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise ValueError('Built-in effect resource exceeds its budget')
    return value


@dataclass(frozen=True)
class PreparedEffect:
    key: str
    frames: tuple
    duration_ms: int
    source: Path
    source_signature: tuple
    dependencies: tuple = ()
    frame_durations_ms: tuple = ()

    @property
    def byte_count(self):
        return sum(frame.sizeInBytes() for frame in self.frames)


def render_effect(path, size, root=None):
    """Decode and paint one effect off the GUI thread (no pixmaps/widgets)."""
    description = _read_bounded(Path(path), 16384)
    document = json.loads(description)
    if not isinstance(document, dict) or document.get('version') != 1:
        raise ValueError('Unsupported built-in effect')
    animation = document.get('animation')
    if not isinstance(animation, dict) or animation.get('type') not in {'pop', 'slide', 'pulse', 'atlas', 'layers', 'native'}:
        raise ValueError('Unsupported built-in animation')
    root = Path(root or builtin_media.library_root()).resolve()
    if animation['type'] == 'native':
        from .native_effect_profiles import render_native
        return render_native(document, description, size, root)
    if animation['type'] == 'layers':
        return _render_layers(document, description, size, root)
    # Descriptors may be exported elsewhere, but their sources can ONLY be raw
    # images from this fixed bundled catalog. Never follow another descriptor.
    image_id = document.get('image_id')
    entry = next((entry for entry in builtin_media.catalog_entries('icon', root)
                  if entry.get('id') == image_id and Path(entry.get('file', '')).suffix.lower() in RAW_IMAGES), None)
    if entry is None:
        raise ValueError('Unknown built-in source image')
    source = builtin_media.media_path(entry, root)
    source_signature = _stat(source)
    encoded = _read_bounded(source, MAX_SOURCE_BYTES)
    buffer = QBuffer(); buffer.setData(encoded); buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    dimensions = reader.size()
    if not dimensions.isValid() or dimensions.width() * dimensions.height() > MAX_SOURCE_PIXELS:
        raise ValueError('Built-in image exceeds its pixel budget')
    if animation['type'] != 'atlas' and max(dimensions.width(), dimensions.height()) > 2048:
        reader.setScaledSize(dimensions.scaled(QSize(2048, 2048), Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError('Built-in image cannot be decoded')
    width, height = _size(size)
    duration = _integer(animation.get('duration_ms', 800), 100, 3000)
    fps = _integer(animation.get('fps', 24), 1, 30)
    count = min(MAX_FRAMES, max(2, math.ceil(duration * fps / 1000)))
    kind = animation['type']
    columns = rows = source_frames = 1
    if kind == 'atlas':
        columns = _integer(animation.get('columns', 1), 1, 128)
        rows = _integer(animation.get('rows', 1), 1, 128)
        if columns > image.width() or rows > image.height():
            raise ValueError('Atlas cells have no pixels')
        source_frames = _integer(animation.get('frames', columns * rows), 1, columns * rows)
        count = min(MAX_FRAMES, source_frames)
    frames = []
    for index in range(count):
        progress = index / max(1, count - 1)
        opacity = min(1., .35 + progress * 6) * min(1., (1 - progress) * 5 + .12)
        scale, offset_y = 1., 0.
        if kind == 'pop':
            scale = .55 + .55 * min(1., progress * 4) - .10 * min(1., max(0., progress - .25) / .35)
        elif kind == 'slide':
            offset_y = height * .22 * (1 - min(1., progress * 4))
        elif kind == 'pulse':
            scale = .92 + .08 * math.sin(progress * math.pi * 2)
        else:
            opacity = 1.
        frame = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        frame.fill(Qt.transparent)
        source_rect = QRectF(0, 0, image.width(), image.height())
        if kind == 'atlas':
            cell_width, cell_height = image.width() / columns, image.height() / rows
            cell = round(index * (source_frames-1) / max(1, count-1))
            source_rect = QRectF((cell % columns) * cell_width, (cell // columns) * cell_height,
                                 cell_width, cell_height)
        fit = min(width / source_rect.width(), height / source_rect.height()) * scale
        drawn_width, drawn_height = source_rect.width() * fit, source_rect.height() * fit
        target = QRectF((width - drawn_width) / 2, (height - drawn_height) / 2 + offset_y,
                       drawn_width, drawn_height)
        painter = QPainter(frame)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setOpacity(opacity)
        painter.drawImage(target, image, source_rect)
        painter.end()
        frames.append(frame)
    digest = hashlib.sha256(description + b'\0' + encoded + str((source, width, height)).encode()).hexdigest()
    return PreparedEffect(digest, tuple(frames), duration, source, source_signature)


def _render_layers(document, description, size, root):
    """Compose a complete badge from bounded, catalog-owned layers off thread."""
    layers = document.get('layers')
    if not isinstance(layers, list) or not 1 <= len(layers) <= 20:
        raise ValueError('Invalid composition layers')
    animation = document['animation']
    duration = _integer(animation.get('duration_ms', 1800), 100, 3000)
    fps = _integer(animation.get('fps', 20), 1, 30)
    count = min(MAX_FRAMES, max(2, math.ceil(duration * fps / 1000)))
    width, height = _size(size)
    images, sources, signatures, specifications = {}, [], [], []
    encoded_bytes = decoded_bytes = 0
    digest = hashlib.sha256(description + str((width, height)).encode())
    for layer in layers:
        if not isinstance(layer, dict):
            raise ValueError('Invalid composition layer')
        identity = layer.get('image_id')
        image_key = identity, layer.get('tint')
        entry = builtin_media.find_entry('icon', identity, root)
        if entry is None or Path(entry.get('file', '')).suffix.lower() not in RAW_IMAGES:
            raise ValueError('Composition requires a bundled raw image')
        source = builtin_media.media_path(entry, root)
        if image_key not in images:
            signature = _stat(source)
            encoded = _read_bounded(source, MAX_SOURCE_BYTES)
            encoded_bytes += len(encoded)
            if encoded_bytes > 48 * 1024 * 1024:
                raise ValueError('Composition exceeds its source budget')
            buffer = QBuffer(); buffer.setData(encoded); buffer.open(QIODevice.ReadOnly)
            reader = QImageReader(buffer); reader.setAutoTransform(True)
            dimensions = reader.size()
            if not dimensions.isValid() or dimensions.width()*dimensions.height() > MAX_SOURCE_PIXELS:
                raise ValueError('Composition image exceeds its pixel budget')
            projected_bytes = dimensions.width()*dimensions.height()*4
            if decoded_bytes + projected_bytes > 96 * 1024 * 1024:
                raise ValueError('Composition exceeds its decode budget')
            image = reader.read()
            if image.isNull():
                raise ValueError('Composition image cannot be decoded')
            if layer.get('tint'):
                colour = QColor(layer['tint'])
                if not colour.isValid():
                    raise ValueError('Invalid layer tint')
                image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
                painter = QPainter(image)
                painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
                painter.fillRect(image.rect(), colour); painter.end()
            images[image_key] = image
            decoded_bytes += image.sizeInBytes()
            sources.append(source); signatures.append(signature)
            digest.update(str(source).encode()); digest.update(encoded)
        image = images[image_key]
        rect = layer.get('rect', [0, 0, 1, 1])
        if (not isinstance(rect, list) or len(rect) != 4 or any(
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                or abs(value) > 4 for value in rect) or rect[2] <= 0 or rect[3] <= 0):
            raise ValueError('Invalid layer rectangle')
        atlas = layer.get('atlas', {})
        columns = _integer(atlas.get('columns', 1), 1, 128)
        rows = _integer(atlas.get('rows', 1), 1, 128)
        cells = _integer(atlas.get('frames', columns*rows), 1, columns*rows)
        if columns > image.width() or rows > image.height():
            raise ValueError('Layer cells have no pixels')
        specifications.append((layer, image, rect, columns, rows, cells))
    frames = []
    for index in range(count):
        progress = index / max(1, count-1)
        elapsed = progress * duration
        scale = .8 + .2 * min(1., progress*6)
        opacity = min(1., .35+progress*8) * min(1., (1-progress)*6)
        frame = QImage(width, height, QImage.Format_ARGB32_Premultiplied); frame.fill(Qt.transparent)
        painter = QPainter(frame); painter.setRenderHint(QPainter.SmoothPixmapTransform)
        for layer, image, rect, columns, rows, cells in specifications:
            alpha = opacity
            if layer.get('fade_ms'):
                fade_ms = _integer(layer['fade_ms'], 1, 3000)
                alpha *= max(0., 1-elapsed/fade_ms)
            if alpha <= 0:
                continue
            painter.setOpacity(alpha)
            painter.setCompositionMode(QPainter.CompositionMode_Plus if layer.get('blend') == 'add'
                                       else QPainter.CompositionMode_SourceOver)
            cell = min(cells-1, round(progress*(cells-1)))
            source_rect = QRectF((cell % columns)*image.width()/columns, (cell//columns)*image.height()/rows,
                                 image.width()/columns, image.height()/rows)
            x, y, w, h = rect
            target_width, target_height = w*width, h*height
            fit = min(target_width/source_rect.width(), target_height/source_rect.height())
            drawn_w, drawn_h = source_rect.width()*fit*scale, source_rect.height()*fit*scale
            painter.drawImage(QRectF((x+w/2)*width-drawn_w/2, (y+h/2)*height-drawn_h/2, drawn_w, drawn_h),
                              image, source_rect)
        painter.end(); frames.append(frame)
    return PreparedEffect(digest.hexdigest(), tuple(frames), duration, sources[0], signatures[0],
                          tuple(zip(sources[1:], signatures[1:])))


class EffectCache:
    """Single worker, bounded work queue and image LRU shared by all labels."""
    def __init__(self, root=None, max_bytes=MAX_CACHE_BYTES, max_pending=8):
        self.root = Path(root) if root is not None else None
        self.max_bytes = max(0, min(MAX_CACHE_BYTES, int(max_bytes)))
        self.max_pending = max(1, min(8, int(max_pending)))
        self._lock = RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='killfx')
        self._frames = OrderedDict()
        self._aliases = OrderedDict()
        self._failed = OrderedDict()
        self._pending = {}
        self._bytes = 0
        self._closed = False

    def request(self, path, size):
        """Return warm frames, otherwise enqueue once and return None promptly."""
        try:
            path = Path(path).absolute()
            if path.suffix.lower() != '.killfx':
                return None
            size = _size(size)
            signature = _stat(path)
            if signature is None or signature[0] > 16384:
                return None
        except (OSError, ValueError, TypeError, OverflowError):
            return None
        request = str(path), size
        with self._lock:
            if self._closed:
                return None
            alias = self._aliases.get(request)
            if alias is not None and alias[0] == signature:
                prepared = self._frames.get(alias[1])
                if (prepared is not None and _stat(prepared.source) == prepared.source_signature
                        and all(_stat(path) == stamp for path, stamp in prepared.dependencies)):
                    self._frames.move_to_end(alias[1])
                    self._aliases.move_to_end(request)
                    return prepared
            failed = self._failed.get(request)
            if ((failed and failed[0] == signature and time.monotonic() < failed[1]+2)
                    or request in self._pending
                    or len(self._pending) >= self.max_pending):
                return None
            future = self._executor.submit(render_effect, path, size, self.root)
            self._pending[request] = future
            future.add_done_callback(lambda done: self._completed(request, signature, done))
            return None

    def preparation(self, path, size):
        """Reuse an existing render for consumers that need its Future."""
        prepared = self.request(path, size)
        if prepared is not None:
            future = Future()
            future.set_result(prepared)
            return future
        with self._lock:
            pending=self._pending.get((str(Path(path).absolute()), _size(size)))
            if pending is not None:
                return pending
            # Completion may have populated the cache and removed its Future
            # immediately after request() released the lock.
            prepared=self.request(path,size)
            if prepared is not None:
                future=Future();future.set_result(prepared)
                return future
            return self._pending.get((str(Path(path).absolute()), _size(size)))

    def _completed(self, request, signature, future):
        try:
            prepared = future.result()
        except Exception:
            prepared = None
        with self._lock:
            self._pending.pop(request, None)
            if self._closed:
                return
            if prepared is None or prepared.byte_count > self.max_bytes:
                self._failed[request] = (signature, time.monotonic())
                while len(self._failed) > 64:
                    self._failed.popitem(last=False)
                return
            if prepared.key not in self._frames:
                cost = prepared.byte_count
                while self._frames and self._bytes + cost > self.max_bytes:
                    key, old = self._frames.popitem(last=False)
                    self._bytes -= old.byte_count
                    self._aliases = OrderedDict((alias, value) for alias, value in self._aliases.items() if value[1] != key)
                self._frames[prepared.key] = prepared
                self._bytes += cost
            else:
                # A file may be touched without changing its pixels/hash. The
                # new metadata signature must replace the old cache record.
                self._frames[prepared.key] = prepared
            self._aliases[request] = signature, prepared.key
            self._aliases.move_to_end(request)
            while len(self._aliases) > 64:
                self._aliases.popitem(last=False)

    def prewarm(self, paths, size):
        # At most eight submissions per call; callers normally select <=5 icons.
        for index, path in enumerate(paths):
            if index >= self.max_pending:
                break
            self.request(path, size)

    def stats(self):
        with self._lock:
            return dict(bytes=self._bytes, items=len(self._frames), pending=len(self._pending))

    def shutdown(self, wait=False):
        with self._lock:
            self._closed = True
            self._frames.clear(); self._aliases.clear(); self._failed.clear()
            self._bytes = 0
        self._executor.shutdown(wait=wait, cancel_futures=True)


_cache = None


def effect_cache():
    global _cache
    if _cache is None:
        _cache = EffectCache()
    return _cache


def shutdown_effect_cache(wait=False):
    """Call on app shutdown; no worker callback can update a label."""
    global _cache
    cache, _cache = _cache, None
    if cache is not None:
        cache.shutdown(wait=wait)
