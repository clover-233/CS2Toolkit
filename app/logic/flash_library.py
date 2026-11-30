"""Flash collection selection. UI previews never consume the next game image.

Collection UI and playback modes adapted from tszxxsy's CS2Toolkit revision.
"""
import copy
import os
from pathlib import Path
import random
import uuid

from .flash_background import flash_image_extensions


class FlashPlaylist:
    def __init__(self, rng=None):
        self.rng = rng or random
        self.paths = ()
        self.mode = 'fixed'
        self.identity = None
        self.index = 0

    def configure(self, images, mode='fixed', identity=None):
        paths = tuple(image['path'] for image in sorted(images, key=lambda x: x.get('order', 0))
                      if image.get('enabled', True) and image.get('path')
                      and os.path.isfile(image['path']))
        mode = mode if mode in ('fixed', 'sequential', 'random') else 'fixed'
        changed = (paths, mode, identity) != (self.paths, self.mode, self.identity)
        if changed:
            self.paths, self.mode, self.identity = paths, mode, identity
            self.index = self.rng.randrange(len(paths)) if mode == 'random' and paths else 0
        return changed

    def current(self):
        return self.paths[self.index] if self.paths else ''

    def advance(self):
        if len(self.paths) < 2 or self.mode == 'fixed':
            return
        if self.mode == 'sequential':
            self.index = (self.index + 1) % len(self.paths)
        else:
            self.index = self.rng.choice([i for i in range(len(self.paths)) if i != self.index])


def initial_collections(visual):
    """Create an editable snapshot; opening/cancelling the manager changes nothing."""
    presets = copy.deepcopy(visual.get('flash_presets', []))
    selected = visual.get('flash_preset_id')
    if any(p['id'] == selected for p in presets):
        return presets, selected
    source = Path(visual.get('flash_path') or '')
    paths = []
    if visual.get('flash_path') and source.is_dir():
        paths = sorted(p for p in source.iterdir() if p.is_file() and p.suffix.lower() in flash_image_extensions())
    elif visual.get('flash_path') and source.is_file():
        paths = [source]
    if paths or not presets:
        legacy = {'id': str(uuid.uuid4()), 'name': '旧图片配置' if presets else '默认集',
                    'scale_mode': visual.get('flash_scale_mode', 'stretch'),
                    'play_mode': 'random' if source.is_dir() and paths else 'fixed',
                    'images': [{'id': str(uuid.uuid4()), 'path': str(path),
                                'original_name': path.name, 'enabled': True,
                                'category': '默认', 'order': i} for i, path in enumerate(paths)]}
        presets.append(legacy)
        selected = legacy['id']
    else:
        selected = presets[0]['id']
    return presets, selected
