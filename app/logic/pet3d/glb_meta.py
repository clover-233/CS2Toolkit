"""Lightweight glTF/GLB metadata reading for the settings UI.

The settings page only needs animation names and durations, which live in the
JSON chunk.  Parsing the whole file (buffers, images, skinning data) takes about
a second for a 12 MB character, so the UI uses this instead of the full loader.
"""

from __future__ import annotations

import json
import struct

GLB_MAGIC = 0x46546C67
CHUNK_JSON = 0x4E4F534A


class ModelMetaError(Exception):
    """Raised when a model file cannot be read."""


def read_animation_list(path: str) -> list:
    """Return ``[{'name': str, 'duration': float}, ...]`` for the given model.

    Returns an empty list when the model has no animations.  Raises
    :class:`ModelMetaError` when the file cannot be parsed.
    """
    try:
        with open(path, 'rb') as handle:
            data = handle.read()
    except OSError as exc:
        raise ModelMetaError('无法读取模型文件：%s' % exc) from exc

    document = _read_document(data)
    accessors = document.get('accessors') or []
    animations = document.get('animations') or []

    result = []
    for animation in animations:
        name = animation.get('name') or ''
        duration = 0.0
        for sampler in animation.get('samplers') or []:
            accessor = _safe_get(accessors, sampler.get('input'))
            if not accessor:
                continue
            maximum = accessor.get('max')
            if maximum:
                try:
                    duration = max(duration, float(maximum[0]))
                except (TypeError, ValueError):
                    continue
        result.append({'name': name, 'duration': duration})
    return result


def read_model_summary(path: str) -> dict:
    """Small summary used for the model list tooltips."""
    try:
        with open(path, 'rb') as handle:
            data = handle.read()
    except OSError as exc:
        raise ModelMetaError('无法读取模型文件：%s' % exc) from exc

    document = _read_document(data)
    return {
        'animations': len(document.get('animations') or []),
        'meshes': len(document.get('meshes') or []),
        'skins': len(document.get('skins') or []),
        'materials': len(document.get('materials') or []),
        'generator': ((document.get('asset') or {}).get('generator') or ''),
    }


def _safe_get(items, index):
    if not isinstance(index, int) or index < 0 or index >= len(items):
        return None
    return items[index]


def _read_document(data: bytes) -> dict:
    if len(data) < 12:
        raise ModelMetaError('模型文件不完整')

    magic, version, _length = struct.unpack_from('<III', data, 0)
    if magic == GLB_MAGIC:
        if version != 2:
            raise ModelMetaError('不支持 glTF %d 版本的模型' % version)
        offset = 12
        total = len(data)
        while offset + 8 <= total:
            chunk_length, chunk_type = struct.unpack_from('<II', data, offset)
            payload = offset + 8
            if payload + chunk_length > total:
                break
            if chunk_type == CHUNK_JSON:
                try:
                    return json.loads(data[payload:payload + chunk_length].decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ModelMetaError('模型 JSON 解析失败：%s' % exc) from exc
            offset = payload + chunk_length
        raise ModelMetaError('模型缺少 JSON 数据块')

    # Plain .gltf: the file itself is JSON.
    try:
        return json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelMetaError('无法解析模型文件：%s' % exc) from exc
