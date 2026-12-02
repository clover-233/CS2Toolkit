import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import copy
import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from app.ui.pages.visual_page import KillIconDialog

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self): self.config = {'visual': {'kill_icon_offset_x': 0, 'kill_icon_offset_y': 100}}
    def get(self, key, default=None): return self.config.get(key, default)
    def set(self, key, value): self.config[key] = copy.deepcopy(value)


def wheel(widget, delta=-120):
    local = QPointF(widget.rect().center())
    event = QWheelEvent(local, QPointF(widget.mapToGlobal(local.toPoint())), QPoint(), QPoint(0, delta),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)
    QTest.qWait(180)  # wait for the containing Fluent scroll animation


class NumericWheelFocusTests(unittest.TestCase):
    def setUp(self):
        self.config = Config()
        self.parent = QWidget(); self.parent.resize(750, 780); self.parent.show()
        self.dialog = KillIconDialog(self.config, self.parent)
        self.dialog.contents_scroll.setFixedHeight(300)
        self.dialog.show(); QTest.qWait(25)
        self.dialog.cancelButton.setFocus()

    def tearDown(self):
        self.dialog.close(); self.parent.close()
        self.dialog.deleteLater(); self.parent.deleteLater(); APP.processEvents()

    def test_hovering_numeric_controls_scrolls_page_without_changing_values_or_focus(self):
        for control in (self.dialog.x_spin, self.dialog.y_spin, self.dialog.gif_duration_spin,
                        self.dialog.width_slider, self.dialog.height_slider):
            with self.subTest(control=type(control).__name__):
                self.dialog.cancelButton.setFocus()
                before = control.value()
                self.dialog.contents_scroll.verticalScrollBar().setValue(0)
                self.assertGreater(self.dialog.contents_scroll.verticalScrollBar().maximum(), 0)
                wheel(control)
                self.assertEqual(control.value(), before)
                self.assertFalse(control.hasFocus())
                self.assertGreater(self.dialog.contents_scroll.verticalScrollBar().value(), 0)

    def test_clicking_input_enables_wheel_until_focus_moves_to_another_control(self):
        control = self.dialog.x_spin
        self.dialog.contents_scroll.ensureWidgetVisible(control)
        QTest.mouseClick(control.lineEdit(), Qt.LeftButton)
        before = control.value(); wheel(control, 120)
        self.assertGreater(control.value(), before)
        self.assertEqual(self.config.get('visual')['kill_icon_offset_x'], control.value())
        QTest.mouseClick(self.dialog.y_spin.lineEdit(), Qt.LeftButton)
        before = control.value(); wheel(control, 120)
        self.assertEqual(control.value(), before)

    def test_automatic_focus_does_not_arm_a_numeric_control(self):
        control = self.dialog.gif_duration_spin
        control.setFocus(Qt.OtherFocusReason)
        before = control.value(); wheel(control, 120)
        self.assertEqual(control.value(), before)


if __name__ == '__main__': unittest.main()
