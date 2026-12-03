"""Export and import a 3D pet profile as a single archive.

The archive carries **both** the settings (including key bindings) and the
``.glb`` model itself, so an imported profile can never point at an animation set
that does not match its model.
"""

from __future__ import annotations

import json
import os
import zipfile

from app.logic.pet3d import models_store, profiles

MANIFEST_NAME = 'pet3d-profile.json'
MODEL_FOLDER = 'model'
FORMAT_VERSION = 1
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_MODEL_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024

# 屏幕相关的位置不随配置包迁移
_EXPORT_SKIP = ('offset_x', 'offset_y', 'model_actions')


class ProfileArchiveError(Exception):
    """Raised when an archive is unreadable or does not contain a profile."""


def _model_member(model_name: str) -> str:
    # zip 内部路径必须用正斜杠；os.path.join 在 Windows 上会生成反斜杠，
    # 那样的条目在别的机器上读不出来。
    return '%s/%s' % (MODEL_FOLDER, model_name)


def _check_archive_size(archive) -> None:
    total = sum(info.file_size for info in archive.infolist())
    if total > MAX_ARCHIVE_BYTES:
        raise ProfileArchiveError('配置包总解压大小超过上限（512 MiB）')


def _read_bounded(archive, member, limit: int) -> bytes:
    info = archive.getinfo(member) if isinstance(member, str) else member
    if info.file_size > limit:
        raise ProfileArchiveError('配置包条目 %s 大小超过上限' % info.filename)
    with archive.open(info) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ProfileArchiveError('配置包条目 %s 大小超过上限' % info.filename)
    return data


def _read_member(archive, member: str, model_name: str) -> bytes:
    """Read the model entry, tolerating archives written with backslashes."""
    try:
        return _read_bounded(archive, member, MAX_MODEL_BYTES)
    except KeyError:
        pass
    target = model_name.lower()
    for name in archive.namelist():
        candidate = os.path.basename(name.replace('\\', '/'))
        if candidate.lower() == target:
            return _read_bounded(archive, name, MAX_MODEL_BYTES)
    raise ProfileArchiveError('配置包缺少声明的模型文件：%s' % model_name)


def export_profile(archive_path: str, config: dict, profile: dict) -> str:
    """Write ``profile`` plus its model into ``archive_path``. Returns the path."""
    profile = dict(profile or {})
    model_name = os.path.basename(str(profile.get('model') or ''))
    model_file = models_store.model_path(model_name)
    if not model_file:
        raise ProfileArchiveError('配置档「%s」还没有可导出的模型文件'
                                  % (profile.get('name') or '未命名'))

    payload = {key: value for key, value in profile.items() if key not in _EXPORT_SKIP}
    manifest = {
        'format': FORMAT_VERSION,
        'app': 'CS2Toolkit',
        'model_file': model_name,
        'profile': payload,
    }

    try:
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST_NAME,
                             json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.write(model_file, _model_member(model_name))
    except OSError as exc:
        raise ProfileArchiveError('写入压缩包失败：%s' % exc) from exc
    return archive_path


def read_manifest(archive_path: str) -> dict:
    try:
        with zipfile.ZipFile(archive_path, 'r') as archive:
            _check_archive_size(archive)
            raw = _read_bounded(archive, MANIFEST_NAME, MAX_MANIFEST_BYTES)
    except KeyError as exc:
        raise ProfileArchiveError('压缩包里没有 %s，不是 3D 桌宠配置包' % MANIFEST_NAME) from exc
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ProfileArchiveError('无法读取压缩包：%s' % exc) from exc

    try:
        manifest = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProfileArchiveError('配置包内容损坏：%s' % exc) from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get('profile'), dict):
        raise ProfileArchiveError('配置包缺少配置档数据')
    return manifest


def import_profile(archive_path: str, config: dict) -> dict:
    """Import an archive into ``config`` and return the created profile."""
    manifest = read_manifest(archive_path)
    profile = dict(manifest['profile'])

    model_name = os.path.basename(str(manifest.get('model_file') or ''))
    if not model_name:
        raise ProfileArchiveError('配置包没有声明模型文件')
    member = _model_member(model_name)
    try:
        with zipfile.ZipFile(archive_path, 'r') as archive:
            _check_archive_size(archive)
            data = _read_member(archive, member, model_name)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ProfileArchiveError('读取模型文件失败：%s' % exc) from exc

    try:
        profile['model'] = models_store.import_model_bytes(model_name, data)
    except (OSError, ValueError) as exc:
        raise ProfileArchiveError('写入模型文件失败：%s' % exc) from exc

    # 新 id、去重后的名字，避免覆盖已有配置档
    profile['id'] = profiles.new_profile_id()
    profile['name'] = _unique_name(config, str(profile.get('name') or '导入的配置'))
    for key in ('offset_x', 'offset_y'):
        profile.setdefault(key, profiles.default_profile()[key])
    profile.pop('model_actions', None)

    items = profiles.profiles(config)
    items.append(profile)
    config[profiles.PROFILES_KEY] = items
    return profile


def _unique_name(config: dict, name: str) -> str:
    existing = {str(item.get('name') or '') for item in profiles.profiles(config)}
    if name not in existing:
        return name
    counter = 2
    while '%s (%d)' % (name, counter) in existing:
        counter += 1
    return '%s (%d)' % (name, counter)
