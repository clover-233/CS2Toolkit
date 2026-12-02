"""Theme updates must settle without nested stylesheet mutation or dead callbacks."""
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme, qconfig, setTheme, setThemeColor
from shiboken6 import isValid
from app.ui import pet3d_setting_widget as module

APP = QApplication.instance() or QApplication([])


class Config:
    def __init__(self): self.data = {}
    def get(self, key, default=None): return self.data.get(key, default)
    def set(self, key, value): self.data[key] = value


class StyleCounter(QObject):
    def __init__(self, root):
        super().__init__()
        self.root = root
        self.count = 0
    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.StyleChange
                and (watched is self.root or self.root.isAncestorOf(watched))):
            self.count += 1
        return False


class BoundedWidget(module.Pet3DSettingWidget):
    """Cap unexpected callbacks so the regression fails before a native storm."""
    def __init__(self, *args, **kwargs):
        self.theme_calls = 0
        self.blocked_calls = 0
        super().__init__(*args, **kwargs)
    def apply_theme_style(self):
        self.theme_calls += 1
        if self.theme_calls > 50:
            self.blocked_calls += 1
            return
        super().apply_theme_style()


class ThemeTests(unittest.TestCase):
    def setUp(self):
        self.old_theme = qconfig.theme
        self.old_theme_color = QColor(qconfig.get(qconfig.themeColor))
        p = patch.object(module.models_store, 'list_models', return_value=[])
        p.start(); self.addCleanup(p.stop)
        self.widget = BoundedWidget(Config())
        self.addCleanup(self.dispose)
        APP.processEvents()
        self.widget.theme_calls = 0

    def dispose(self):
        if isValid(self.widget):
            self.widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        setTheme(self.old_theme, save=False)
        setThemeColor(self.old_theme_color, save=False)
        APP.processEvents()

    def test_reapplying_same_theme_does_not_repolish_descendants(self):
        counter = StyleCounter(self.widget)
        APP.installEventFilter(counter)
        try:
            for _ in range(3): self.widget.apply_theme_style()
        finally:
            APP.removeEventFilter(counter)
        self.assertEqual(counter.count, 0)

    def test_style_change_defers_and_coalesces_theme_work(self):
        for _ in range(8):
            QCoreApplication.sendEvent(self.widget, QEvent(QEvent.Type.StyleChange))
        self.assertEqual(self.widget.theme_calls, 0,
                         'Qt stylesheet traversal must return before custom styles change')
        APP.processEvents()
        self.assertEqual(self.widget.theme_calls, 1)
        self.assertEqual(self.widget.blocked_calls, 0)

    def test_queued_theme_work_is_cancelled_with_widget_destruction(self):
        QCoreApplication.sendEvent(self.widget, QEvent(QEvent.Type.PaletteChange))
        self.assertEqual(self.widget.theme_calls, 0)
        self.widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(self.widget))
        APP.processEvents()
        self.assertEqual(self.widget.theme_calls, 0)

    def test_global_theme_changes_update_cards_and_settle_after_rebuild(self):
        for theme, background in [(Theme.DARK, 'rgba(255, 255, 255, 0.043)'),
                                  (Theme.LIGHT, 'rgba(255, 255, 255, 0.6)')]:
            with self.subTest(theme=theme):
                self.widget.reload_from_config()
                self.widget.theme_calls = 0
                setTheme(theme, save=False)
                setThemeColor('#19a9c3', save=False)
                APP.processEvents()
                self.assertIn(background, self.widget.binding_card.styleSheet())
                self.assertIn(background, self.widget.gsi_card.styleSheet())
                for row in self.widget._binding_rows + self.widget._gsi_rows:
                    self.assertIn(background, row.styleSheet())
                self.assertEqual(self.widget.blocked_calls, 0)
                calls = self.widget.theme_calls
                APP.processEvents()
                self.assertEqual(self.widget.theme_calls, calls)


if __name__ == '__main__':
    unittest.main()
