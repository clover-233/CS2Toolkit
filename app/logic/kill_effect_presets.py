"""Built-in paired effects overlay custom preferences without overwriting them."""
import copy
from pathlib import Path

from . import builtin_media as library
from .kill_icon_config import kill_icon_offsets

SETTINGS = ('kill_icon_width', 'kill_icon_height', 'kill_icon_offset_x', 'kill_icon_offset_y',
            'kill_icon_gif_max_seconds', 'kill_icon_size_customized')


def icon_entry(identity):
    entry = library.find_entry('icon', identity)
    if entry and entry.get('preset_id'):
        return library.find_entry('icon', entry['preset_id']) or entry
    return entry


def _path(identity, index=0):
    entry = library.find_entry('icon', identity)
    if entry is None:
        return ''
    if entry.get('series'):
        entry = library.find_entry('icon', entry['series'][min(index, len(entry['series'])-1)])
        if entry is None:
            return ''
    try:
        return str(library.media_path(entry))
    except (OSError, ValueError):
        return ''


def _headshot_path(identity,index=0):
    entry=icon_entry(identity) or {}
    if entry.get('style')=='crossfire':return ''
    series=entry.get('headshot_series',[])
    return _path(series[min(max(0,index),len(series)-1)]) if series else ''


def set_scheme(config, scheme):
    if scheme not in ('custom', 'builtin'):
        raise ValueError('Unknown kill-effect scheme')
    visual = dict(config.get('visual', {}))
    visual['kill_icon_scheme'] = scheme
    config.set('visual', visual)


def select_builtin_icon(config, entry, index=None):
    if not isinstance(entry, dict) or icon_entry(entry.get('id')) is None:
        raise ValueError('Unknown built-in icon')
    entry = icon_entry(entry['id'])
    visual = dict(config.get('visual', {}))
    builtin = copy.deepcopy(visual.get('kill_icon_builtin', {}))
    if not isinstance(builtin, dict):
        builtin = {}
    if not builtin.get('settings'):
        x, y = kill_icon_offsets(visual)
        defaults = dict(kill_icon_width=120, kill_icon_height=120, kill_icon_gif_max_seconds=3,
                        kill_icon_size_customized=False)
        builtin['settings'] = {key: visual.get(key, defaults.get(key, 0)) for key in SETTINGS}
        builtin['settings'].update(kill_icon_offset_x=x, kill_icon_offset_y=y)
        if (entry.get('file', '').endswith('.killfx') and not visual.get('kill_icon_size_customized')
                and visual.get('kill_icon_width', 120) == visual.get('kill_icon_height', 120) == 120):
            builtin['settings'].update(kill_icon_width=320, kill_icon_height=320)
    builtin.setdefault('icon_id', entry['id'])
    if index is None:
        builtin['icon_id'] = entry['id']
        builtin['advanced'] = False
    else:
        if type(index) is not int or not 0 <= index < 50:
            raise ValueError('Invalid kill slot')
        icons = builtin.get('icons_1_5', [])
        icons = list(icons[:50]) if isinstance(icons, list) else []
        icons += [None] * max(0, max(5, index+1)-len(icons))
        icons[index] = entry['id']
        builtin['icons_1_5'] = icons
        builtin['advanced'] = True
    visual['kill_icon_builtin'] = builtin
    visual['kill_icon_scheme'] = 'builtin'
    config.set('visual', visual)


def set_kill_option(visual, key, value):
    if visual.get('kill_icon_scheme') != 'builtin':
        visual[key] = value
        return
    builtin = visual.setdefault('kill_icon_builtin', {})
    if key == 'kill_icon_is_advanced':
        builtin['advanced'] = bool(value)
    else:
        builtin.setdefault('settings', {})[key] = value


