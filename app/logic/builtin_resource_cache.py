"""Verify and unpack the bundled 7z library once, outside the game event path."""
from concurrent.futures import ThreadPoolExecutor, CancelledError
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from threading import Event, Lock
import time
import uuid

from PySide6.QtCore import QLockFile, QObject, Signal
from .flash_diagnostics import record

MAX_TOTAL = 128 * 1024 * 1024
MAX_FILE = 32 * 1024 * 1024
HASH = re.compile(r'[0-9a-f]{64}\Z')
_controller = None


def _sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(value):
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError('Invalid resource path')
    path = PurePosixPath(value)
    if (path.is_absolute() or '\\' in value or any(ord(c)<32 or c in '<>:"|?*' for c in value)
            or any(part in ('', '.', '..') or part.endswith((' ', '.')) for part in value.split('/'))):
        raise ValueError('Unsafe resource path')
    for part in path.parts:
        if part.split('.')[0].casefold() in {'con','prn','aux','nul',*(f'com{i}' for i in range(10)),*(f'lpt{i}' for i in range(10))}:
            raise ValueError('Reserved resource path')
    return value


def _no_links(path, boundary):
    path, boundary = Path(path).absolute(), Path(boundary).absolute()
    if not path.is_relative_to(boundary) or path.resolve() != path:
        raise ValueError('Resource cache was redirected')
    for part in (path, *path.parents):
        if part == boundary.parent:
            break
        if part.exists() and (part.is_symlink() or getattr(part.lstat(),'st_file_attributes',0)&0x400):
            raise ValueError('Resource cache contains a link')
    return path


