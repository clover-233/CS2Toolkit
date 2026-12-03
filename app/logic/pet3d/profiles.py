"""Multiple 3D pet profiles: one model plus its own settings and bindings.

A profile is a self-contained set of the keys the pet page edits, so switching
models does not carry one model's animation/outline settings onto another.

The flat ``pet3d`` keys stay the *active* working copy, which is what the manager
and the settings widget already read and write; these helpers just keep the
stored profile list in sync and switch between them.
"""

from __future__ import annotations

import uuid
from copy import deepcopy

CONFIG_KEY = 'pet3d'
PROFILES_KEY = 'profiles'
ACTIVE_KEY = 'active_profile'

# 每个配置档独立保存的键（= 与具体模型相关的全部设置）
PROFILE_KEYS = (
    'model', 'idle_animation', 'zoom', 'vertical_offset', 'fps', 'size',
    'display_mode', 'outline_mode', 'outline_width', 'transition_ms', 'supersample',
    'offset_x', 'offset_y', 'bindings', 'events', 'model_actions',
)


def new_profile_id() -> str:
    return uuid.uuid4().hex[:12]


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def default_profile(name: str = '默认配置') -> dict:
    return {
        'id': new_profile_id(),
        'name': name,
        'model': '',
        'idle_animation': '',
        'zoom': 1.0,
        'vertical_offset': 0.0,
        'fps': 30,
        'size': 260,
        'display_mode': 'game',
        'outline_mode': 2,
        'outline_width': 100.0,
        'transition_ms': 220,
        'supersample': 2.0,
        'offset_x': 50,
        'offset_y': 50,
        'bindings': [],
        'events': [],
        'model_actions': {},
    }


def profiles(config: dict) -> list:
    """Profile list, creating a first profile from the flat config when missing."""
    config = config if isinstance(config, dict) else {}
    result = [item for item in _as_list(config.get(PROFILES_KEY)) if isinstance(item, dict)]
    if result:
        for item in result:
            item.setdefault('model_actions', {})
            item.setdefault('supersample', config.get('supersample', 2.0)
                            if item.get('id') == config.get(ACTIVE_KEY) else 2.0)
        return result

    # 旧配置迁移：把当前的扁平设置当成第一个配置档
    profile = default_profile('默认配置')
    for key in PROFILE_KEYS:
        if key in config:
            profile[key] = deepcopy(config[key])
    result = [profile]
    config[PROFILES_KEY] = result
    config[ACTIVE_KEY] = profile['id']
    return result


def active_id(config: dict) -> str:
    items = profiles(config)
    current = config.get(ACTIVE_KEY)
    if any(item.get('id') == current for item in items):
        return current
    return items[0]['id']


def find(config: dict, profile_id: str):
    for item in profiles(config):
        if item.get('id') == profile_id:
            return item
    return None


def sync_active(config: dict) -> None:
    """Copy the flat (working) keys back into the active profile."""
    items = profiles(config)
    current = find(config, active_id(config))
    if current is None:
        return
    for key in PROFILE_KEYS:
        if key in config:
            current[key] = deepcopy(config[key])
    config[PROFILES_KEY] = items


def activate(config: dict, profile_id: str) -> bool:
    """Make ``profile_id`` the active profile and load it into the flat keys."""
    items = profiles(config)
    target = find(config, profile_id)
    if target is None:
        return False
    # 先把当前档的改动收回去，再切换，避免丢失编辑
    current = find(config, active_id(config))
    if current is not None and current is not target:
        for key in PROFILE_KEYS:
            if key in config:
                current[key] = deepcopy(config[key])

    config[ACTIVE_KEY] = profile_id
    for key in PROFILE_KEYS:
        if key in target:
            config[key] = deepcopy(target[key])
    config[PROFILES_KEY] = items
    return True


def add(config: dict, name: str, model: str = '') -> dict:
    items = profiles(config)
    profile = default_profile(name or '新配置')
    profile['model'] = model or ''
    for key in ('outline_mode', 'outline_width', 'transition_ms',
                'size', 'display_mode', 'fps', 'supersample'):
        if key in config:
            profile[key] = config[key]
    items.append(profile)
    config[PROFILES_KEY] = items
    return profile


def rename(config: dict, profile_id: str, name: str) -> bool:
    target = find(config, profile_id)
    if target is None or not (name or '').strip():
        return False
    target['name'] = name.strip()
    return True


def remove(config: dict, profile_id: str) -> bool:
    items = profiles(config)
    if len(items) <= 1:
        return False                      # 至少保留一个配置档
    remaining = [item for item in items if item.get('id') != profile_id]
    if len(remaining) == len(items):
        return False
    config[PROFILES_KEY] = remaining
    if config.get(ACTIVE_KEY) == profile_id:
        config[ACTIVE_KEY] = remaining[0]['id']
        for key in PROFILE_KEYS:
            if key in remaining[0]:
                config[key] = deepcopy(remaining[0][key])
    return True