def effective_kill_settings(visual):
    if visual.get('kill_icon_scheme') != 'builtin':
        return visual
    builtin = visual.get('kill_icon_builtin', {})
    if not isinstance(builtin, dict):
        builtin = {}
    result = dict(visual)
    settings = builtin.get('settings', {})
    if isinstance(settings, dict):
        result.update({key: settings[key] for key in SETTINGS if key in settings})
    result['kill_icon_path'] = _path(builtin.get('icon_id'))
    icons = builtin.get('icons_1_5', [])
    icons = icons if isinstance(icons, list) else []
    scheme = icon_entry(builtin.get('icon_id')) or {}
    # Migrate the old 'one badge repeated in every slot' choice without writing
    # over any explicit per-kill user overrides or custom preferences.
    advanced = bool(builtin.get('advanced')) and (any(icons) or not scheme.get('series'))
    result['kill_icon_is_advanced'] = advanced
    result['kill_icon_series'] = [_path(identity) for identity in scheme.get('series', [])] if not advanced else []
    result['kill_icon_path'] = _path(scheme.get('id', builtin.get('icon_id')))
    result['kill_icon_preset_name'] = scheme.get('name', '') if scheme.get('series') else ''
    result['kill_icon_headshot_path']=_headshot_path(scheme.get('id',builtin.get('icon_id')))
    result['kill_icon_headshot_disabled']=scheme.get('style')=='crossfire'
    result['kill_icon_headshot_series']=[_path(identity) for identity in scheme.get('headshot_series',[])] if not advanced and not result['kill_icon_headshot_disabled'] else []
    result['kill_icons_1_5'] = [{'path': _path(icons[i] if i < len(icons) and icons[i] else scheme.get('id', builtin.get('icon_id')), i),
                               'headshot_path': _headshot_path(icons[i] if i < len(icons) and icons[i] else scheme.get('id',builtin.get('icon_id')),i)}
                               for i in range(min(50, max(5, len(icons), len(scheme.get('series', [])))))]
    for index,slot in enumerate(result['kill_icons_1_5']):
        identity=icons[index] if index<len(icons) and icons[index] else builtin.get('icon_id')
        if (icon_entry(identity) or {}).get('style')=='crossfire':slot['headshot_disabled']=True
    return result


def builtin_audio_override(config, kill_count, *, headshot=False):
    visual = config.get('visual', {})
    if not isinstance(visual, dict) or visual.get('kill_icon_scheme') != 'builtin':
        return None
    builtin = visual.get('kill_icon_builtin', {})
    builtin = builtin if isinstance(builtin, dict) else {}
    index = max(0, min(9999, int(kill_count)-1))
    icons = builtin.get('icons_1_5', [])
    icons = icons if isinstance(icons, list) else []
    base = icon_entry(builtin.get('icon_id')) or {}
    selected_index = min(index, max(len(icons), len(base.get('series', [])), 1)-1)
    identity = (icons[selected_index] if builtin.get('advanced') and selected_index < len(icons)
                and icons[selected_index] else builtin.get('icon_id'))
    image = icon_entry(identity) or {}
    sounds = [entry for entry in library.catalog_entries('audio') if entry.get('style') == image.get('style')]
    if image.get('sound_pack'):
        sounds = [entry for entry in sounds if entry.get('pack') == image['sound_pack']]
    sounds.sort(key=lambda entry: ('special' in entry.get('pack', ''), entry.get('pack', ''), entry.get('file', '')))
    desired = image.get('audio_role') or f'kill_{index+1}'
    # Headshot artwork must not flatten the default dog's streak audio into
    # headshot.wav at every stage. The complete preset owns common/epic routing.
    sound = next((entry for entry in sounds if desired in entry.get('slots', [])), None)
    if sound is None and not image.get('audio_role'):
        numbered = [(int(role[5:]), entry) for entry in sounds for role in entry.get('slots', [])
                    if role.startswith('kill_') and role[5:].isdigit() and int(role[5:]) <= index+1]
        if numbered:
            highest = max(number for number, _ in numbered)
            sound = next(entry for number, entry in numbered if number == highest)
    sound = sound or next((entry for entry in sounds if 'kill_1' in entry.get('slots', [])), None)
    sound = sound or next((entry for entry in sounds if not entry.get('slots') or any(
        role.startswith('kill') for role in entry.get('slots', []))), None)
    volume = 50
    for event in config.get('gsi_events', []):
        if isinstance(event, dict) and event.get('event') == 'kill':
            try:
                volume = max(0, min(100, int(event.get('volume', 50))))
            except (ValueError, TypeError, OverflowError):
                pass
            break
    if sound is None:
        return '', volume  # No asset: keep CS2 sound, never substitute custom unexpectedly.
    try:
        return str(library.media_path(sound)), volume
    except (OSError, ValueError):
        return '', volume


def builtin_audio_rate(config, kill_count, *, headshot=False):
    """KillConfirm's default dog/Animals ramp: .5, 1, 1.5, 2; 5+ at 1."""
    visual = config.get('visual', {}) if config is not None else {}
    if not isinstance(visual, dict) or visual.get('kill_icon_scheme') != 'builtin':
        return 1.
    builtin = visual.get('kill_icon_builtin', {})
    if not isinstance(builtin, dict): return 1.
    identity = builtin.get('icon_id')
    icons = builtin.get('icons_1_5', [])
    if builtin.get('advanced') and isinstance(icons, list) and icons:
        identity = icons[min(max(0, int(kill_count)-1), len(icons)-1)] or identity
    entry = icon_entry(identity) or {}
    if entry.get('style') != 'dagoujiao': return 1.
    count = max(1, int(kill_count))
    return .5 + .5*(count-1) if count < 5 else 1.