class ResourcePackCache:
    def __init__(self, bundle_dir, cache_dir):
        self.bundle = Path(bundle_dir).resolve()
        manifest = self.bundle/'builtin_media.manifest.json'
        if manifest.stat().st_size > 1024*1024:
            raise ValueError('Resource manifest exceeds its limit')
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if (not isinstance(data,dict) or data.get('schema')!=1
                or not all(isinstance(data.get(key),str) and HASH.fullmatch(data[key])
                           for key in ('archive_sha256','decoder_sha256'))):
            raise ValueError('Invalid resource manifest')
        self.files = data.get('files')
        if not isinstance(self.files,dict) or not 1<=len(self.files)<=2000 or 'catalog.json' not in self.files:
            raise ValueError('Invalid resource file list')
        names, total = set(), 0
        for name, info in self.files.items():
            _relative(name)
            if (name.casefold() in names or not isinstance(info,dict) or type(info.get('size')) is not int
                    or not 0<=info['size']<=MAX_FILE or not isinstance(info.get('sha256'),str)
                    or not HASH.fullmatch(info['sha256'])):
                raise ValueError('Invalid resource file metadata')
            names.add(name.casefold());total += info['size']
        if total > MAX_TOTAL:
            raise ValueError('Resource library exceeds its limit')
        self.digest = data['archive_sha256']
        self.decoder_digest = data['decoder_sha256']
        self.archive = self.bundle/'builtin_media.7z'
        self.decoder = self.bundle/'resource_tools/7zr.exe'
        self.parent = Path(cache_dir).resolve()
        self.root = self.parent/self.digest
        self._cancelled=Event();self._process=None;self._process_lock=Lock()

    def cancel(self):
        self._cancelled.set()
        with self._process_lock:
            if self._process is not None and self._process.poll() is None:
                try:self._process.kill()
                except OSError:pass

    def _check_cancelled(self):
        if self._cancelled.is_set():raise CancelledError()

    def _verify(self, directory):
        try:
            _no_links(directory,self.parent)
            if not directory.is_dir():return False
            actual = set()
            for folder, dirs, files in os.walk(directory,followlinks=False):
                for name in dirs+files:
                    _no_links(Path(folder)/name,self.parent)
                for name in files:
                    path=Path(folder)/name;relative=path.relative_to(directory).as_posix()
                    info=self.files.get(relative)
                    if info is None or path.stat().st_size!=info['size'] or _sha(path)!=info['sha256']:
                        return False
                    actual.add(relative)
            return actual==set(self.files)
        except (OSError,ValueError):return False

    def _run_decoder(self, arguments):
        from .gamebar_install import start_external_process
        self._check_cancelled()
        process = start_external_process([str(self.decoder),*arguments], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        with self._process_lock:
            self._process=process
            if self._cancelled.is_set():process.kill()
        try:
            output,error=process.communicate(timeout=120)
        except BaseException:
            process.kill();process.communicate();raise
        finally:
            with self._process_lock:self._process=None
        self._check_cancelled()
        if process.returncode:
            raise OSError('7z resource operation failed (exit %s)'%process.returncode)
        if len(output)>4*1024*1024:
            raise ValueError('Resource archive listing exceeds its limit')
        return output.decode('utf-8-sig',errors='strict')

    def _check_listing(self, listing):
        found=set();directories=set()
        for name in self.files:
            directories.update(str(parent) for parent in PurePosixPath(name).parents if str(parent)!='.')
        for block in re.split(r'\r?\n\s*\r?\n',listing.strip()):
            fields={}
            for line in block.splitlines():
                if ' = ' not in line:raise ValueError('Invalid resource archive listing')
                key,value=line.split(' = ',1)
                if key in fields:raise ValueError('Ambiguous resource archive listing')
                fields[key]=value
            name=_relative(fields.get('Path','').replace('\\','/'))
            if fields.get('Encrypted')=='+' or any('link' in key.lower() or 'stream' in key.lower() for key in fields):
                raise ValueError('Links and encrypted resources are unsupported')
            if fields.get('Folder')=='+' or fields.get('Attributes','').startswith('D'):
                if name not in directories:raise ValueError('Unexpected resource directory')
                continue
            info=self.files.get(name)
            if info is None or name in found or fields.get('Size')!=str(info['size']):
                raise ValueError('Resource archive differs from its manifest')
            found.add(name)
        if found!=set(self.files):raise ValueError('Resource archive is incomplete')

    def ensure(self):
        self._check_cancelled()
        self.parent.mkdir(parents=True,exist_ok=True)
        _no_links(self.root,self.parent)
        lock=QLockFile(str(self.parent/(self.digest+'.lock')))
        deadline=time.monotonic()+120
        while not lock.tryLock(0):
            self._check_cancelled()
            if time.monotonic()>deadline:raise OSError('Resource cache is busy')
            self._cancelled.wait(.05)
        temporary=self.parent/('.extract-'+uuid.uuid4().hex)
        previous=self.parent/('.invalid-'+uuid.uuid4().hex)
        try:
            if self._verify(self.root):return self.root
            if (self.archive.stat().st_size>MAX_TOTAL or _sha(self.archive)!=self.digest
                    or _sha(self.decoder)!=self.decoder_digest):
                raise ValueError('Bundled resource archive or decoder hash mismatch')
            self._check_listing(self._run_decoder(['l','-slt','-ba','-sccUTF-8',str(self.archive)]))
            temporary.mkdir()
            self._run_decoder(['x','-y','-sccUTF-8','-o'+str(temporary),str(self.archive)])
            if not self._verify(temporary):raise ValueError('Extracted resource verification failed')
            if self.root.exists():os.replace(self.root,previous)
            try:os.replace(temporary,self.root)
            except BaseException:
                if previous.exists():os.replace(previous,self.root)
                raise
            return self.root
        finally:
            for path in (temporary,previous):
                if path.exists():
                    _no_links(path,self.parent)
                    shutil.rmtree(path)
            lock.unlock()


class BuiltinResourceController(QObject):
    ready = Signal()
    failed = Signal(str)
    _finished = Signal(object)

    def __init__(self, data_dir, parent=None, *, bundle_dir=None):
        super().__init__(parent)
        self.cache=None;self.preparing=False;self.error='';self._pool=None;self._closed=False
        bundle=Path(bundle_dir or Path(__file__).resolve().parents[1])
        if (bundle/'builtin_media.7z').is_file():
            try:self.cache=ResourcePackCache(bundle,Path(data_dir)/'builtin_media_cache')
            except (OSError,ValueError) as error:self.error=type(error).__name__
        self._finished.connect(self._complete)

    def start(self):
        if self._closed or self._pool is not None:return
        if self.error:self.failed.emit(self.error);return
        if self.cache is None:return
        self.preparing=True
        self._pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='builtin-resource-unpack')
        def prepare():
            started=time.monotonic()
            try:
                self.cache.ensure()
                record('builtin_resources_ready',elapsed_ms=round((time.monotonic()-started)*1000,1),
                       files=len(self.cache.files))
                if not self._closed:self._finished.emit(None)
            except Exception as error:
                record('builtin_resources_failed',error=type(error).__name__)
                if not self._closed:self._finished.emit(type(error).__name__)
        self._pool.submit(prepare)

    def _complete(self, error):
        self.preparing=False;self.error=error or ''
        if error:self.failed.emit(error)
        else:self.ready.emit()

    def close(self):
        self._closed=True
        if self.cache:self.cache.cancel()
        if self._pool:self._pool.shutdown(wait=False,cancel_futures=True)


def configure_resources(data_dir,parent=None):
    global _controller
    from . import builtin_media
    _controller=BuiltinResourceController(data_dir,parent)
    builtin_media.set_library_root(_controller.cache.root if _controller.cache else None)
    return _controller


def active_controller():return _controller


def rebind_resource_paths(value, cache):
    """Relink only recognized built-in paths, leaving custom files untouched."""
    if isinstance(value,dict):
        return {key:rebind_resource_paths(item,cache) for key,item in value.items()}
    if isinstance(value,list):
        return [rebind_resource_paths(item,cache) for item in value]
    if isinstance(value,str):
        path=value.replace('\\','/')
        relative=None
        if '/app/builtin_media/' in path:
            relative=path.split('/app/builtin_media/',1)[1]
        else:
            match=re.search(r'/builtin_media_cache/[0-9a-f]{64}/(.+)\Z',path)
            if match:relative=match.group(1)
        if relative in cache.files:
            return str(cache.root/relative)
    return value
