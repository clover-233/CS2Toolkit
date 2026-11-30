"""Local, bundled image/audio choices; no external program is required to play."""
import json
from functools import lru_cache
from pathlib import Path, PurePosixPath

STYLE_NAMES = {'apex': 'Apex 英雄', 'battlefield1': '战地 1', 'battlefield4': '战地 4',
               'battlefield5': '战地 5', 'battlefield2042': '战地 2042', 'crossfire': '穿越火线',
               'csol': '反恐精英 Online', 'deltaforce': '三角洲行动', 'valorant': '无畏契约',
               'modernwarfare2019': '使命召唤：现代战争', 'overwatch': '守望先锋',
               'pubg': '绝地求生', 'doubao': '豆包', 'dagoujiao': '大狗叫', 'custommodule': '自定义模块'}
EXTENSIONS = {'icon': {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.killfx'},
              'audio': {'.wav', '.mp3'}}


@lru_cache(maxsize=1)
def library_root():
    return Path(__file__).resolve().parents[1] / 'builtin_media'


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
    return {entry.get('id'): entry for entry in _validated(path, modified, size, kind)}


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
