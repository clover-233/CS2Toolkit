"""GIF icon settings shared by the settings page and game overlay."""
import math


def _integer(value, default):
    try:
        return int(value) if not isinstance(value, bool) else default
    except (TypeError, ValueError, OverflowError):
        return default


def kill_icon_offsets(visual):
    """Migrate the old bottom distance without rewriting deliberate settings."""
    x = _integer(visual.get('kill_icon_offset_x'), 0)
    legacy_y = 100 - _integer(visual.get('kill_icon_bottom'), 100)
    y = _integer(visual.get('kill_icon_offset_y'), legacy_y)
    return max(-8192, min(8192, x)), max(-8192, min(8192, y))


def kill_icon_geometry(width, height, icon_width, icon_height, offset_x=0, offset_y=0):
    w = max(1, min(8192, _integer(icon_width, 120)))
    h = max(1, min(8192, _integer(icon_height, 120)))
    x = (width-w)//2 + _integer(offset_x, 0)
    y = height-h-100 + _integer(offset_y, 0)
    return max(0, min(max(0, width-w), x)), max(0, min(max(0, height-h), y)), w, h


def gif_max_duration_ms(visual):
    """Keep imported durations finite and within the editable 0.1–30 s range."""
    value = visual.get('kill_icon_gif_max_seconds', 3.0)
    try:
        seconds = float(value) if not isinstance(value, bool) else 3.0
    except (TypeError, ValueError):
        seconds = 3.0
    if not math.isfinite(seconds):
        seconds = 3.0
    return round(min(30.0, max(.1, seconds))*1000)


def apply_gif_size_default(visual, selected_path=None):
    """Promote an untouched legacy default, preserving deliberate sizes."""
    if visual.get('kill_icon_size_customized'):
        return False
    if (visual.get('kill_icon_width', 120), visual.get('kill_icon_height', 120)) != (120, 120):
        return False
    if selected_path is not None:
        paths = [selected_path]
    else:
        paths = [visual.get('kill_icon_path', '')]
        if visual.get('kill_icon_is_advanced'):
            icons = visual.get('kill_icons_1_5', [])
            if isinstance(icons, list):
                paths.extend(icon.get('path', '') for icon in icons[:50] if isinstance(icon, dict))
    if not any(isinstance(path, str) and path.lower().endswith('.gif') for path in paths):
        return False
    visual['kill_icon_width'] = visual['kill_icon_height'] = 320
    return True
