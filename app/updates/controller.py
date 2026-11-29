"""Asynchronous update staging; the installer is launched only on real exit."""
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sys
import threading
import uuid

from PySide6.QtCore import QObject, Signal

from .install import create_install_plan, launch_install
from .package import (UpdateError, atomic_json, extract_verified_archive, load_manifest,
                      validate_installed, version_key, _no_links)
from .releases import ReleaseClient, UpdateCancelled


@dataclass(frozen=True)
class InstallContext:
    root: Path
    entrypoint_alias: str
    executable: Path


def installation_context():
    compiled = bool(getattr(sys, 'frozen', False) or
                    hasattr(sys.modules.get('__main__'), '__compiled__'))
    if not compiled:
        return None
    executable = Path(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]).absolute()
    root = executable.parent
    alias = executable.name
    if root.name.lower() == 'runtime':
        root = root.parent
        hint = Path(os.environ.get('CS2TOOLKIT_LAUNCHER_PATH', ''))
        if hint.is_absolute() and hint.parent == root and hint.is_file() and hint.suffix.lower() == '.exe':
            return InstallContext(root, hint.name, executable)
        manifest_path = root/'update-manifest.json'
        try:
            info = json.loads(manifest_path.read_text(encoding='utf-8'))
            alias = str(info['entrypoint'])
            if not (root/alias).is_file():
                raise ValueError('The outer launcher has been renamed')
        except (OSError, ValueError, KeyError):
            candidates = list(root.glob('*.exe'))
            if len(candidates) != 1:
                return None
            alias = candidates[0].name
    return InstallContext(root, alias, executable)


def update_cache(context):
    # Keep downloaded executable files out of user media directories and away
    # from the runtime being replaced. Each installation has its own receipt.
    base = Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData/Local'))/'CS2Toolkit-updates'
    identity = hashlib.sha256(str(context.root).casefold().encode('utf-8')).hexdigest()[:20]
    return base/identity


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


