import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import unittest
from PySide6.QtCore import QPoint,Qt
from PySide6.QtWidgets import QApplication,QWidget,QVBoxLayout
from app.ui.pages.visual_page import KillIconDialog
from tests.test_headshot_settings import Config

APP=QApplication.instance() or QApplication([])

def settle():
    for _ in range(12):APP.processEvents()

class DialogResponsivenessTests(unittest.TestCase):
    def test_nested_page_dialog_stays_aligned_when_window_is_moved_on_desktop(self):
        window=QWidget();window.resize(900,700)
        page=QWidget(window);page.setGeometry(70,50,800,620)
        window.move(300,160);window.show();settle()
        dialog=KillIconDialog(Config(),page);dialog.show();settle()
        try:
            for position in ((300,160),(510,230),(-250,90)):
                window.move(*position);settle()
                self.assertEqual(dialog.mapToGlobal(QPoint(0,0)),page.mapToGlobal(QPoint(0,0)),
                                 f'child={not dialog.isWindow()}, position={position}')
                for button in (dialog.yesButton,dialog.cancelButton):
                    top_left=button.mapTo(page,QPoint(0,0))
                    self.assertTrue(page.rect().contains(top_left))
                    self.assertTrue(page.rect().contains(top_left+QPoint(button.width()-1,button.height()-1)))
        finally:dialog.close();window.close();dialog.deleteLater();window.deleteLater();settle()

    def test_open_dialog_reflows_when_maximized_parent_is_restored(self):
        window=QWidget();window.resize(1400,1000)
        page=QWidget();layout=QVBoxLayout(window);layout.addWidget(page)
        window.show();settle()
        dialog=KillIconDialog(Config(),page);dialog.show();settle()
        try:
            tall=dialog.contents_scroll.height()
            for width,height in ((740,600),(640,480),(1400,1000)):
                window.resize(width,height);settle()
                self.assertEqual(dialog.size(),page.size())
                self.assertTrue(dialog.rect().contains(dialog.widget.geometry()))
                for button in (dialog.yesButton,dialog.cancelButton):
                    position=button.mapTo(dialog,QPoint(0,0))
                    self.assertTrue(dialog.rect().contains(position),button.text())
                    self.assertTrue(dialog.rect().contains(position+QPoint(button.width()-1,button.height()-1)),button.text())
                if height==600:self.assertLess(dialog.contents_scroll.height(),tall)
                scroll=dialog.contents_scroll
                if scroll.widget().width()>scroll.viewport().width():
                    self.assertGreater(scroll.horizontalScrollBar().maximum(),0)
                    self.assertFalse(scroll.scrollDelagate.hScrollBar.isHidden())
                    scroll.horizontalScrollBar().setValue(scroll.horizontalScrollBar().maximum())
                    settle()
                    self.assertLess(scroll.widget().x(),0)
        finally:dialog.close();window.close();dialog.deleteLater();window.deleteLater();settle()
