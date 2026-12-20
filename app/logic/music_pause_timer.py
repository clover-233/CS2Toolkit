"""Resolution-relative pause marks and timer motion; no game memory or OCR."""
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage


def pause_timer_region(geometry):
    x, y, width, height = geometry
    size = min(width, max(2, round(height*.18)))
    # At minimum safe zone the timer STARTS below 10% of the screen.
    return x+(width-size)//2, y, size, min(height, max(2, round(height*.15)))


@dataclass
class TimerView:
    kind: str = 'unknown'
    red: bool = False
    pattern: object = None
    layout_changed: bool = False
    clock_image: object = None
    pixel_seconds: int = None
    row_y: int = None


# Seven rows of five bits. The slashed zero in some custom HUD fonts is
# routinely dropped or read as a letter by Windows OCR.
_DIGITS = np.array([
    [14, 17, 19, 21, 25, 17, 14],
    [4, 12, 4, 4, 4, 4, 31],
    [14, 17, 1, 6, 8, 17, 31],
    [14, 17, 1, 6, 1, 17, 14],
    [3, 5, 9, 17, 31, 1, 1],
    [31, 16, 30, 1, 1, 17, 14],
    [6, 8, 16, 30, 17, 17, 14],
    [31, 17, 1, 2, 4, 4, 4],
    [14, 17, 17, 14, 17, 17, 14],
    [14, 17, 17, 15, 1, 2, 12],
])
_GLYPHS = (_DIGITS[:, :, None] & [16, 8, 4, 2, 1]) != 0


def _runs(bits):
    borders = np.diff(np.pad(bits.astype(np.int8), 1))
    return list(zip(np.flatnonzero(borders == 1), np.flatnonzero(borders == -1)))


@lru_cache(maxsize=128)
def _cell_centres(cells, size):
    # A low-resolution HUD may have been rasterised once at game resolution
    # and stretched again to a differently proportioned desktop window.
    centres = (np.arange(cells)+.5)/cells
    native = np.arange(cells, min(2*cells, size)+1)[:, None]
    positions = (np.floor(centres*native-1e-5)+.5)/native
    return np.unique((positions*size).astype(int), axis=0)


def _small_pixel_clock(line, spans):
    """Match one shared 19x7 M:SS grid, including separators and both dots."""
    h, w = line.shape
    if len(spans) != 4 or not 7 <= h <= 26:
        return None
    x, end = spans[0][0], spans[-1][1]
    width = int(end-x)
    if width < 19 or not 2.2*h <= width <= 3.65*h or abs(x+end-w) > max(4, .48*h):
        return None
    left, right = spans[1]
    if right-left > .12*width or len(_runs(line[:, left:right].any(axis=1))) != 2:
        return None
    ys, xs = _cell_centres(7, h), _cell_centres(19, width)
    grids = line[ys[:, None, :, None], x+xs[None, :, None, :]].reshape(-1, 7, 19)
    gaps = grids[:, :, [5, 7, 13]].sum(axis=(1, 2))
    dots = (grids[:, :, 6] != [0, 1, 1, 0, 0, 1, 1]).sum(axis=1)
    grids = grids[(gaps == 0) & (dots <= 1)]
    if not len(grids):
        return None
    glyphs = np.stack([grids[:, :, i:i+5] for i in (0, 8, 14)], axis=1)
    errors = (glyphs[:, :, None] != _GLYPHS).sum(axis=(3, 4))
    best = errors.min(axis=2)
    cost = best.sum(axis=1)
    index = cost.argmin()
    if cost[index] > 8 or best[index].max() > 4:
        return None
    # Equally good grids must agree on every digit, including the minute.
    matches = (errors[cost == cost[index]] == best[cost == cost[index], :, None]).any(axis=0)
    if (matches.sum(axis=1) != 1).any():
        return None
    minute, tens, units = map(int, matches.argmax(axis=1))
    return minute*60 + tens*10 + units if tens < 6 else None


