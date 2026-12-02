from pathlib import Path
from PySide6.QtCore import Qt,QRect,QTimer
from PySide6.QtGui import QImage,QPainter
from PySide6.QtWidgets import QWidget
from ..logic.custom_crosshair import crosshair_geometry,load_crosshair,number

class CrosshairLayer(QWidget):
    def __init__(self,parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.image=QImage();self.settings={};self.enabled=False;self.suspended=False;self._source=None
        self.hide()

    def configure(self,visual):
        self.settings={key:visual.get(key) for key in ('crosshair_size','crosshair_x','crosshair_y','crosshair_opacity')}
        path=visual.get('crosshair_path') or ''
        try:
            stamp=Path(path).stat();key=(path,stamp.st_size,stamp.st_mtime_ns)
        except OSError:key=(path,None)
        if key!=self._source:
            self._source=key
            try:self.image=load_crosshair(path)
            except (OSError,ValueError,TypeError):self.image=QImage()
        self.enabled=bool(visual.get('crosshair_enabled') and not self.image.isNull())
        self.relayout();self.update()

    def relayout(self):
        parent=self.parentWidget()
        self.setGeometry(*crosshair_geometry(parent.width(),parent.height(),self.settings))
        if not self.enabled:self.hide()

    def paintEvent(self,event):
        if self.image.isNull():return
        size=self.image.size().scaled(self.size(),Qt.KeepAspectRatio)
        target=QRect((self.width()-size.width())//2,(self.height()-size.height())//2,size.width(),size.height())
        painter=QPainter(self);painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setOpacity(number(self.settings.get('crosshair_opacity'),100,0,100)/100.)
        painter.drawImage(target,self.image)

class CrosshairPreview(QWidget):
    def __init__(self,window):
        super().__init__(None,Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|Qt.Tool|
                         Qt.WindowTransparentForInput|Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground);self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.window_owner=window;self.layer=CrosshairLayer(self)
        self.runtime=getattr(getattr(window,'visual_handler',None),'overlay',None)
        self.timer=QTimer(self);self.timer.timeout.connect(self._place);self.timer.setInterval(500)

    def show_state(self,visual):
        if self.runtime is not None:self.runtime.crosshair.suspended=True
        self._place();self.layer.configure(dict(visual,crosshair_enabled=True))
        if self.layer.enabled:
            self.show();self.layer.show();self.layer.raise_();self.timer.start()
        else:self.hide();self.timer.stop()

    def _place(self):
        tracker=getattr(self.runtime,'game_window',None)
        geometry=tracker.client_geometry(tracker.hwnd) if tracker is not None else None
        if geometry:tracker.place_overlay(int(self.winId()),geometry)
        else:
            screen=self.window_owner.screen() if self.window_owner is not None else self.screen()
            if screen is not None:self.setGeometry(screen.geometry())
        self.layer.relayout()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'layer'):self.layer.relayout()

    def closeEvent(self,event):
        self.timer.stop()
        if self.runtime is not None:self.runtime.crosshair.suspended=False
        super().closeEvent(event)