class AutoUpdater(QObject):
    status = Signal(str, dict)

    def __init__(self, version, data_dir, parent=None, *, context=None, cache_root=None,
                 client_factory=ReleaseClient):
        super().__init__(parent)
        self.version = version
        self.data_dir = Path(data_dir)
        self.context = context if context is not None else installation_context()
        self.cache = Path(cache_root) if cache_root is not None else (update_cache(self.context) if self.context else None)
        self.client_factory = client_factory
        self.busy = False
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._closed = self._launched = False
        self._ready_plan = None

    def start(self):
        if self.busy or self._closed:
            return False
        self.busy = True
        self._cancel.clear()
        threading.Thread(target=self._check, name='CS2Toolkit-update', daemon=True).start()
        return True

    def _publish(self, state, **details):
        if not self._closed:
            self.status.emit(state, details)

    def _plan(self, root, manifest, sha):
        context = self.context
        return create_install_plan(context.root, root, manifest, context.entrypoint_alias,
                                   self.cache, sha, self.data_dir, context.executable, os.getpid())

    def _mark_ready(self, root, manifest, release):
        plan = self._plan(root, manifest, release.sha256)
        pending = {'version': manifest['version'], 'stage_root': str(root),
                   'archive_sha256': release.sha256, 'build_id': manifest['build_id']}
        atomic_json(self.cache/'pending.json', pending)
        with self._lock:
            if not self._closed:
                self._ready_plan = plan
        self._publish('ready', version=manifest['version'], source=release.source)
        self._prune_downloads(root)

    def _resume_ready(self, release=None):
        info = _read_json(self.cache/'pending.json')
        if not info:
            return False
        try:
            if release is not None and (info.get('archive_sha256') != release.sha256
                    or version_key(info.get('version', '')) != version_key(release.version)):
                return False
            stage = _no_links(Path(info['stage_root']))
            if self.cache.resolve() not in stage.parents:
                raise UpdateError('更新暂存目录无效')
            manifest = load_manifest(stage)
            if release is not None and release.build_id and release.build_id != manifest['build_id']:
                raise UpdateError('暂存包与当前发布构建标识不一致')
            if (manifest['build_id'] != info['build_id']
                    or version_key(manifest['version']) < version_key(self.version)):
                raise UpdateError('暂存更新版本无效')
            from .releases import Release
            release = release or Release('cache', manifest['version'], '', '', info['archive_sha256'])
            self._mark_ready(stage, manifest, release)
            return True
        except (ValueError, OSError, KeyError, TypeError):
            (self.cache/'pending.json').unlink(missing_ok=True)
            return False

    def _check(self):
        client = None
        try:
            if self.context:
                _no_links(self.context.root)
                _no_links(self.cache)
                self.cache.mkdir(parents=True, exist_ok=True)
                self._prune_downloads(_read_json(self.cache/'pending.json').get('stage_root'))
            client = self.client_factory()
            installed, receipt = None, {}
            if self.context:
                try:
                    # A renamed local entrypoint is verified by validate_installed
                    # below rather than by load_manifest's original entry name.
                    from .package import _parse_manifest
                    installed = _parse_manifest((self.context.root/'update-manifest.json').read_bytes())
                except (ValueError, OSError):
                    pass
                receipt = _read_json(self.cache/'installed.json')
            found = False
            for release in client.candidates(self.version):
                if self._cancel.is_set():
                    raise UpdateCancelled('软件已退出')
                found = True
                if not self.context:
                    self._publish('source_mode', version=release.version)
                    return
                same_version = version_key(release.version) == version_key(self.version)
                matches = (same_version and installed is not None
                           and validate_installed(self.context.root, installed, self.context.entrypoint_alias))
                known_sha = receipt.get('archive_sha256')
                if matches and ((known_sha == release.sha256 and receipt.get('build_id') == installed['build_id'])
                                or (not known_sha and release.build_id == installed['build_id'])):
                    self._receipt(release, installed)
                    (self.cache/'pending.json').unlink(missing_ok=True)
                    self._prune_downloads()
                    self._publish('current', version=self.version)
                    return
                if self._resume_ready(release):
                    return
                self._publish('downloading', version=release.version, source=release.source)
                folder = self.cache/('download-'+uuid.uuid4().hex)
                folder.mkdir()
                try:
                    archive = folder/'release.zip'
                    client.download(release, archive, self._cancel)
                    if self._cancel.is_set():
                        raise UpdateCancelled('软件已退出')
                    root, manifest = extract_verified_archive(archive, folder/'stage', release.version, release.sha256)
                    archive.unlink()
                    if release.build_id and release.build_id != manifest['build_id']:
                        raise UpdateError('更新描述与包内构建标识不一致')
                    if self._cancel.is_set():
                        raise UpdateCancelled('软件已退出')
                    if (matches and not known_sha and installed['build_id'] == manifest['build_id']):
                        self._receipt(release, manifest)
                        self._publish('current', version=self.version)
                        return
                    self._mark_ready(root, manifest, release)
                    return
                except UpdateCancelled:
                    raise
                except Exception:
                    # A broken primary binary also permits fallback, not only a
                    # broken metadata endpoint. Nothing in the install is changed.
                    self._publish('fallback', source=release.source)
                finally:
                    ready = _read_json(self.cache/'pending.json').get('stage_root', '')
                    if not ready or folder.resolve() not in Path(ready).parents:
                        self._remove_download(folder)
            if self.context and self._resume_ready():
                return
            self._publish('failed' if found or client.errors else 'no_release',
                          sources=client.errors)
        except UpdateCancelled:
            pass
        except Exception as error:
            self._publish('failed', reason=type(error).__name__)
        finally:
            if client is not None:
                client.close()
            self.busy = False

    def _remove_download(self, folder):
        folder = _no_links(folder)
        if folder.parent != self.cache.resolve() or not re.fullmatch(r'download-[0-9a-f]{32}', folder.name):
            raise UpdateError('无效更新缓存清理路径')
        # Do not follow a later-inserted junction during recursive cleanup.
        for base, directories, files in os.walk(folder, followlinks=False):
            for name in directories+files:
                _no_links(Path(base)/name)
        shutil.rmtree(folder)

    def _prune_downloads(self, keep=None):
        keep = Path(keep).absolute() if keep else None
        for folder in self.cache.glob('download-*'):
            if re.fullmatch(r'download-[0-9a-f]{32}', folder.name) and (keep is None or folder.absolute() not in keep.parents):
                self._remove_download(folder)

    def _receipt(self, release, manifest):
        atomic_json(self.cache/'installed.json', dict(version=manifest['version'], archive_sha256=release.sha256,
                    build_id=manifest['build_id'], entrypoint=self.context.entrypoint_alias))

    def stop(self):
        self._closed = True
        self._cancel.set()

    def shutdown(self):
        # aboutToQuit only; hiding/minimizing to tray never calls this method.
        self.stop()
        with self._lock:
            plan = self._ready_plan
            if plan is None or self._launched:
                return
            self._launched = True
        try:
            launch_install(plan)
        except (OSError, ValueError):
            # Retain verified pending stage for retry on a future normal exit.
            self._launched = False
