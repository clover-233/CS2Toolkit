"""Live 1:1 kill-icon preview drawn over the game screen while settings change."""
import os
from PySide6.QtCore import QRect, Qt, QTimer, QPropertyAnimation, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget
from PySide6.QtMultimedia import QMediaPlayer
from app.logic.audio_output_manager import create_audio_output
from PySide6.QtMultimediaWidgets import QVideoWidget
from .kill_icon_label import KillIconLabel
from app.logic.native_kill_playback import NativePlayback

from app.logic.kill_icon_config import kill_icon_geometry

class _QtPreviewTransport:
    """Preview stays on Qt; it never publishes to the installed Game Bar widget."""
    def clear(self,*args):pass
    def update_scene_geometry(self,*args):pass

class _PreviewOpacity:
    def setOpacity(self,value):pass


class KillIconScreenPreview(QWidget):
    thumbnailReady=Signal(object)
    playbackStatus=Signal(str)
    """A click-through topmost window showing the icon at its real position.

    The window is placed over the CS2 client with the same physical-pixel
    ``place_overlay`` call used by the live overlay, so the preview uses the
    exact same logical-pixel geometry as the runtime even on scaled displays.
    Without a visible game window it covers the settings window's screen.
    """

    def __init__(self, window=None):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowTransparentForInput
                 | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self._window = window
        self._icon_size = (120, 120)
        self._offsets = (0, 0)
        self._pixmap = None
        self._media_key=None;self._media_path='';self._count=1;self._max_ms=3000
        self._media_done=False
        self.gamebar_enabled=False;self.gamebar=_QtPreviewTransport()
        self._preview_active=True;self._game_origin=None;self._gamebar_kill_until=0.
        self.kill_icon_label=KillIconLabel(self);self.kill_icon_label.hide()
        self.kill_video_widget=QVideoWidget(self);self.kill_video_widget.hide()
        self.kill_media_player=QMediaPlayer(self);self._audio=create_audio_output(self);self._audio.setVolume(0)
        self.kill_media_player.setAudioOutput(self._audio);self.kill_media_player.setVideoOutput(self.kill_video_widget)
        self.kill_icon_timer=QTimer(self)
        self.kill_icon_opacity_effect=_PreviewOpacity()
        self.kill_icon_fade_in=QPropertyAnimation(self);self.kill_icon_fade_out=QPropertyAnimation(self)
        self.kill_video_fade_in=QPropertyAnimation(self);self.kill_video_fade_out=QPropertyAnimation(self)
        self._native_kill_playback=NativePlayback(self)
        self._placement_timer=QTimer(self);self._placement_timer.setInterval(500)
        self._placement_timer.timeout.connect(self._place)
        self.kill_icon_label.finished.connect(self._finished)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle('击杀图标预览')

    def show_state(self, icon_size, offsets, pixmap=None):
        try:
            self._icon_size = (max(1, int(icon_size[0])), max(1, int(icon_size[1])))
            self._offsets = (int(offsets[0]), int(offsets[1]))
        except (TypeError, ValueError, OverflowError, IndexError):
            return
        self._pixmap = pixmap
        if not self.isVisible():
            self.show()
        self._place()
        self._layout_parts()
        self._placement_timer.start()
        self.update()

    def show_media(self,path,*,count=1,max_ms=3000,force=False):
        path=str(path or '')
        try:stamp=os.stat(path);signature=(stamp.st_size,stamp.st_mtime_ns)
        except OSError:signature=None
        key=(path,signature,self._icon_size,int(count),int(max_ms))
        if not force and key==self._media_key and not self._media_done:return
        self._media_key=key;self._media_path=path;self._count=int(count);self._max_ms=int(max_ms)
        self._media_done=False
        self._native_kill_playback.clear();self.kill_icon_label.clear_media();self.kill_icon_label.hide()
        self.kill_media_player.stop();self.kill_video_widget.hide();self._pixmap=None
        if not signature:
            self.playbackStatus.emit('请先选择可读取的素材');self.update();return
        self._layout_parts();self.playbackStatus.emit('正在预览实际效果')
        if path.lower().endswith('.killfx'):
            self._native_kill_playback.play(path,{'count':max(1,int(count)),'weapon':'AK-47',
                'target':'敌方玩家','reward':300,'score':max(1,int(count))*300,'headshot':False})
        elif path.lower().endswith(('.mp4','.webm','.avi')):
            self.kill_media_player.setSource(QUrl.fromLocalFile(path))
            self.kill_video_widget.show();self.kill_media_player.play()
        elif self.kill_icon_label.set_media(path,max_ms):
            self.kill_icon_label.show()
        else:self.playbackStatus.emit('素材无法读取')
        self.update()

    def replay(self):
        self.show_media(self._media_path,count=self._count,max_ms=self._max_ms,force=True)

    def _layout_parts(self):
        rect=kill_icon_geometry(self.width(),self.height(),*self._icon_size,*self._offsets)
        self.kill_icon_label.setGeometry(*rect);self.kill_video_widget.setGeometry(*rect)
        self._native_kill_playback.relayout()

    def _sync_media_visibility(self):
        playback=self._native_kill_playback
        if playback.scene is not None and playback.scene.parts:
            effect=playback.scene.parts[0].effect
            self.thumbnailReady.emit(effect.frames[len(effect.frames)//2])
        elif self.kill_icon_label._effect is not None:
            effect=self.kill_icon_label._effect
            self.thumbnailReady.emit(effect.frames[len(effect.frames)//2])
        elif self.kill_icon_label.isHidden():self._finished()
        self.update()

    def _finished(self):
        self._media_done=True;self.playbackStatus.emit('播放结束，可点击重播')

    def _place(self):
        handler = getattr(self._window, 'visual_handler', None)
        tracker = getattr(handler, 'game_window', None) if handler is not None else None
        geometry = None
        if tracker is not None:
            try:
                geometry = tracker.client_geometry(tracker.hwnd)
            except Exception:
                geometry = None
        if geometry and geometry[2] > 1 and geometry[3] > 1:
            try:
                tracker.place_overlay(int(self.winId()), geometry)
                self._layout_parts()
                return
            except Exception:
                pass
        screen = self._window_screen()
        if screen is not None and self.geometry() != screen.geometry():
            self.setGeometry(screen.geometry())

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'_native_kill_playback'):self._layout_parts()

    def hideEvent(self,event):
        self._placement_timer.stop();self._native_kill_playback.clear()
        self.kill_icon_label.clear_media();self.kill_icon_label.hide()
        self.kill_media_player.stop();self.kill_media_player.setSource(QUrl());self.kill_video_widget.hide()
        self._media_key=None;self._pixmap=None
        super().hideEvent(event)

    def closeEvent(self,event):
        self._native_kill_playback.close()
        super().closeEvent(event)

    def _window_screen(self):
        window = self._window.window() if self._window is not None else None
        if window is not None and window.screen() is not None:
            return window.screen()
        return self.screen() or QGuiApplication.primaryScreen()

    def paintEvent(self, event):
        width, height = self.width(), self.height()
        if width < 2 or height < 2:
            return
        x, y, w, h = kill_icon_geometry(width, height, self._icon_size[0], self._icon_size[1],
                                        self._offsets[0], self._offsets[1])
        rect = QRect(x, y, w, h)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._media_path and self._pixmap is not None and not self._pixmap.isNull():
            painter.drawPixmap(rect, self._pixmap)
        painter.end()
