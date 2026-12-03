"""Frameless translucent windows that display rendered 3D pet frames.

The 3D pet composites alpha-blended frames produced by
:class:`app.logic.pet3d.renderer.Pet3DRenderer`, so these windows only ever show
a ``QPixmap``.  Geometry, edit-mode dragging and the always-on-top behaviour
mirror the existing GO pet overlay so both pet types behave identically.
"""

import ctypes

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QWidget

try:  # qfluentwidgets is a hard dependency of the app, but keep this import cheap
    from qfluentwidgets import CaptionLabel
except Exception:  # pragma: no cover - fallback for tests without the package
    CaptionLabel = QLabel


class _BaseFrameWindow(QWidget):
    """Shared frame-display behaviour."""

    def __init__(self):
        super().__init__()
        self.pet_label = QLabel(self)
        self.pet_label.setScaledContents(True)
        self.pet_label.setStyleSheet('background-color: transparent;')
        self.pet_size = 260
        self._has_frame = False

    # ------------------------------------------------------------------ frames
    def set_frame(self, pixmap: QPixmap):
        if pixmap is None or pixmap.isNull():
            return
        self.pet_label.setPixmap(pixmap)
        self._has_frame = True
        self._after_frame_updated()

    def clear_frame(self):
        self.pet_label.clear()
        self._has_frame = False

    def hide_pet(self):
        self.clear_frame()
        self.hide()

    def set_size(self, size: int):
        self.pet_size = max(32, int(size))
        self._update_geometry()

    def _after_frame_updated(self):
        self.show()

    def _set_media_geometry(self):
        self.pet_label.setGeometry(self.rect())

    def _update_geometry(self):
        raise NotImplementedError


class Pet3DOverlay(_BaseFrameWindow):
    """Game overlay: translucent, click-through, always on top."""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)

        self._edit_mode = False
        self._drag_pos = None
        self.offset_x = 50
        self.offset_y = 50
        self.hide()

    # ------------------------------------------------------------------ topmost
    def ensure_on_top(self):
        if not self.isVisible():
            return
        self.raise_()
        try:
            HWND_TOPMOST = -1
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_NOACTIVATE = 0x0010
            SWP_SHOWWINDOW = 0x0040
            ctypes.windll.user32.SetWindowPos(
                int(self.winId()), HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        except Exception:
            pass

    # ------------------------------------------------------------------ edit mode
    def set_edit_mode(self, enabled: bool):
        self._edit_mode = bool(enabled)
        if self._edit_mode:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setStyleSheet(
                'background-color: rgba(255, 255, 255, 50);'
                ' border: 2px dashed #0078d4;')
            self.show()
        else:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                                | Qt.Tool | Qt.WindowTransparentForInput)
            self.setStyleSheet('background-color: transparent; border: none;')
        self.setVisible(self._edit_mode or self._has_frame)
        self.ensure_on_top()

    def _after_frame_updated(self):
        self.show()
        self.ensure_on_top()

    def hide_pet(self):
        if not self._edit_mode:
            self.clear_frame()
            self.hide()

    def set_position(self, x, y):
        self.offset_x = x
        self.offset_y = y
        self._update_geometry()

    def _update_geometry(self):
        screen = self.screen().geometry() if self.screen() else None
        if screen is None:
            self.resize(self.pet_size, self.pet_size)
        else:
            x = screen.x() + screen.width() - self.pet_size - int(self.offset_x)
            y = screen.y() + screen.height() - self.pet_size - int(self.offset_y)
            self.setGeometry(x, y, self.pet_size, self.pet_size)
        self._set_media_geometry()

    # ------------------------------------------------------------------ dragging
    def mousePressEvent(self, event):
        if self._edit_mode and event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._edit_mode and event.buttons() & Qt.LeftButton and self._drag_pos is not None:
            new_pos = event.globalPosition().toPoint() - self._drag_pos
            self.move(new_pos)
            screen = self.screen().geometry() if self.screen() else None
            if screen is not None:
                self.offset_x = screen.x() + screen.width() - new_pos.x() - self.pet_size
                self.offset_y = screen.y() + screen.height() - new_pos.y() - self.pet_size
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._edit_mode and event.button() == Qt.LeftButton:
            self._drag_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)


class Pet3DCaptureWindow(_BaseFrameWindow):
    """Separate output window for OBS capture (never topmost)."""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet('background-color: transparent;')
        self.setWindowTitle('3D 桌宠主播输出')

        self._drag_pos = None
        self._shell_enabled = False
        self._has_initial_position = False

        self.placeholder_label = CaptionLabel('3D 桌宠主播输出窗口\n可直接在 OBS 中捕获本窗口', self)
        self.placeholder_label.setAlignment(Qt.AlignCenter)
        self.placeholder_label.setWordWrap(True)
        self.placeholder_label.setStyleSheet(
            'color: rgba(255, 255, 255, 0.78);'
            'background-color: rgba(0, 0, 0, 0.26);'
            'border: 1px dashed rgba(255, 255, 255, 0.24);'
            'border-radius: 12px; padding: 12px;')
        self.placeholder_label.show()
        self.hide()

    def show_output_shell(self):
        self._shell_enabled = True
        if not self._has_frame:
            self.placeholder_label.show()
        self._update_geometry()
        self.show()

    def hide_output_shell(self):
        self._shell_enabled = False
        self.clear_frame()
        self.hide()

    def _after_frame_updated(self):
        self.placeholder_label.hide()
        self.show()

    def hide_pet(self):
        self.clear_frame()
        if self._shell_enabled:
            self.placeholder_label.show()
            self._update_geometry()
            self.show()
        else:
            self.hide()

    def _update_geometry(self):
        if not self._has_initial_position:
            screen = self.screen().availableGeometry() if self.screen() else None
            if screen is not None:
                x = screen.x() + max(0, (screen.width() - self.pet_size) // 2)
                y = screen.y() + max(0, (screen.height() - self.pet_size) // 2)
                self.setGeometry(x, y, self.pet_size, self.pet_size)
            else:
                self.resize(self.pet_size, self.pet_size)
            self._has_initial_position = True
        else:
            self.resize(self.pet_size, self.pet_size)
        self._set_media_geometry()
        self.placeholder_label.setGeometry(self.rect())

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)
