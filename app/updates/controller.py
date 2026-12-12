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
import time
import uuid

from PySide6.QtCore import QObject, Signal

from .install import create_install_plan, launch_install
from .package import (UpdateError, atomic_json, extract_verified_archive, load_manifest,
                      validate_installed, version_key, _no_links)
from .releases import ReleaseClient, UpdateCancelled
from app.logic.diagnostic_bundle import error_details, sanitize_details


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
    diagnostic = Signal(str, dict)
    progress = Signal(dict)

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
        with self._lock:
            self._ready_plan = None  # Revalidate cached readiness on every new check.
        self._cancel.clear()
        threading.Thread(target=self._check, name='CS2Toolkit-update', daemon=True).start()
        return True

    def _publish(self, state, **details):
        if not self._closed:
            self.status.emit(state, details)

    def _debug(self, event, **details):
        if not self._closed:
            self.diagnostic.emit(event, sanitize_details(details))

    def _plan(self, root, manifest, sha):
        context = self.context
        return create_install_plan(context.root, root, manifest, context.entrypoint_alias,
                                   self.cache, sha, self.data_dir, context.executable, os.getpid())

    def _report_install_failure(self):
        """Surface a post-exit installer failure once on the next startup."""
        path = self.cache/'install-result.json'
        try:
            _no_links(path)
            if not path.is_file() or path.stat().st_size > 65536:
                return
            raw = path.read_bytes()
            result = json.loads(raw.decode('utf-8-sig'))
            if result.get('status') not in ('failed', 'rollback_failed'):
                return
            seen_path = _no_links(self.cache/'install-failure-seen.json')
            fingerprint = hashlib.sha256(raw).hexdigest() + ':' + str(path.stat().st_mtime_ns)
            if _read_json(seen_path).get('fingerprint') == fingerprint:
                return
            self._publish('install_failed', **sanitize_details({
                'stage': 'install', 'status': result['status'], 'message': result.get('message', ''),
                'notification': result.get('notification', '')}))
            atomic_json(seen_path, {'fingerprint': fingerprint})
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self._debug('install_result_error', **error_details(error, stage='install_result'))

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
        except (ValueError, OSError, KeyError, TypeError) as error:
            self._debug('cached_stage_error', **error_details(error, stage='cached_stage'))
            (self.cache/'pending.json').unlink(missing_ok=True)
            return False

    def _local_test_build(self):
        """An install-local opt-out protects an explicitly marked test build.

        The marker is never shipped in release packages and stops applying as
        soon as a different build is installed in the same directory.
        """
        if self.context is None:
            return False
        try:
            marker = _no_links(self.context.root/'local-test-build.json')
            manifest = _no_links(self.context.root/'update-manifest.json')
            if marker.stat().st_size > 16384 or manifest.stat().st_size > 8*1024*1024:
                return False
            from .package import _parse_manifest
            installed = _parse_manifest(manifest.read_bytes())
            marker_data = _read_json(marker)
            return isinstance(marker_data, dict) and marker_data.get('build_id') == installed['build_id']
        except (OSError, ValueError, TypeError):
            return False

    def _check(self):
        client = None
        try:
            if self._local_test_build():
                self._publish('local_test', version=self.version)
                return
            if self.context:
                _no_links(self.context.root)
                _no_links(self.cache)
                self.cache.mkdir(parents=True, exist_ok=True)
                self._prune_downloads(_read_json(self.cache/'pending.json').get('stage_root'))
                self._report_install_failure()
            client = self.client_factory()
            if isinstance(client, ReleaseClient):
                client.diagnostic = lambda event, detail: self._debug(event, **detail)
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
            current_match = None
            failures = []
            newest = self.version
            def update_target():
                nonlocal newest
                for failure in list(client.errors) + failures:
                    try:
                        if version_key(failure.get('version')) > version_key(newest):
                            newest = failure['version']
                    except (ValueError, TypeError):
                        pass
            for release in client.candidates(self.version):
                if self._cancel.is_set():
                    raise UpdateCancelled('软件已退出')
                found = True
                update_target()
                if current_match is not None and version_key(release.version) <= version_key(self.version):
                    self._debug('source_skip', source=release.source, version=release.version,
                                reason='current_primary_only_probe_newer_fallback')
                    continue
                if version_key(release.version) < version_key(newest):
                    self._debug('source_skip', source=release.source, version=release.version,
                                reason='older_than_failed_target', target_version=newest)
                    continue
                newest = release.version
                if not self.context:
                    self._publish('source_mode', version=release.version)
                    return
                same_version = version_key(release.version) == version_key(self.version)
                matches = (same_version and installed is not None
                           and validate_installed(self.context.root, installed, self.context.entrypoint_alias))
                known_sha = receipt.get('archive_sha256')
                if matches and ((known_sha == release.sha256 and receipt.get('build_id') == installed['build_id'])
                                or (not known_sha and release.build_id == installed['build_id'])):
                    current_match = (release, installed)
                    self._debug('source_current', source=release.source, version=release.version,
                                reason='continue_checking_fallback_for_newer_version')
                    continue
                if self._resume_ready(release):
                    return
                self._publish('downloading', version=release.version, source=release.source)
                last_progress = [-1.]
                def report_progress(received,total):
                    now=time.monotonic()
                    if (not self._closed and not self._cancel.is_set()
                            and (last_progress[0]<0 or now-last_progress[0]>=.25 or total and received==total)):
                        last_progress[0]=now
                        self.progress.emit(dict(stage='download',version=release.version,source=release.source,
                            received_bytes=received,total_bytes=total or 0))
                client.progress_callback=report_progress
                report_progress(0,0)
                folder = self.cache/('download-'+uuid.uuid4().hex)
                folder.mkdir()
                stage = 'download'
                try:
                    archive = folder/('release.7z' if release.name.lower().endswith('.7z') else 'release.zip')
                    client.download(release, archive, self._cancel)
                    if self._cancel.is_set():
                        raise UpdateCancelled('软件已退出')
                    stage = 'verify_archive'
                    if not self._closed:
                        self.progress.emit(dict(stage='verify',version=release.version,source=release.source))
                    root, manifest = extract_verified_archive(archive, folder/'stage', release.version, release.sha256)
                    archive.unlink()
                    if release.build_id and release.build_id != manifest['build_id']:
                        raise UpdateError('更新描述与包内构建标识不一致')
                    if self._cancel.is_set():
                        raise UpdateCancelled('软件已退出')
                    if (matches and not known_sha and installed['build_id'] == manifest['build_id']):
                        current_match = (release, manifest)
                        self._debug('source_current', source=release.source, version=release.version,
                                    reason='continue_checking_fallback_for_newer_version')
                        continue
                    stage = 'prepare_install'
                    self._mark_ready(root, manifest, release)
                    return
                except UpdateCancelled:
                    raise
                except Exception as error:
                    failure = error_details(error, source=release.source, version=release.version,
                                            stage=getattr(client, 'stage', stage) if stage == 'download' else stage,
                                            url=release.url)
                    failures.append(failure)
                    self._publish('fallback', **failure)
                finally:
                    ready = _read_json(self.cache/'pending.json').get('stage_root', '')
                    if not ready or folder.resolve() not in Path(ready).parents:
                        self._remove_download(folder)
            update_target()
            if current_match is not None and version_key(newest) == version_key(self.version):
                release, manifest = current_match
                self._receipt(release, manifest)
                (self.cache/'pending.json').unlink(missing_ok=True)
                self._prune_downloads()
                self._publish('current', version=self.version, sources=list(client.errors))
                return
            pending = _read_json(self.cache/'pending.json') if self.context else {}
            try:
                pending_is_current = version_key(pending.get('version')) >= version_key(newest)
            except (ValueError, TypeError):
                pending_is_current = False
            if self.context and pending_is_current and self._resume_ready():
                return
            self._publish('failed' if found or client.errors else 'no_release', version=newest,
                          sources=list(client.errors) + failures)
        except UpdateCancelled:
            pass
        except Exception as error:
            self._publish('failed', **error_details(error, stage='check_or_cache'))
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
        if self._local_test_build():
            return
        with self._lock:
            plan = self._ready_plan
            if plan is None or self._launched:
                return
            self._launched = True
        try:
            launch_install(plan)
        except (OSError, ValueError) as error:
            # The UI is exiting; preserve the failure for both notices on restart.
            self._launched = False
            try:
                path = _no_links(self.cache/'install-result.json')
                atomic_json(path, {'status': 'failed', **error_details(error, stage='launch_install')})
            except (OSError, ValueError):
                pass  # The verified pending stage is still retained for retry.
