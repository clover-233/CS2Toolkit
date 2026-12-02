"""Optional local-file display transport to the toolkit's Game Bar widget.

The existing toolkit owns GSI, kill counts and audio. This module only exports
selected prepared pixels on one worker; it never listens on a network port.
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
from threading import RLock
import time
import uuid

from PySide6.QtCore import QBuffer, QIODevice, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QImage, QImageReader

from .builtin_effects import render_effect
from .flash_diagnostics import record

CHANNELS = {'flash', 'kill'}
ASSET = re.compile(r'assets/[0-9a-f]{64}\.(png|jpg|jpeg|gif|mp4|webm)\Z')
MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_DISK_BYTES = 128 * 1024 * 1024


def installed_state_dir():
    packages = Path(os.environ.get('LOCALAPPDATA', ''))/'Packages'
    return next((p for p in packages.glob('CS2Toolkit.GameBar_*/LocalState') if p.is_dir()), None)


def _read_small(path):
    try:
        with Path(path).open('rb') as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            return {}
        value = json.loads(data.decode('utf-8-sig'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _atomic_json(path, document):
    data = json.dumps(document, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(data) > 65536:
        raise ValueError('Game Bar state exceeds its limit')
    temporary = path.with_name(path.name+'.tmp')
    temporary.write_bytes(data)
    for attempt in range(3):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == 2: raise
            time.sleep(.01)


class GameBarBridge(QObject):
    def __init__(self, parent=None, *, root=None, auto_timer=True):
        super().__init__(parent)
        self._root = Path(root).resolve() if root else None
        self._enabled = self._focused = self._active = self._closed = False
        self._canvas = (1920, 1080)
        self._origin = None
        self._pixel_ratio = 1.0
        self._session = str(uuid.uuid4())
        self._revision = 0
        self._channels = {}
        self._generations = {name: 0 for name in CHANNELS}
        self._cache = OrderedDict()
        self._preload = []
        self._feedback = {}
        self._pending = set()
        self._preparing = {}
        self._write_pending = False
        self._asset_sizes = None
        self._exporting_assets = set()
        self._scene_exporting_assets = set()
        self._lock = RLock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='toolkit-gamebar')
        self._timer = QTimer(self); self._timer.setInterval(100)
        self._timer.timeout.connect(self.tick)
        self._auto_timer = auto_timer
        self.status = 'Game Bar 击杀图标覆盖已关闭'

    @property
    def active(self):
        return self._active

    def configure(self, enabled, focused, canvas, *, origin=None, pixel_ratio=1.0):
        previous=(self._enabled,self._focused,self._canvas,self._origin,self._pixel_ratio)
        self._enabled = bool(enabled)
        self._focused = bool(focused)
        self._canvas = tuple(max(1, min(8192, int(n))) for n in canvas)
        self._origin = self._clean_origin(origin)
        self._pixel_ratio = max(.5,min(4.,float(pixel_ratio))) if math.isfinite(pixel_ratio) else 1.
        if self._enabled and self._root is None:
            folder = installed_state_dir()
            if folder: self._root = folder/'ToolkitBridge'
        if self._auto_timer:
            interval = 100 if self._root else 1000
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
            if enabled and not self._timer.isActive(): self._timer.start()
            elif not enabled: self._timer.stop()
        if not enabled:
            self._active=False;self.status='Game Bar 击杀图标覆盖已关闭'
            if previous[0]:self._queue_flush()
        elif previous!=(self._enabled,self._focused,self._canvas,self._origin,self._pixel_ratio):self.tick()

    @staticmethod
    def _clean_origin(origin):
        """Screen origin in physical pixels, or None when the game rect is unknown."""
        if origin is None:
            return None
        try:
            x, y = (int(round(float(value))) for value in origin)
        except (TypeError, ValueError, OverflowError):
            return None
        if not (-65536 <= x <= 65536 and -65536 <= y <= 65536):
            return None
        return x, y

    def stats(self):
        with self._lock:
            return {'pending': len(self._pending), 'cached_media': len(self._cache)}

    def _submit(self, work, done=None):
        with self._lock:
            if self._closed or len(self._pending) >= 4:
                return None
            future = self._pool.submit(work)
            self._pending.add(future)
            def complete(result):
                try:
                    value = result.result()
                    if done is not None and not self._closed: done(value)
                except Exception as error:
                    record('gamebar_export_failed', error=type(error).__name__)
                finally:
                    with self._lock:
                        self._pending.discard(result)
            future.add_done_callback(complete)
            return future

    def _snapshot(self):
        with self._lock:
            now = int(time.time()*1000)
            channels = [copy.deepcopy(item) for item in self._channels.values() if item.get('media')]
            for item in channels:
                item['geometry'] = [round(value*self._pixel_ratio,3) for value in item['geometry']]
                for part in item.get('parts', []):
                    part['geometry'] = [round(value*self._pixel_ratio,3) for value in part['geometry']]
            # Do not repeat a visible channel's frame list in preload: 512 MVP
            # paths twice exceeds the 64 KiB state limit and the widget never
            # receives the channel.
            active_paths = {path for item in channels
                            for path in (item.get('media') or {}).get('paths', [])}
            preload = [path for path in self._preload[:512] if path not in active_paths]
            canvas=dict(width=round(self._canvas[0]*self._pixel_ratio),
                        height=round(self._canvas[1]*self._pixel_ratio))
            if self._origin is not None:
                # Physical-pixel screen origin lets the widget map game coordinates
                # into its smaller pinned window without scaling the whole canvas.
                canvas['origin'] = list(self._origin)
            # Old widgets must reject scene states, not acknowledge one part
            # and accidentally hide all desktop fallback parts.
            return dict(schema=2 if any(item.get('parts') for item in channels) else 1,
                        session=self._session, revision=self._revision,
                        published_at_ms=now, valid_until_ms=now+2500,
                        enabled=self._enabled and self._focused and not self._closed,
                        canvas=canvas,
                        preload=preload, channels=channels)

    def _flush_worker(self):
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            _atomic_json(self._root/'state.json', self._snapshot())
            feedback = _read_small(self._root/'consumer.json')
            with self._lock: self._feedback = feedback
        except Exception as error:
            record('gamebar_state_failed', error=type(error).__name__,
                   message=str(error)[:200])
            raise
        finally:
            with self._lock: self._write_pending = False

    def _queue_flush(self):
        with self._lock:
            if self._write_pending or self._root is None or self._closed:
                return
            if not self._enabled and not self._root.exists():
                return
            self._write_pending = True
            if self._submit(self._flush_worker) is None:
                self._write_pending = False

    def tick(self):
        if self._closed: return
        if not self._enabled:
            self._active=False
            return
        feedback = self._feedback
        now = int(time.time()*1000)
        stamp = feedback.get('updated_at_ms', 0)
        revision = feedback.get('applied_revision', -1)
        fresh = type(stamp) in (int, float) and -500 <= now-stamp <= 2000
        pending = any(item.get('visible') and not item.get('media') for item in self._channels.values())
        connected = (feedback.get('schema') == 1 and feedback.get('session') == self._session and fresh)
        self._active = bool(self._enabled and connected and feedback.get('ready') is True
                            and feedback.get('pinned') is True and feedback.get('click_through') is True
                            and type(revision) is int and revision >= self._revision and not pending)
        if not self._enabled: self.status = 'Game Bar 击杀图标覆盖已关闭'
        elif self._root is None: self.status = '尚未安装 Game Bar 覆盖组件'
        elif not connected: self.status = '等待连接：Win+G → 小组件 → CS2 工具箱 · 击杀图标'
        elif not self._focused: self.status = 'Game Bar 已连接，进入游戏后显示击杀图标'
        elif self._origin is None: self.status = '等待定位游戏窗口'
        elif not feedback.get('pinned'): self.status = '组件已连接，请点击图钉固定'
        elif not feedback.get('click_through'): self.status = '组件已固定，请在 Game Bar 开启鼠标穿透'
        elif not feedback.get('ready'): self.status = '组件正在准备画面，请稍候'
        else: self.status = 'Game Bar 已连接、固定并启用鼠标穿透'
        self._queue_flush()

    def _store_bytes(self, data, extension='png'):
        if len(data) > MAX_ASSET_BYTES:
            raise ValueError('Game Bar image exceeds its source budget')
        name = 'assets/'+hashlib.sha256(data).hexdigest()+'.'+extension
        target = self._root/name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.resolve() != self._root.resolve()/'assets':
            raise ValueError('Game Bar asset directory was redirected')
        with self._lock:
            if self._asset_sizes is None:
                self._asset_sizes = {}
                for item in target.parent.iterdir():
                    relative='assets/'+item.name
                    if ASSET.fullmatch(relative) and item.is_file() and not item.is_symlink():
                        self._asset_sizes[relative]=item.stat().st_size
            self._exporting_assets.add(name)
            if name not in self._asset_sizes:
                # _preload is only a hint for the widget; it must not pin old
                # speculative variants so hard that a new export cannot fit.
                protected=set(self._exporting_assets)
                protected.update(self._scene_exporting_assets)
                for channel in self._channels.values():
                    protected.update((channel.get('media') or {}).get('paths', []))
                total=sum(self._asset_sizes.values())
                for old in list(self._asset_sizes):
                    if total+len(data)<=MAX_DISK_BYTES: break
                    if old in protected: continue
                    removed=self._asset_sizes.pop(old,None)
                    if removed is not None: total-=removed
                    (self._root/old).unlink(missing_ok=True)
                    self._cache=OrderedDict((key,value) for key,value in self._cache.items() if old not in value['paths'])
                if total+len(data)>MAX_DISK_BYTES:
                    raise ValueError('Game Bar active assets exceed their disk budget')
                target.write_bytes(data)
                self._asset_sizes[name]=len(data)
        return name

    def _export_image(self, image):
        if image.isNull() or image.width()*image.height() > 32*1024*1024:
            raise ValueError('Invalid Game Bar image')
        buffer = QBuffer();buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, 'PNG', 90): raise ValueError('Cannot export Game Bar image')
        return self._store_bytes(bytes(buffer.data()))

    def _export_frames(self, frames, duration, delays=None):
        with self._lock:self._exporting_assets.clear()
        if not 1 <= len(frames) <= 512 or sum(frame.sizeInBytes() for frame in frames) > 256*1024*1024:
            raise ValueError('Game Bar animation exceeds its frame budget')
        media = dict(kind='sequence' if len(frames)>1 or delays is not None else 'image',
                     paths=[self._export_image(frame) for frame in frames],
                     duration_ms=max(1,min(30000,int(duration))), loop=False)
        if delays is not None:
            if len(delays)!=len(frames) or any(type(delay) is not int or not 1<=delay<=30000 for delay in delays):
                raise ValueError('Invalid Game Bar frame timing')
            media['frame_durations_ms']=list(delays)
        return media

    def _export_path(self, path, size, max_ms):
        path = Path(path)
        if path.stat().st_size > MAX_ASSET_BYTES: raise ValueError('Game Bar source exceeds its budget')
        suffix=path.suffix.lower()
        if suffix in ('.mp4','.webm'):
            with self._lock:self._exporting_assets.clear()
            return dict(kind='video',paths=[self._store_bytes(path.read_bytes(),suffix[1:])],
                        duration_ms=max(1,min(30000,max_ms)),loop=False)
        if suffix=='.killfx':
            prepared=render_effect(path,size)
            return self._export_frames(prepared.frames,prepared.duration_ms,
                                       prepared.frame_durations_ms or None)
        reader=QImageReader(str(path));reader.setAutoTransform(True)
        dimensions=reader.size()
        if not dimensions.isValid() or dimensions.width()*dimensions.height()>32*1024*1024:
            raise ValueError('Invalid Game Bar source dimensions')
        reader.setScaledSize(dimensions.scaled(QSize(*size),Qt.KeepAspectRatio))
        if suffix!='.gif':
            return self._export_frames([reader.read()],max_ms)
        frames,delays,total,decoded=[],[],0,0
        while reader.canRead() and decoded<600 and total<max_ms:
            if self._closed: raise ValueError('Game Bar exporter stopped')
            image=reader.read()
            if image.isNull(): break
            delay=max(10,min(30000,reader.nextImageDelay()))
            delay=min(delay,max_ms-total)
            frames.append(image);delays.append(delay);total+=delay;decoded+=1
            if len(frames)>60 or sum(frame.sizeInBytes() for frame in frames)>32*1024*1024:
                # Preserve the animation clock while sampling long GIFs into a
                # bounded sequence; never retain an unbounded decoder cache.
                frames=frames[::2]
                delays=[sum(delays[i:i+2]) for i in range(0,len(delays),2)]
        if not frames: raise ValueError('Cannot decode Game Bar GIF')
        return self._export_frames(frames,total,delays)

    def _request(self, key, exporter, channel=None, geometry=None, opacity=1, started_at_ms=None):
        if not self._enabled or self._root is None: return
        generation=None
        with self._lock:
            if channel:
                if channel not in CHANNELS: raise ValueError('Unknown Game Bar channel')
                self._generations[channel]+=1;generation=self._generations[channel]
                self._revision+=1
                self._active=False
                self._channels[channel]=dict(id=channel,visible=True,opacity=max(0,min(1,float(opacity))),
                                              geometry=list(geometry),media=None)
            cached=self._cache.get(key)
            def ready(media):
                with self._lock:
                    self._cache[key]=media;self._cache.move_to_end(key)
                    while len(self._cache)>16:self._cache.popitem(last=False)
                    self._preload=list(media['paths'][:512])
                    if channel and self._generations[channel]==generation:
                        started=started_at_ms or int(time.time()*1000)
                        content={name:value for name,value in media.items() if name!='parts'}
                        self._channels[channel]['media']=dict(content,started_at_ms=started)
                        if media.get('parts'):
                            self._channels[channel]['parts']=[dict(part, media=dict(part['media'],started_at_ms=started))
                                                             for part in media['parts']]
                self._queue_flush()
            if cached:
                ready(cached);return
            future=self._preparing.get(key)
            if future is not None and not future.done():
                def use_prepared(done):
                    try:
                        if not self._closed: ready(done.result())
                    except Exception: pass
                future.add_done_callback(use_prepared)
            else:
                if channel is None: record('gamebar_prepare_export')
                # Kill-icon variants must be able to evict older speculative
                # frames; otherwise the disk budget fills and the export fails.
                self._preload=[]
                future=self._submit(exporter,ready)
                if future is not None:self._preparing[key]=future
            self._preparing={name:value for name,value in self._preparing.items() if not value.done()}

    def present_image(self, channel, image, geometry, opacity=1):
        image=QImage(image)
        key=('image',image.cacheKey(),image.width(),image.height())
        self._request(key,lambda:self._export_frames([image],30000),channel,geometry,opacity,int(time.time()*1000))

    def present_frames(self, channel, frames, duration_ms, geometry, *, frame_durations_ms=None, opacity=1):
        frames=tuple(QImage(frame) for frame in frames)
        key=('frames',tuple(frame.cacheKey() for frame in frames),int(duration_ms),tuple(frame_durations_ms or []))
        self._request(key,lambda:self._export_frames(frames,duration_ms,frame_durations_ms),
                      channel,geometry,opacity,int(time.time()*1000))

    def present_scene(self, parts, geometries):
        """Publish at most four kill parts atomically with a shared start clock."""
        parts, geometries = tuple(parts), tuple(geometries)
        if not 1 <= len(parts) <= 4 or len(parts) != len(geometries):
            raise ValueError('Invalid scene part count')
        if sum(sum(frame.sizeInBytes() for frame in part.effect.frames) for part in parts) > 48*1024*1024:
            raise ValueError('Scene exceeds its frame budget')
        for geometry in geometries:
            if len(geometry)!=4 or any(not math.isfinite(n) or abs(n)>65536 for n in geometry) or min(geometry[2:])<=0:
                raise ValueError('Invalid scene geometry')
        key=('scene',tuple((part.name, tuple(frame.cacheKey() for frame in part.effect.frames),
                           part.effect.duration_ms, tuple(part.effect.frame_durations_ms),tuple(geometry))
                          for part,geometry in zip(parts,geometries)))
        def export():
            exported=[]; paths=[]
            try:
                for index,(part,geometry) in enumerate(zip(parts,geometries)):
                    effect=part.effect
                    media=self._export_frames(effect.frames,effect.duration_ms,effect.frame_durations_ms)
                    paths.extend(media['paths'])
                    with self._lock:self._scene_exporting_assets.update(media['paths'])
                    exported.append(dict(id=f'part{index}',visible=True,opacity=1.,geometry=list(geometry),media=media))
                paths=list(dict.fromkeys(paths))
                if len(paths)>512:raise ValueError('Scene has too many exported frames')
                return dict(kind='sequence',paths=paths,duration_ms=max(part.effect.duration_ms for part in parts),parts=exported)
            finally:
                with self._lock:self._scene_exporting_assets.clear()
        left=min(g[0] for g in geometries);top=min(g[1] for g in geometries)
        bounds=(left,top,max(g[0]+g[2] for g in geometries)-left,max(g[1]+g[3] for g in geometries)-top)
        self._request(key,export,'kill',bounds,1.,int(time.time()*1000))

    def update_scene_geometry(self, geometries):
        """Move a live scene without re-exporting or restarting its clock."""
        with self._lock:
            channel = self._channels.get('kill', {})
            parts = channel.get('parts', [])
            if not parts or len(parts) != len(geometries): return
            if any(len(rect)!=4 or any(not math.isfinite(n) or abs(n)>65536 for n in rect)
                   or min(rect[2:])<=0 for rect in geometries):
                raise ValueError('Invalid scene geometry')
            for part, rect in zip(parts, geometries): part['geometry'] = list(rect)
        self._queue_flush()

    def _path_key(self,path,size,max_ms):
        info=Path(path).stat()
        return ('path',str(Path(path).resolve()),info.st_size,info.st_mtime_ns,tuple(size),max_ms)

    def present_path(self,channel,path,geometry,*,max_ms=3000,opacity=1):
        size=tuple(max(1,min(512,int(value))) for value in geometry[2:])
        try:key=self._path_key(path,size,max_ms)
        except OSError:return
        self._request(key,lambda:self._export_path(path,size,max_ms),channel,geometry,opacity,int(time.time()*1000))

    def prepare_path(self,path,size,max_ms=3000):
        if self.stats()['pending']>=2:return
        size=tuple(max(1,min(512,int(value))) for value in size)
        try:key=self._path_key(path,size,max_ms)
        except OSError:return
        self._request(key,lambda:self._export_path(path,size,max_ms))

    def update_layer(self,channel,*,visible=None,opacity=None,geometry=None):
        with self._lock:
            item=self._channels.get(channel)
            if item is None:return
            if visible is not None:item['visible']=bool(visible)
            if opacity is not None:item['opacity']=round(max(0,min(1,float(opacity))),3)
            if geometry is not None:item['geometry']=list(geometry)
        self._queue_flush()

    def clear(self,channel):
        if channel not in CHANNELS:return
        with self._lock:
            self._generations[channel]+=1
            self._channels.pop(channel,None)
            self._revision+=1
        self._queue_flush()

    def close(self,wait=False):
        if self._closed:return
        self._timer.stop();self._closed=True;self._enabled=False;self._active=False
        self._pool.shutdown(wait=wait,cancel_futures=True)
        if self._root is not None and self._root.exists():
            try:_atomic_json(self._root/'state.json',self._snapshot())
            except OSError:pass
