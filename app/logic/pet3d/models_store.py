"""Store portable model copies in the application's writable user-data folder."""

from __future__ import annotations

import base64
import json
import mimetypes
import ntpath
import os
import shutil
from urllib.parse import unquote, urlsplit

MODEL_EXTENSIONS = ('.glb', '.gltf')
MAX_MODEL_BYTES = 256 * 1024 * 1024

# 测试或多实例场景可以覆盖模型目录。测试必须用它，否则会往用户真实的
# models 目录里写入/删除文件。
_override_dir = None
_configured_dir = None


def set_models_dir(path) -> None:
    """Override the models folder (``None`` restores the default)."""
    global _override_dir
    _override_dir = os.path.abspath(path) if path else None


def models_dir_override() -> str:
    return _override_dir or ''


def configure_models_root(work_dir) -> None:
    """Use ConfigManager.work_dir/models; test overrides retain precedence."""
    global _configured_dir
    _configured_dir = os.path.join(os.path.abspath(work_dir), 'models') if work_dir else None


def models_dir(create: bool = True) -> str:
    """Absolute path of the models folder that should be used right now."""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    directory = _override_dir or _configured_dir or os.path.join(base, 'CS2Toolkit', 'models')
    directory = os.path.abspath(directory)
    if create:
        os.makedirs(directory, exist_ok=True)
    return directory


def _read_bounded(path: str, limit: int = MAX_MODEL_BYTES) -> bytes:
    if os.path.getsize(path) > limit:
        raise ValueError('模型或资源文件大小超过上限（256 MiB）')
    with open(path, 'rb') as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError('模型或资源文件大小超过上限（256 MiB）')
    return data


def _portable_gltf(data: bytes, source_dir=None) -> bytes:
    """Embed local buffer/image URIs, or require existing data URIs for archives."""
    try:
        document = json.loads(data.decode('utf-8-sig'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('无法读取 .gltf JSON：%s' % exc) from exc
    if not isinstance(document, dict):
        raise ValueError('.gltf 内容必须为 JSON 对象')
    used_bytes = len(data)
    for section in ('buffers', 'images'):
        entries = document.get(section, [])
        if not isinstance(entries, list):
            raise ValueError('.gltf %s 必须为数组' % section)
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('.gltf %s 资源条目必须为对象' % section)
            uri = entry.get('uri')
            if uri is None:
                if section == 'buffers':
                    raise ValueError('自包含 .gltf 的 buffer 必须声明 data URI')
                continue  # Images may refer to a bufferView instead.
            if not isinstance(uri, str) or not uri:
                raise ValueError('.gltf 资源 URI 必须为非空字符串')
            if uri.lower().startswith('data:'):
                continue
            if source_dir is None:
                raise ValueError('配置包内的 .gltf 必须自包含，不能使用外部资源 URI：%s' % uri)
            parsed = urlsplit(uri)
            relative = unquote(uri).replace('\\', '/')
            if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                    or relative.startswith('/') or ntpath.splitdrive(relative)[0]
                    or '\x00' in relative):
                raise ValueError('不允许网络或绝对路径资源 URI：%s' % uri)
            root = os.path.realpath(source_dir)
            path = os.path.realpath(os.path.join(root, relative))
            try:
                contained = os.path.commonpath([root, path]) == root
            except ValueError:
                contained = False
            if not contained:
                raise ValueError('资源 URI 不能逃逸模型所在目录：%s' % uri)
            try:
                raw = _read_bounded(path, max(0, MAX_MODEL_BYTES - used_bytes))
            except OSError as exc:
                raise ValueError('无法读取模型资源 URI %s：%s' % (uri, exc)) from exc
            encoded = base64.b64encode(raw).decode('ascii')
            used_bytes += len(encoded)
            if used_bytes > MAX_MODEL_BYTES:
                raise ValueError('自包含模型大小超过上限（256 MiB）')
            mime = entry.get('mimeType') or mimetypes.guess_type(path)[0] or 'application/octet-stream'
            entry['uri'] = 'data:%s;base64,%s' % (mime, encoded)
    result = json.dumps(document, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(result) > MAX_MODEL_BYTES:
        raise ValueError('自包含模型大小超过上限（256 MiB）')
    return result


def model_path(name: str) -> str:
    """Absolute path for a model file name ('' when unknown)."""
    if not name:
        return ''
    candidate = os.path.join(models_dir(), os.path.basename(name))
    return candidate if os.path.isfile(candidate) else ''


def list_models() -> list:
    """Model file names found in the models folder, sorted for display."""
    directory = models_dir()
    try:
        names = [
            entry for entry in os.listdir(directory)
            if entry.lower().endswith(MODEL_EXTENSIONS)
            and os.path.isfile(os.path.join(directory, entry))
        ]
    except OSError:
        return []
    return sorted(names, key=lambda value: value.lower())


def import_model(source_path: str) -> str:
    """Copy ``source_path`` into the models folder and return its stored name.

    Raises ``OSError``/``ValueError`` with a readable message on failure so the
    UI can surface it directly.
    """
    source_path = os.fspath(source_path) if source_path else ''
    if not source_path or not os.path.isfile(source_path):
        raise ValueError('找不到要导入的模型文件')
    if not source_path.lower().endswith(MODEL_EXTENSIONS):
        raise ValueError('只支持 .glb / .gltf 模型文件')

    if source_path.lower().endswith('.gltf'):
        data = _portable_gltf(_read_bounded(source_path), os.path.dirname(os.path.abspath(source_path)))
    else:
        data = None
        if os.path.getsize(source_path) > MAX_MODEL_BYTES:
            raise ValueError('模型文件大小超过上限（256 MiB）')
    directory = models_dir()
    name = os.path.basename(source_path)
    target = os.path.join(directory, name)

    try:
        if os.path.abspath(source_path) == os.path.abspath(target):
            if data is not None:
                with open(target, 'wb') as handle:
                    handle.write(data)
            return name
    except OSError:
        pass

    stem, extension = os.path.splitext(name)
    counter = 2
    while os.path.exists(target):
        target = os.path.join(directory, '%s (%d)%s' % (stem, counter, extension))
        counter += 1

    if data is None:
        shutil.copy2(source_path, target)
    else:
        with open(target, 'wb') as handle:
            handle.write(data)
    return os.path.basename(target)


def delete_model(name: str) -> bool:
    """Remove a model from the models folder. Returns True when deleted."""
    path = model_path(name)
    if not path:
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def import_model_bytes(name: str, data: bytes) -> str:
    """Write ``data`` into the models folder under a non-clashing ``name``.

    Used by profile import: the archive already carries the model bytes, so the
    file is written directly instead of going through a temporary file.
    """
    name = os.path.basename(name or '')
    if not name.lower().endswith(MODEL_EXTENSIONS):
        raise ValueError('压缩包内的模型文件不是 .glb / .gltf')
    if not data:
        raise ValueError('压缩包内的模型文件为空')
    if len(data) > MAX_MODEL_BYTES:
        raise ValueError('模型文件大小超过上限（256 MiB）')
    if name.lower().endswith('.gltf'):
        data = _portable_gltf(data)

    directory = models_dir()
    stem, extension = os.path.splitext(name)
    target = os.path.join(directory, name)
    counter = 2
    while os.path.exists(target):
        target = os.path.join(directory, '%s (%d)%s' % (stem, counter, extension))
        counter += 1

    with open(target, 'wb') as handle:
        handle.write(data)
    return os.path.basename(target)
