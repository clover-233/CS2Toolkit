from math import isfinite

from PySide6.QtCore import QRect


BANNER_WIDTH = 640
BANNER_HEIGHT = 96
DEFAULT_MVP_BANNER_LAYOUT = {'center_x': 50.0, 'top': 26.0, 'width': 35.0}
MVP_BANNER_LAYOUT_RANGES = {'center_x': (0, 100), 'top': (0, 100), 'width': (10, 100)}


def normalize_mvp_banner_layout(value=None):
    value = value if isinstance(value, dict) else {}
    layout = DEFAULT_MVP_BANNER_LAYOUT.copy()
    for key, (minimum, maximum) in MVP_BANNER_LAYOUT_RANGES.items():
        percent = value.get(key)
        if type(percent) is int or (type(percent) is float and isfinite(percent)):
            layout[key] = round(min(maximum, max(minimum, percent)), 1)
    return layout


def mvp_banner_rect(viewport, layout):
    if viewport.isEmpty():
        return QRect()
    aspect = BANNER_HEIGHT / BANNER_WIDTH
    width = min(max(1, round(viewport.width() * layout['width'] / 100)), int(viewport.height() / aspect))
    height = max(1, round(width * aspect))
    left = round(viewport.width() * layout['center_x'] / 100 - width / 2)
    top = round(viewport.height() * layout['top'] / 100)
    left = min(max(0, left), viewport.width() - width)
    top = min(max(0, top), viewport.height() - height)
    return QRect(viewport.x() + left, viewport.y() + top, width, height)