def _pixel_digits(line):
    h, w = line.shape
    spans = _runs(line.any(axis=0))
    small = _small_pixel_clock(line, spans)
    if small is not None:
        return small
    if len(spans) not in (4, 5):
        return None
    if abs(spans[0][0]+spans[-1][1]-w) > h*.48:
        return None
    left, right = spans.pop(-3)
    dots = _runs(line[:, left:right].any(axis=1))
    if right-left > h*.30 or len(dots) != 2 or any(b-a < h*.09 for a, b in dots):
        return None
    # Sample cell centres and a second grid for unevenly scaled pixel rows.
    ys = np.stack(((np.arange(7)+.5)/7, [.03, .19, .32, .5, .62, .75, .95]))
    ys = (ys*h).astype(int)
    digits = []
    for left, right in spans:
        if not .52*h <= right-left <= .91*h:
            return None
        xs = left+((np.arange(5)+.5)*(right-left)/5).astype(int)
        samples = line[ys[:, :, None], xs]
        errors = (samples[:, None] != _GLYPHS).sum(axis=(2, 3)).min(axis=0)
        best = int(errors.argmin())
        if errors[best] > 3 or np.count_nonzero(errors == errors[best]) != 1:
            return None
        digits.append(best)
    minutes = digits[0] if len(digits) == 3 else digits[0]*10+digits[1]
    if minutes < 60 and digits[-2] < 6:
        return minutes*60 + digits[-2]*10 + digits[-1]
    return None


def timer_ink(image, white_floor=150):
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    rgb = np.frombuffer(rgba.constBits(), dtype=np.uint8).reshape(rgba.height(), rgba.width(), 4)[:, :, :3].astype(np.int16)
    r, g, b = rgb.transpose(2, 0, 1)
    white = (rgb.min(axis=2) >= white_floor) & (rgb.max(axis=2)-rgb.min(axis=2) <= 85)
    red = (r >= 115) & (r-g >= 65) & (r-b >= 50)
    return red, white


def pixel_clock_view(image):
    """Search only the centre of the timer panel, including lowered HUDs."""
    if image is None or image.isNull():
        return None
    h, mid = image.height(), image.width()//2
    radius = min(mid, round(h*.39))
    if radius < 10:
        return None
    band = image.copy(mid-radius, 0, 2*radius, h)
    red, white = timer_ink(band)
    for mask, colored in ((white, False), (red, True)):
        for top, end in _runs(mask.any(axis=1)):
            if max(7, .10*h) <= end-top <= .27*h and top < .65*h:
                seconds = _pixel_digits(mask[top:end])
                if seconds is not None:
                    return TimerView('clock', colored, seconds, pixel_seconds=seconds, row_y=int(top))
    # A 1-pixel stroke can split a row after bilinear stretching. Retry only
    # the full M:SS grid, not the general OCR or pause-bar classifiers.
    if (red.any() or white.any()) and h <= 120:
        wide = min(mid, round(h*.46))
        wide_red, soft = timer_ink(image.copy(mid-wide, 0, 2*wide, h), white_floor=110)
        for mask, colored in ((wide_red, True), (soft, False), (white, False)):
            for top, end in _runs(mask.any(axis=1)):
                if not max(7, .10*h) <= end-top <= .27*h or top > .79*h:
                    continue
                line = mask[top:end]
                seconds = _small_pixel_clock(line, _runs(line.any(axis=0)))
                if seconds is not None:
                    return TimerView('clock', colored, seconds, pixel_seconds=seconds, row_y=int(top))
    return None


def _components(mask):
    remaining = set(zip(*np.nonzero(mask)))
    groups = []
    while remaining:
        pending = [remaining.pop()]; points = []
        while pending:
            y, x = pending.pop(); points.append((y, x))
            for p in ((y-1, x), (y+1, x), (y, x-1), (y, x+1)):
                if p in remaining:
                    remaining.remove(p); pending.append(p)
        if len(points) >= 2:
            ys, xs = zip(*points)
            groups.append((min(xs), min(ys), max(xs)+1, max(ys)+1, len(points)))
    return groups


