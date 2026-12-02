"""Wheel editing requires an explicitly selected numeric control."""
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QAbstractScrollArea, QAbstractSpinBox, QSlider, QWidget


def _numeric_owner(widget):
    while isinstance(widget, QWidget):
        if isinstance(widget, (QAbstractSpinBox, QSlider)):
            return widget
        widget = widget.parentWidget()
    return None


class NumericWheelGuard(QObject):
    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in (QEvent.Polish, QEvent.MouseButtonPress, QEvent.FocusIn,
                        QEvent.FocusOut, QEvent.Wheel):
            return False
        control = _numeric_owner(watched)
        if control is None:
            return False
        if kind == QEvent.Polish:
            control.setFocusPolicy(Qt.StrongFocus)  # scrolling must not acquire focus
        elif kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            control.setFocus(Qt.MouseFocusReason)
            control.setProperty('_numericWheelSelected', True)
        elif kind == QEvent.FocusIn and event.reason() in (
                Qt.MouseFocusReason, Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason):
            control.setProperty('_numericWheelSelected', True)
        elif kind == QEvent.FocusOut:
            control.setProperty('_numericWheelSelected', False)
        elif kind == QEvent.Wheel:
            focused = QApplication.focusWidget()
            selected = bool(control.property('_numericWheelSelected'))
            if not selected or not (control.hasFocus() or focused and control.isAncestorOf(focused)):
                # Event-filter cancellation does not consistently propagate a
                # wheel event through QAbstractSpinBox's internal line edit.
                # Deliver one copy to the nearest viewport instead.
                parent = control.parentWidget()
                while parent is not None:
                    if isinstance(parent, QAbstractScrollArea):
                        viewport = parent.viewport()
                        forwarded = QWheelEvent(viewport.mapFromGlobal(event.globalPosition()),
                                                event.globalPosition(), event.pixelDelta(), event.angleDelta(),
                                                event.buttons(), event.modifiers(), event.phase(), event.inverted(),
                                                event.source(), event.pointingDevice())
                        QApplication.sendEvent(viewport, forwarded)
                        event.accept()
                        return True
                    parent = parent.parentWidget()
                event.ignore()
                return True
        return False


def install_numeric_wheel_guard():
    application = QApplication.instance()
    if application is None or getattr(application, '_numeric_wheel_guard', None) is not None:
        return
    guard = NumericWheelGuard(application)
    application._numeric_wheel_guard = guard
    for widget in application.allWidgets():
        if isinstance(widget, (QAbstractSpinBox, QSlider)):
            widget.setFocusPolicy(Qt.StrongFocus)
    application.installEventFilter(guard)
