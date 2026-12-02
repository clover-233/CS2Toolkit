"""Named custom kill-icon schemes.

The live custom settings stay in the visual dictionary (the runtime keeps reading
them unchanged).  Each named scheme stores a snapshot of those keys, and the
active scheme is copied into / out of the live snapshot on switch.
"""
from __future__ import annotations

import copy
import uuid

LIVE_EXCLUDED = {
    'kill_icon_scheme', 'kill_icon_builtin', 'kill_icon_custom_schemes',
    'kill_icon_custom_id', 'kill_icon_preset_name', 'kill_icon_enabled',
}
DEFAULT_NAME = '我的方案'


def _custom_key(key):
    return (key.startswith('kill_icon_') or key == 'kill_icons_1_5') and key not in LIVE_EXCLUDED


def capture_custom(visual):
    return {key: copy.deepcopy(value) for key, value in visual.items()
            if _custom_key(key)}


def default_custom():
    return {
        'kill_icon_path': '',
        'kill_icon_headshot_path': '',
        'kill_icon_is_advanced': False,
        'kill_icon_series': [],
        'kill_icons_1_5': [],
        'kill_icon_width': 120,
        'kill_icon_height': 120,
        'kill_icon_offset_x': 0,
        'kill_icon_offset_y': 0,
        'kill_icon_gif_max_seconds': 3.0,
        'kill_icon_size_customized': False,
    }


def _clean_name(value, fallback):
    name = value.strip()[:40] if isinstance(value, str) else ''
    return name or fallback


def _entries(visual):
    entries = visual.get('kill_icon_custom_schemes')
    if not isinstance(entries, list):
        entries = []
    cleaned = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('settings'), dict):
            continue
        entry_id = entry.get('id')
        if not isinstance(entry_id, str) or not entry_id:
            entry_id = uuid.uuid4().hex
        cleaned.append({'id': entry_id,
                        'name': _clean_name(entry.get('name'), DEFAULT_NAME),
                        'settings': copy.deepcopy(entry['settings'])})
    return cleaned


def _apply(visual, settings):
    for key in list(visual):
        if _custom_key(key):
            visual.pop(key, None)
    visual.pop('kill_icon_preset_name', None)
    visual.update(copy.deepcopy(default_custom()))
    safe = {key: value for key, value in settings.items()
            if _custom_key(key)}
    visual.update(copy.deepcopy(safe))
    visual['kill_icon_scheme'] = 'custom'


def ensure_schemes(visual):
    """Create the first scheme from the live snapshot and keep it in sync."""
    entries = _entries(visual)
    active = visual.get('kill_icon_custom_id')
    if not entries:
        entry = {'id': uuid.uuid4().hex, 'name': DEFAULT_NAME,
                 'settings': capture_custom(visual)}
        entries = [entry]
        active = entry['id']
    if not any(entry['id'] == active for entry in entries):
        entry = {'id': uuid.uuid4().hex, 'name': DEFAULT_NAME,
                 'settings': capture_custom(visual)}
        entries.append(entry)
        active = entry['id']
    for entry in entries:
        if entry['id'] == active:
            entry['settings'] = capture_custom(visual) if visual.get('kill_icon_scheme') != 'builtin' else entry['settings']
            break
    visual['kill_icon_custom_schemes'] = entries
    visual['kill_icon_custom_id'] = active
    return active


def scheme_entries(visual):
    ensure_schemes(visual)
    return copy.deepcopy(visual.get('kill_icon_custom_schemes', []))


def active_scheme_id(visual):
    return ensure_schemes(visual)


def sync_active(visual):
    """Write the live custom snapshot back into the active named scheme."""
    ensure_schemes(visual)
    active = visual.get('kill_icon_custom_id')
    for entry in visual.get('kill_icon_custom_schemes', []):
        if entry.get('id') == active:
            entry['settings'] = capture_custom(visual)
            return active
    return active


def activate(visual, scheme_id):
    entries = _entries(visual)
    entry = next((item for item in entries if item['id'] == scheme_id), None)
    if entry is None:
        raise ValueError('Unknown custom kill-icon scheme')
    visual['kill_icon_custom_schemes'] = entries
    visual['kill_icon_custom_id'] = scheme_id
    _apply(visual, entry['settings'])
    return scheme_id


def add(visual, name=None, settings=None):
    entries = _entries(visual)
    fallback = f'自定义方案 {len(entries) + 1}'
    entry = {'id': uuid.uuid4().hex,
             'name': _clean_name(name, fallback),
             'settings': copy.deepcopy(settings if isinstance(settings, dict) else default_custom())}
    entries.append(entry)
    visual['kill_icon_custom_schemes'] = entries
    activate(visual, entry['id'])
    return entry['id']


def rename(visual, scheme_id, name):
    entries = _entries(visual)
    entry = next((item for item in entries if item['id'] == scheme_id), None)
    if entry is None:
        raise ValueError('Unknown custom kill-icon scheme')
    entry['name'] = _clean_name(name, entry['name'])
    visual['kill_icon_custom_schemes'] = entries
    return entry['name']