class TimerAnalyzer:
    def __init__(self):
        self.box = None
        self.size = None

    def reset(self):
        self.box = self.size = None

    @staticmethod
    def _bars(mask):
        height, width = mask.shape
        parts = _components(mask)
        large = [p for p in parts if p[3]-p[1] >= 5 and p[4] >= 6]
        if len(large) != 2:
            return False
        a, b = sorted(large)
        aw, ah, bw, bh = a[2]-a[0], a[3]-a[1], b[2]-b[0], b[3]-b[1]
        return bool(.15 <= aw/ah <= .65 and .15 <= bw/bh <= .65
            and a[4]/(aw*ah) >= .7 and b[4]/(bw*bh) >= .7
            and abs(ah-bh) <= max(2, ah*.2) and abs(aw-bw) <= max(2, aw*.3)
            and abs(a[1]-b[1]) <= max(2, ah*.15) and 1 <= b[0]-a[2] <= max(aw, bw)*1.6
            and abs((a[0]+b[2])/2-width/2) <= width*.15)

    @staticmethod
    def _lowered_clock(line):
        # Below the normal timer row, accept only centred M:SS with an
        # isolated two-dot colon. A wide score or pair of names is not enough.
        h, w = line.shape
        spans = _runs(line.any(axis=0))
        if len(spans) != 4 or abs(spans[0][0]+spans[-1][1]-w) > h*.5:
            return False
        left, right = spans.pop(1)
        dots = _runs(line[:, left:right].any(axis=1))
        return (right-left <= h*.35 and len(dots) == 2
                and all(.07*h <= end-start <= .45*h for start, end in dots)
                and all(.2*h <= b-a <= .95*h for a, b in spans))

    @staticmethod
    def _clock(mask):
        parts = _components(mask)
        if not parts:
            return False
        h = max(p[3] for p in parts)-min(p[1] for p in parts)
        # Tiny HUD digits may break into several strokes after rasterisation.
        major = [p for p in parts if p[3]-p[1] >= h*.4]
        dots = [p for p in parts if p[3]-p[1] <= max(4, h*.4) and p[2]-p[0] <= max(4, h*.4)]
        colon = any(abs((a[0]+a[2])-(b[0]+b[2])) <= 4
                    and h*.15 <= abs((a[1]+a[3]-b[1]-b[3])/2) <= h*.7
                    for i, a in enumerate(dots) for b in dots[i+1:])
        span = max(p[2] for p in parts)-min(p[0] for p in parts)
        # At small resolutions the colon can touch a neighbouring digit.
        # Keep recognising the centred, wide numeric line in that case.
        return bool(len(major) >= 2 and (colon or span >= h*1.25))

    def analyze(self, image):
        if image is None or image.isNull():
            return TimerView()
        changed = self.size is not None and self.size != (image.width(), image.height())
        if changed:
            self.box = None
        self.size = image.width(), image.height()
        pixel = pixel_clock_view(image)
        if pixel is not None:
            pixel.layout_changed = changed
            return pixel
        # Preserve aspect ratio; fixed minimum screen-pixel crops distorted
        # small HUD glyphs at 720x480 and with small hud_scaling values.
        w = max(8, round(image.width()*96/image.height()))
        red, white = timer_ink(image.scaled(w, 96, Qt.IgnoreAspectRatio, Qt.FastTransformation))
        # Retain the original top-row search. In the lower part of the safe
        # zone exclude portraits and require a stricter timer or bar shape.
        candidates = []
        mid, radius = w//2, min(w//2, 37)
        for mask, colored in ((red, True), (white, False)):
            centre = mask[:, mid-radius:mid+radius]
            for top, bottom in _runs(centre.any(axis=1)):
                top, bottom = int(top), int(bottom)
                if bottom <= 35 or top > 76 or not 6 <= bottom-top <= 26:
                    continue
                line = centre[top:bottom]
                if colored and self._bars(line):
                    label = 'bars'
                elif top <= 62 and self._lowered_clock(line):
                    label = 'clock'
                else:
                    continue
                margin = max(1, round((bottom-top)*.20))
                box = (mid-radius, top-margin, mid+radius, bottom+margin)
                candidates.append((top, box, colored, label))
        lowered = bool(candidates)
        for mask in (red, white):
            mask[:, :round(w*.16)] = False
            mask[:, round(w*.84):] = False
        for mask, colored in ((red, True), (white, False)):
            mask = mask[:35]
            if mask.mean() > .35:
                continue
            rows = np.flatnonzero(mask.sum(axis=1))
            if not len(rows):
                continue
            runs = np.split(rows, np.flatnonzero(np.diff(rows) > 3)+1)
            for run in runs:
                top, bottom = int(run[0]), int(run[-1])+1
                if not 5 <= bottom-top <= 35 or (lowered and bottom == 35):
                    continue
                line = mask[top:bottom]
                ys, xs = np.nonzero(line)
                if not len(xs) or abs((xs.min()+xs.max())/2-w/2) > w*.18:
                    continue
                label = 'bars' if colored and self._bars(line) else 'clock' if self._clock(line) else 'unknown'
                if label != 'unknown':
                    margin = max(1, round((bottom-top)*.20))
                    box = (round(w*.12), max(0, top-margin), round(w*.88), min(35, bottom+margin))
                    candidates.append((top, box, colored, label))
        if not candidates:
            return TimerView(layout_changed=changed)
        # Select by HUD position, never by red colour alone.
        row, chosen, is_red, kind = min(candidates, key=lambda item: item[0])
        if self.box is None or self.box[0] != chosen[0] or abs(self.box[1]-chosen[1]) > 8 or abs(self.box[3]-chosen[3]) > 8:
            changed |= self.box is not None
            self.box = chosen
        left, top, right, bottom = self.box
        mask = (red if is_red else white)[top:bottom, left:right]
        if not mask.any():
            # A tiny HUD mark can leave the cached crop before exceeding the
            # usual jitter threshold. Use the current, validated candidate.
            self.box = chosen
            changed = True
            left, top, right, bottom = chosen
            mask = (red if is_red else white)[top:bottom, left:right]
        raw = (mask.astype(np.uint8)*255).copy()
        glyph = QImage(raw.data, raw.shape[1], raw.shape[0], raw.shape[1], QImage.Format_Grayscale8).copy()
        # OCR needs a tight text line with a little breathing room. A wide
        # nearly-empty image causes Windows OCR to drop tiny HUD characters.
        ys, xs = np.nonzero(raw)
        text_pixels = np.pad(raw[ys.min():ys.max()+1, xs.min():xs.max()+1], 3).copy()
        clock_image = QImage(text_pixels.data, text_pixels.shape[1], text_pixels.shape[0],
                             text_pixels.shape[1], QImage.Format_Grayscale8).copy()
        glyph = glyph.scaled(64, 24, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        # QImage grayscale rows may be padded; width 64 is naturally aligned.
        pattern = np.frombuffer(glyph.constBits(), dtype=np.uint8).reshape(24, 64).copy().astype(np.float32)/255
        return TimerView(kind, is_red, pattern, bool(changed), clock_image,
                         row_y=round(row*image.height()/96))


def same_timer(a, b):
    if a is None or b is None:
        return False
    if isinstance(a, int) or isinstance(b, int):
        return isinstance(a, int) and isinstance(b, int) and a == b
    return bool(np.abs(a-b).sum()/max(1, np.maximum(a, b).sum()) < .065)


class PauseTimerDetector:
    def __init__(self):
        self.paused = False
        self.clear_observations()

    def clear_observations(self):
        self.reference = self.candidate = None
        self.still_since = self.candidate_at = None
        self.bars_since = None
        self.red_since = None
        self.verified_seconds = self.verified_at = None

    def suspend(self):
        # Hidden/obscured UI never ends an established pause.
        self.candidate = None; self.candidate_at = None; self.bars_since = None
        self.verified_seconds = self.verified_at = None
        if not self.paused:
            self.reference = None; self.still_since = None
            self.red_since = None

    def seed(self, paused):
        if paused != self.paused:
            self.paused = paused
            self.clear_observations()

    def needs_clock_verification(self, view, now):
        return (not self.paused and view.kind == 'clock' and view.red
                and not view.layout_changed
                and self.red_since is not None and now-self.red_since >= 3
                and same_timer(self.reference, view.pattern))

    def observe(self, view, now, clock_seconds=None):
        if view.layout_changed:
            self.clear_observations()
        if view.kind == 'bars' and view.red:
            self.reference = None; self.still_since = None
            self.red_since = None
            self.verified_seconds = self.verified_at = None
            if self.bars_since is None:
                self.bars_since = now
            if now-self.bars_since >= .25:
                self.paused = True
                return True
            return None
        self.bars_since = None
        if view.kind != 'clock':
            self.suspend()
            return None
        if self.reference is None:
            self.reference = view.pattern; self.still_since = now
            self.red_since = now if view.red else None
            return None
        if same_timer(self.reference, view.pattern):
            self.candidate = None; self.candidate_at = None
            if not view.red:
                self.red_since = None
                self.verified_seconds = self.verified_at = None
            elif self.red_since is None:
                self.red_since = now
            if self.paused:
                return None
            if self.red_since is not None and now-self.red_since >= 3:
                # A stationary red shape is only a candidate. Require two
                # actual M:SS reads to exclude a score/name/weapon HUD fragment.
                valid = isinstance(clock_seconds, int) and not isinstance(clock_seconds, bool) and 0 <= clock_seconds < 3600
                if valid:
                    if (clock_seconds == self.verified_seconds and self.verified_at is not None
                            and .4 <= now-self.verified_at <= 2):
                        self.paused = True
                        return True
                    self.verified_seconds, self.verified_at = clock_seconds, now
            return None
        self.verified_seconds = self.verified_at = None
        if self.candidate is None or not same_timer(self.candidate, view.pattern):
            self.candidate, self.candidate_at = view.pattern, now
            return None
        if now-self.candidate_at >= .35:
            self.reference = view.pattern; self.still_since = now
            self.red_since = now if view.red else None
            self.candidate = None; self.candidate_at = None
            if self.paused:
                self.paused = False
                return False
        return None
