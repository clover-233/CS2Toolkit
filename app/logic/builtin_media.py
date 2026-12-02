"""Local, bundled image/audio choices; no external program is required to play."""
import json
from functools import lru_cache
from pathlib import Path, PurePosixPath

STYLE_NAMES = {'apex': 'Apex 英雄', 'battlefield1': '战地 1', 'battlefield4': '战地 4',
               'battlefield5': '战地 5', 'battlefield2042': '战地 2042', 'crossfire': '穿越火线',
               'csol': '反恐精英 Online', 'deltaforce': '三角洲行动', 'valorant': '无畏契约',
               'modernwarfare2019': '使命召唤：现代战争', 'overwatch': '守望先锋',
               'pubg': '绝地求生', 'doubao': '豆包', 'dagoujiao': '大狗叫', 'custommodule': '无畏契约（自定义模块）'}
EXTENSIONS = {'icon': {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.killfx'},
              'audio': {'.wav', '.mp3'}}


_library_override = None


def set_library_root(path):
    global _library_override
    _library_override = Path(path) if path is not None else None


def library_root():
    return _library_override or Path(__file__).resolve().parents[1] / 'builtin_media'


def _relative(entry):
    kind, value = entry.get('kind'), entry.get('file', '')
    path = PurePosixPath(value)
    if (kind not in EXTENSIONS or not value or '\\' in value or ':' in value
            or path.is_absolute() or '..' in path.parts
            or path.parts[0] != ('icons' if kind == 'icon' else 'audio')
            or path.suffix.lower() not in EXTENSIONS[kind]):
        raise ValueError('Invalid built-in media path')
    return path


def catalog_entries(kind, root=None):
    if kind not in EXTENSIONS:
        raise ValueError('Unknown media kind')
    try:
        path = Path(root or library_root()) / 'catalog.json'
        stamp = path.stat()
        document = _catalog(str(path), stamp.st_mtime_ns, stamp.st_size)
        if document.get('version') != 1:
            return []
        return [dict(entry) for entry in _validated(str(path), stamp.st_mtime_ns, stamp.st_size, kind)]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def catalog_choices(kind, root=None):
    """User-facing schemes; textures remain addressable only by the renderer."""
    if kind != 'icon':
        return catalog_entries(kind, root)
    try:
        path = Path(root or library_root()) / 'catalog.json'
        stamp = path.stat()
        return [dict(entry) for entry in _presets(str(path), stamp.st_mtime_ns, stamp.st_size)]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


@lru_cache(maxsize=8)
def _presets(path, modified, size):
    document = _catalog(path, modified, size)
    raw = {entry['id']: entry for entry in _validated(path, modified, size, 'icon')}
    # Older imported libraries contain complete single images and no schemes.
    if 'presets' not in document:
        return tuple(raw.values())
    result = []
    for preset in document['presets']:
        if not isinstance(preset, dict):
            continue
        series = preset.get('series')
        if (not isinstance(series, list) or not 1 <= len(series) <= 50
                or any(not isinstance(identity, str) or identity not in raw for identity in series)
                or not isinstance(preset.get('id'), str)):
            continue
        # Derive the preview path from a validated member, never an arbitrary path.
        item=dict(preset, kind='icon', file=raw[series[0]]['file'], native_effect=True)
        heads=item.get('headshot_series')
        if heads is not None and (not isinstance(heads,list) or len(heads) not in (1,len(series))
                                  or any(not isinstance(identity,str) or identity not in raw for identity in heads)):
            item.pop('headshot_series',None)
        result.append(item)
    return tuple(result)


@lru_cache(maxsize=8)
def _catalog(path, modified, size):
    return json.loads(Path(path).read_text(encoding='utf-8'))


@lru_cache(maxsize=16)
def _validated(path, modified, size, kind):
    document = _catalog(path, modified, size)
    entries = []
    if document.get('version') != 1:
        return ()
    for entry in document.get('items', []):
        if not isinstance(entry, dict) or entry.get('kind') != kind:
            continue
        try:
            _relative(entry)
        except (ValueError, TypeError):
            continue
        entries.append(dict(entry))
    return tuple(entries)


@lru_cache(maxsize=16)
def _index(path, modified, size, kind):
    result = {entry.get('id'): entry for entry in _validated(path, modified, size, kind)}
    if kind == 'icon':
        result.update({entry['id']: entry for entry in _presets(path, modified, size)})
    return result


def find_entry(kind, identity, root=None):
    try:
        path = Path(root or library_root()) / 'catalog.json'
        stamp = path.stat()
        entry = _index(str(path), stamp.st_mtime_ns, stamp.st_size, kind).get(identity)
        return dict(entry) if entry else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def media_path(entry, root=None):
    root = library_root() if root is None else Path(root).resolve()
    path = (root / _relative(entry)).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError('Built-in media is missing or outside the library')
    return path
