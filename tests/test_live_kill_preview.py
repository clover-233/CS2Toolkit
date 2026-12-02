import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from PySide6.QtCore import Qt,QPoint,QCoreApplication,QEvent
from PySide6.QtGui import QImage,QRegion
from PySide6.QtWidgets import QApplication,QWidget
from app.ui.kill_icon_screen_preview import KillIconScreenPreview

APP=QApplication.instance() or QApplication([])
def pump_until(predicate,seconds=3):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        APP.processEvents()
        if predicate():return True
        time.sleep(.005)
    return False

class LiveKillPreviewTests(unittest.TestCase):
    def preview(self):
        view=KillIconScreenPreview();view._place=lambda:None;view.resize(800,600)
        self.addCleanup(view.deleteLater);self.addCleanup(view.close)
        return view

    def test_no_media_means_no_colored_rectangle(self):
        view=self.preview()
        image=QImage(800,600,QImage.Format_ARGB32);image.fill(Qt.transparent)
        view.render(image,QPoint(),QRegion(),QWidget.DrawChildren)
        self.assertEqual(image.pixelColor(400,440).alpha(),0)

    def test_native_hud_is_prepared_as_real_independent_qt_parts_and_clears_on_hide(self):
        from app.logic import builtin_media as library
        view=self.preview()
        path=library.media_path(library.find_entry('icon',library.find_entry('icon','preset:pubg')['series'][0]))
        view.show_state((320,320),(0,0))
        view.show_media(str(path),count=3)
        self.assertTrue(pump_until(lambda:bool(view._native_kill_playback.labels)))
        self.assertEqual(view._native_kill_playback.scene.profile,'pubg')
        self.assertEqual(view._native_kill_playback.history._events[-1][2]['count'],3)
        self.assertFalse(view.gamebar_enabled)
        before=view._native_kill_playback.generation
        view.show_state((320,320),(20,-15))
        self.assertEqual(view._native_kill_playback.generation,before)
        self.assertTrue(view._native_kill_playback.labels[0].isVisible())
        view.hide()
        self.assertEqual(view._native_kill_playback.labels,[])

    def test_gif_and_static_media_are_drawn_without_placeholder_or_border(self):
        from tests.test_kill_icon_gif import two_frame_gif
        view=self.preview()
        with tempfile.TemporaryDirectory() as folder:
            gif=Path(folder)/'icon.gif';gif.write_bytes(two_frame_gif())
            view.show_state((80,60),(0,0));view.show_media(str(gif),max_ms=1000)
            self.assertTrue(pump_until(lambda:view.kill_icon_label.movie() is not None))
            self.assertFalse(view.kill_icon_label.isHidden())
            view.hide();self.assertIsNone(view.kill_icon_label.movie())
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
            path=Path(folder)/'image.png';image=QImage(32,32,QImage.Format_ARGB32)
            image.fill(Qt.transparent);image.setPixelColor(16,16,Qt.red);image.save(str(path))
            view.show_state((32,32),(0,0));view.show_media(str(path))
            self.assertFalse(view.kill_icon_label.pixmap().isNull())
            output=QImage(800,600,QImage.Format_ARGB32);output.fill(Qt.transparent)
            view.render(output,QPoint(),QRegion(),QWidget.DrawChildren)
            rect=view.kill_icon_label.geometry()
            self.assertEqual(output.pixelColor(rect.x(),rect.y()).alpha(),0)
            view.hide();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_dialog_passes_actual_selected_streak_path_to_screen_preview(self):
        from app.ui.pages.visual_page import KillIconDialog
        from tests.test_headshot_settings import Config
        from app.logic.kill_effect_presets import select_builtin_icon
        from app.logic import builtin_media
        config=Config();select_builtin_icon(config,builtin_media.find_entry('icon','preset:crossfire'))
        view=self.preview();parent=QWidget();parent.resize(900,800);parent.show()
        dialog=KillIconDialog(config,parent,screen_preview=view);dialog.show();APP.processEvents()
        try:
            dialog.position_preview_count.setValue(4)
            self.assertIn('badge_multi4',view._media_path)
            self.assertTrue(pump_until(lambda:view.kill_icon_label._effect is not None))
            before=view._native_kill_playback.generation
            dialog.replay_screen_btn.click()
            self.assertGreater(view._native_kill_playback.generation,before)
        finally:dialog.hide();dialog.deleteLater();parent.close();parent.deleteLater()
