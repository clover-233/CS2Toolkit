import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import unittest
from PySide6.QtCore import Qt,QPoint
from PySide6.QtGui import QImage,QColor,QRegion
from PySide6.QtWidgets import QApplication,QWidget

APP=QApplication.instance() or QApplication([])

class Config:
    def __init__(self,root):self.work_dir=root;self.data={'visual':{'flash_path':'keep.png','kill_icon_enabled':True}}
    def get(self,key,default=None):return self.data.get(key,default)
    def set(self,key,value):self.data[key]=copy.deepcopy(value)

class CrosshairTests(unittest.TestCase):
    def image(self,directory):
        path=Path(directory)/'半透明.png'
        image=QImage(32,32,QImage.Format_ARGB32);image.fill(Qt.transparent)
        image.setPixelColor(16,16,QColor(255,0,0,128));image.save(str(path))
        return path

    def test_geometry_is_center_relative_and_clamped(self):
        from app.logic.custom_crosshair import crosshair_geometry
        self.assertEqual(crosshair_geometry(1920,1080,{'crosshair_size':64}),(928,508,64,64))
        self.assertEqual(crosshair_geometry(800,600,{'crosshair_size':64,'crosshair_x':20,'crosshair_y':-10}),(388,258,64,64))
        self.assertEqual(crosshair_geometry(20,10,{'crosshair_size':64,'crosshair_x':99999}),(0,0,20,10))

    def test_alpha_is_preserved_and_image_is_not_decoded_every_focus_tick(self):
        from app.ui.custom_crosshair import CrosshairLayer
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            path=self.image(folder);parent=QWidget();parent.resize(800,600)
            layer=CrosshairLayer(parent)
            try:
                visual={'crosshair_path':str(path),'crosshair_enabled':True,'crosshair_size':32}
                layer.configure(visual)
                self.assertEqual(layer.image.pixelColor(16,16).alpha(),128)
                self.assertEqual(layer.geometry().getRect(),(384,284,32,32))
                with patch('app.ui.custom_crosshair.load_crosshair',side_effect=AssertionError('decoded again')):
                    layer.configure(visual);layer.relayout()
                layer.configure(dict(visual,crosshair_enabled=False))
                self.assertFalse(layer.enabled)
            finally:parent.close();parent.deleteLater()

    def test_opacity_percentage_multiplies_source_alpha_without_changing_image(self):
        from app.ui.custom_crosshair import CrosshairLayer
        with tempfile.TemporaryDirectory() as folder:
            path=self.image(folder);parent=QWidget();parent.resize(800,600)
            layer=CrosshairLayer(parent)
            try:
                for percent,expected in ((100,128),(50,64),(0,0)):
                    layer.configure({'crosshair_enabled':True,'crosshair_path':str(path),
                                     'crosshair_size':32,'crosshair_opacity':percent})
                    output=QImage(32,32,QImage.Format_ARGB32);output.fill(Qt.transparent)
                    layer.render(output,QPoint(),QRegion(),QWidget.DrawChildren)
                    self.assertAlmostEqual(output.pixelColor(16,16).alpha(),expected,delta=1)
                    self.assertEqual(output.pixelColor(0,0).alpha(),0)
                    self.assertEqual(layer.image.pixelColor(16,16).alpha(),128)
            finally:parent.deleteLater()

    def test_library_stores_selected_image_and_keeps_flash_configuration_separate(self):
        from app.ui.crosshair_dialog import CrosshairDialog
        with tempfile.TemporaryDirectory() as folder:
            config=Config(folder);path=self.image(folder);parent=QWidget();parent.resize(900,800)
            dialog=CrosshairDialog(config,parent)
            try:
                dialog.add_images([str(path)])
                self.assertEqual(dialog.controls['crosshair_opacity'].value(),100)
                dialog.controls['crosshair_opacity'].setValue(43)
                self.assertEqual(dialog.preview.layer.settings['crosshair_opacity'],43)
                self.assertEqual(config.get('visual').get('crosshair_path'),None)
                dialog.accept()
                visual=config.get('visual')
                self.assertEqual(visual['flash_path'],'keep.png')
                self.assertTrue(visual['kill_icon_enabled'])
                self.assertEqual(visual['crosshair_opacity'],43)
                stored=Path(visual['crosshair_path'])
                self.assertTrue(stored.is_file());self.assertNotEqual(stored,path)
                self.assertTrue(stored.is_relative_to(Path(folder)/'crosshair_images'))
                self.assertEqual(visual['crosshair_collections'][0]['selected'],dialog.current_image()['id'])
                self.assertFalse(hasattr(dialog,'play_mode_combo'))
            finally:dialog.close();parent.deleteLater();dialog.deleteLater()

    def test_cancel_import_keeps_config_and_does_not_create_managed_files(self):
        from app.ui.crosshair_dialog import CrosshairDialog
        with tempfile.TemporaryDirectory() as folder:
            config=Config(folder);before=copy.deepcopy(config.data);parent=QWidget();parent.resize(900,800)
            dialog=CrosshairDialog(config,parent)
            try:
                dialog.add_images([str(self.image(folder))]);dialog.reject()
                self.assertEqual(config.data,before)
                self.assertFalse((Path(folder)/'crosshair_images').exists())
            finally:parent.deleteLater();dialog.deleteLater()

    def test_drop_uses_library_selection_and_preview_closes_on_cancel(self):
        from app.ui.crosshair_dialog import CrosshairDialog
        from PySide6.QtCore import QMimeData,QUrl
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            config=Config(folder);parent=QWidget();parent.resize(900,800)
            dialog=CrosshairDialog(config,parent)
            try:
                mime=QMimeData();mime.setUrls([QUrl.fromLocalFile(str(self.image(folder)))])
                event=Mock();event.mimeData.return_value=mime
                dialog.dropEvent(event)
                event.acceptProposedAction.assert_called_once()
                self.assertTrue(dialog.preview.isVisible())
                dialog.controls['crosshair_x'].setValue(23)
                self.assertEqual(dialog.preview.layer.settings['crosshair_x'],23)
                dialog.hide()
                self.assertFalse(dialog.preview.isVisible())
            finally:dialog.preview.close();parent.deleteLater();dialog.deleteLater()

    def test_removing_saved_image_cleans_only_managed_copy(self):
        from app.ui.crosshair_dialog import CrosshairDialog
        with tempfile.TemporaryDirectory() as folder:
            config=Config(folder);source=self.image(folder);parent=QWidget();parent.resize(900,800)
            first=CrosshairDialog(config,parent);first.add_images([str(source)]);first.accept()
            stored=Path(config.get('visual')['crosshair_path'])
            second=CrosshairDialog(config,parent)
            try:
                second._remove();second.accept()
                self.assertTrue(source.is_file())
                self.assertFalse(stored.exists())
                self.assertEqual(config.get('visual')['crosshair_path'],'')
            finally:
                first.preview.close();second.preview.close();parent.deleteLater();first.deleteLater();second.deleteLater()
