"""Independent event ages for native HUDs; never restarts older kills."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

from PySide6.QtCore import QObject, Signal, QTimer
from . import builtin_media
from .builtin_effects import effect_cache
from .flash_diagnostics import record
from .native_effect_profiles import concurrency_limit, lifetime_ms, render_native


class NativeHistory:
    def __init__(self):
        self.clear()

    def clear(self):
        self._profile=None
        self._events=[]

    def push(self, profile, identity, now, lifetime, limit, feedback=None):
        if (self._profile != profile or
                (self._events and now < self._events[-1][1])):
            self.clear()
        self._profile=profile
        self._events=[item for item in self._events if (now-item[1])*1000 < lifetime]
        self._events.append((identity,now,dict(feedback) if isinstance(feedback,dict) else None))
        self._events=self._events[-max(1,min(30,limit)):]
        return tuple(dict({'image_id':value,'age_ms':max(0,round((now-stamp)*1000))},
                          **({'feedback':context} if context is not None else {}))
                     for value,stamp,context in self._events)


def _remaining(effect, elapsed):
    delays=effect.frame_durations_ms or tuple(
        round((i+1)*effect.duration_ms/len(effect.frames))-round(i*effect.duration_ms/len(effect.frames))
        for i in range(len(effect.frames)))
    elapsed=max(0,min(effect.duration_ms-1,int(elapsed)))
    for index,delay in enumerate(delays):
        if elapsed<delay:
            remaining=(delay-elapsed,)+tuple(delays[index+1:])
            return effect.frames[index:],sum(remaining),remaining
        elapsed-=delay
    return effect.frames[-1:],1,(1,)


class NativePlayback(QObject):
    completed=Signal(object)

    def __init__(self, overlay):
        super().__init__(overlay)
        self.overlay=overlay
        self.history=NativeHistory()
        self.generation=0
        self.closed=False
        self._pending=[]
        self._owned=set()
        self._executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='native-kill')
        self.labels=[]
        self.scene=None
        self._scene_indices=[]
        self._warm_keys=set()
        self._scene_timer=QTimer(self);self._scene_timer.setSingleShot(True)
        self._scene_timer.timeout.connect(self._finish_scene)
        self.completed.connect(self._ready)

    def clear(self):
        self.generation+=1
        self.history.clear()
        for future in self._owned:future.cancel()
        self._pending=[future for future in self._pending if not future.done()]
        self._owned={future for future in self._owned if not future.done()}
        self._scene_timer.stop()
        for label in self.labels:
            label.clear_media();label.hide();label.deleteLater()
        if self.labels:
            self.overlay._gamebar_kill_until=0.
            self.overlay.gamebar.clear('kill')
        self.labels=[];self.scene=None

    def _finish_scene(self):
        if any(not future.done() for future in self._pending):
            # The old lifetime can end while the next kill is on the worker.
            # Discard only the expired visual, never the new generation.
            for label in self.labels:
                label.clear_media();label.hide();label.deleteLater()
            self.labels=[];self.scene=None
        else:self.clear()
        self.overlay._sync_media_visibility()

    def close(self):
        self.closed=True
        self.clear()
        self._executor.shutdown(wait=False,cancel_futures=True)

    def play(self,path,feedback=None):
        if self.closed:return False
        if not str(path).lower().endswith('.killfx'):
            self.clear();return False
        try:
            with Path(path).open('rb') as stream:description=stream.read(16385)
            if len(description)>16384:return False
            document=json.loads(description)
            animation=document.get('animation',{})
            native=animation.get('type')=='native'
            if not native and animation.get('type') not in ('pop','slide','pulse','atlas','layers'):
                self.clear();return False
            profile=animation.get('profile') if native else None
            lifetime=lifetime_ms(profile) if native else 0
            full=native and bool(document.get('hud'))
            if full:
                from .native_hud_scene import LIFETIMES, LIMITS, prepare_scene
                lifetime=LIFETIMES[profile];limit=LIMITS[profile]
            else:limit=concurrency_limit(profile) if native else 1
            overlay=self.overlay
            now=time.monotonic()
            if native:
                events=self.history.push(profile,document['image_id'],now,lifetime,limit,feedback if full else None)
            else:
                self.history.clear();events=()
            self.generation+=1;generation=self.generation
            size=(overlay.kill_icon_label.width(),overlay.kill_icon_label.height())
            self._pending=[future for future in self._pending if not future.done()]
            # Replace obsolete queued work; at most one running + one queued.
            for future in self._owned:future.cancel()
            self._pending=[future for future in self._pending if not future.done()]
            self._owned={future for future in self._owned if not future.done()}
            if len(events)<=1 and not full:
                future=effect_cache().preparation(path,size)
            else:
                # The shared global prewarm uses a different worker. It must
                # not consume our one-running/one-queued composition slots.
                if len(self._owned)>=2:return True
                root=builtin_media.library_root()
                future=self._executor.submit(prepare_scene if full else render_native,document,description,size,root,events)
                self._owned.add(future)
            if future is None:
                record('native_kill_deferred',profile=profile)
                return True
            self._pending.append(future)
            def complete(result):
                try:
                    effect=result.result()
                    if effect is not None and not self.closed:
                        self.completed.emit((generation,now,effect))
                except Exception as error:
                    if not result.cancelled():record('native_kill_prepare_failed',error=type(error).__name__)
            future.add_done_callback(complete)
            return True
        except (OSError,ValueError,KeyError,TypeError):
            self.clear()
            return False

    def _ready(self,result):
        generation,started,effect=result
        if self.closed or generation!=self.generation:return
        elapsed=max(0,round((time.monotonic()-started)*1000))
        if elapsed>=effect.duration_ms:return
        if hasattr(effect,'parts'):
            self._ready_scene(effect,elapsed)
            return
        overlay=self.overlay
        self._scene_timer.stop()
        for label in self.labels:
            label.clear_media();label.hide();label.deleteLater()
        self.labels=[];self.scene=None;self._scene_indices=[]
        for animation in (overlay.kill_icon_fade_in,overlay.kill_icon_fade_out,
                          overlay.kill_video_fade_in,overlay.kill_video_fade_out):animation.stop()
        overlay.kill_icon_timer.stop()
        overlay.kill_video_widget.hide();overlay.kill_media_player.stop()
        overlay.kill_icon_opacity_effect.setOpacity(1)
        overlay.kill_icon_label.set_prepared_effect(effect,elapsed)
        overlay.kill_icon_label.show()
        if overlay.gamebar_enabled and not overlay._preview_active and getattr(overlay,'_game_origin',True) is not None:
            overlay._gamebar_kill_until=time.monotonic()+(effect.duration_ms-elapsed)/1000
            geometry=list(overlay.kill_icon_label.geometry().getRect())
            # The same prepared pixels feed both consumers. Skip CPU time
            # already spent preparing instead of restarting the event clock.
            frames,duration,delays=_remaining(effect,elapsed)
            overlay.gamebar.present_frames('kill',frames,duration,geometry,
                                          frame_durations_ms=delays)
        overlay._sync_media_visibility()
        record('native_kill_ready',duration_ms=effect.duration_ms,prepare_ms=elapsed,
               frames=len(effect.frames))

    def scene_geometries(self):
        from .native_hud_scene import scene_geometries
        overlay=self.overlay
        return scene_geometries(self.scene,(overlay.width(),overlay.height()),
                                overlay.kill_icon_label.geometry().getRect()) if self.scene is not None else []

    def relayout(self):
        geometries = self.scene_geometries()
        for label, rect in zip(self.labels, geometries): label.setGeometry(*rect)
        if geometries:
            self.overlay.gamebar.update_scene_geometry([geometries[i] for i in self._scene_indices])

    def prewarm_sources(self, paths):
        root=builtin_media.library_root()
        def warm(path):
            from .native_hud_scene import _cached_source, _font
            try:
                document=json.loads(Path(path).read_text(encoding='utf-8'))
                if document.get('hud'):
                    _cached_source(document['image_id'], root)
                    _font(12)
            except (OSError, ValueError, KeyError): pass
        for path in paths:
            if path not in self._warm_keys and len(self._warm_keys)<64:
                self._warm_keys.add(path); self._executor.submit(warm, path)

    def _ready_scene(self,scene,elapsed):
        from .native_hud_scene import ScenePart
        from ..ui.kill_icon_label import KillIconLabel
        from .builtin_effects import PreparedEffect
        overlay=self.overlay
        for animation in (overlay.kill_icon_fade_in,overlay.kill_icon_fade_out,
                          overlay.kill_video_fade_in,overlay.kill_video_fade_out):animation.stop()
        overlay.kill_icon_timer.stop();overlay.kill_icon_label.clear_media();overlay.kill_icon_label.hide()
        overlay.kill_video_widget.hide();overlay.kill_media_player.stop()
        overlay.kill_icon_opacity_effect.setOpacity(1.)
        for label in self.labels:
            label.clear_media();label.hide();label.deleteLater()
        self.labels=[];self.scene=scene;self._scene_indices=[]
        geometry=self.scene_geometries()
        parts=[];positions=[]
        for index,(part,rect) in enumerate(zip(scene.parts,geometry)):
            label=KillIconLabel(overlay, keep_on_parent_hide=True);label.setGeometry(*rect)
            self.labels.append(label)
            if elapsed>=part.effect.duration_ms:continue
            self._scene_indices.append(index)
            label.set_prepared_effect(part.effect,elapsed);label.show()
            frames,duration,delays=_remaining(part.effect,elapsed)
            prepared=PreparedEffect(part.effect.key,frames,duration,part.effect.source,
                                    part.effect.source_signature,part.effect.dependencies,delays)
            parts.append(ScenePart(part.name,prepared,part.anchor,part.offset,part.size));positions.append(rect)
        self._scene_timer.start(max(1,scene.duration_ms-elapsed))
        if overlay.gamebar_enabled and not overlay._preview_active and overlay._game_origin is not None and parts:
            overlay._gamebar_kill_until=time.monotonic()+(scene.duration_ms-elapsed)/1000
            overlay.gamebar.present_scene(parts,positions)
        overlay._sync_media_visibility()
        record('native_scene_ready',profile=scene.profile,prepare_ms=elapsed,
               duration_ms=scene.duration_ms,parts=len(parts),bytes=scene.byte_count)


def try_play_native(overlay,path,feedback=None):
    playback=getattr(overlay,'_native_kill_playback',None)
    if playback is None:
        playback=overlay._native_kill_playback=NativePlayback(overlay)
    return playback.play(path,feedback)


def clear_native(overlay, *, close=False):
    playback=getattr(overlay,'_native_kill_playback',None)
    if playback is not None:
        playback.close() if close else playback.clear()
