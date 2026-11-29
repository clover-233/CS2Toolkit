from PySide6.QtCore import QRect, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QWidget
from qfluentwidgets import CaptionLabel, DoubleSpinBox, InfoBar, MessageBoxBase, PushButton, SubtitleLabel

from app.logic.mvp_banner_layout import (
    DEFAULT_MVP_BANNER_LAYOUT, MVP_BANNER_LAYOUT_RANGES, mvp_banner_rect, normalize_mvp_banner_layout,
)
from app.ui.mvp_banner import MvpBanner


class MvpBannerPlacementPreview(QWidget):
    position_changed = Signal(float, float)

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.banner = MvpBanner(self)
        self.banner.set_content(**content)
        self._placement = normalize_mvp_banner_layout()
        self._screenshot = QPixmap()
        self._drag_offset = None

    def set_placement(self, placement):
        self._placement = placement
        self.banner.setGeometry(mvp_banner_rect(self._viewport(), placement))

    def load_screenshot(self, path):
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid():
            return False
        if size.width() > 1920 or size.height() > 1080:
            reader.setScaledSize(size.scaled(1920, 1080, Qt.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            return False
        self._screenshot = QPixmap.fromImage(image)
        self.set_placement(self._placement)
        self.update()
        return True

    def _viewport(self):
        aspect = self._screenshot.size() if not self._screenshot.isNull() else QSize(16, 9)
        size = aspect.scaled(self.size(), Qt.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                     size.width(), size.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_placement(self._placement)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#14181e'))
        viewport = self._viewport()
        if self._screenshot.isNull():
            painter.fillRect(viewport, QColor('#29323b'))
        else:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(viewport, self._screenshot)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.banner.geometry().contains(event.position().toPoint()):
            self._drag_offset = event.position() - self.banner.pos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            viewport = self._viewport()
            top_left = event.position() - self._drag_offset
            left = min(max(0, top_left.x() - viewport.x()), viewport.width() - self.banner.width())
            top = min(max(0, top_left.y() - viewport.y()), viewport.height() - self.banner.height())
            center_x = (left + self.banner.width() / 2) * 100 / viewport.width()
            self.position_changed.emit(center_x, top * 100 / viewport.height())
            event.accept()
            return
        self.setCursor(Qt.OpenHandCursor if self.banner.geometry().contains(event.position().toPoint())
                       else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class MvpBannerPlacementDialog(MessageBoxBase):
    def __init__(self, content, placement, parent):
        super().__init__(parent)
        self.widget.setMinimumWidth(580)
        self.yesButton.setText('应用')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('调整横条位置和大小', self))
        hint = CaptionLabel('拖动横条移动位置，也可以输入百分比。导入完整的游戏截图可对照原版横条。', self)
        hint.setWordWrap(True)
        self.viewLayout.addWidget(hint)

        self.preview = MvpBannerPlacementPreview(content, self)
        self.preview.setFixedHeight(264)
        self.preview.position_changed.connect(self._move_banner)
        self.viewLayout.addWidget(self.preview)

        fields = QGridLayout()
        self._fields = {}
        for column, (key, label_text) in enumerate((
            ('center_x', '水平中心'), ('top', '距顶部'), ('width', '横条宽度'),
        )):
            field = DoubleSpinBox(self)
            field.setDecimals(1)
            field.setRange(*MVP_BANNER_LAYOUT_RANGES[key])
            field.setSingleStep(.5)
            field.setSuffix(' %')
            field.setValue(placement[key])
            field.valueChanged.connect(self._update_preview)
            label = CaptionLabel(label_text, self)
            label.setBuddy(field)
            fields.addWidget(label, 0, column)
            fields.addWidget(field, 1, column)
            fields.setColumnStretch(column, 1)
            self._fields[key] = field
        self.viewLayout.addLayout(fields)

        actions = QHBoxLayout()
        screenshot = PushButton('导入游戏截图', self)
        screenshot.clicked.connect(self._choose_screenshot)
        reset = PushButton('恢复默认', self)
        reset.clicked.connect(self._reset)
        actions.addWidget(screenshot)
        actions.addStretch()
        actions.addWidget(reset)
        self.viewLayout.addLayout(actions)
        self._update_preview()

    def placement(self):
        return {key: field.value() for key, field in self._fields.items()}

    def _update_preview(self, *_):
        self.preview.set_placement(self.placement())

    def _move_banner(self, center_x, top):
        x_field, top_field = self._fields['center_x'], self._fields['top']
        with QSignalBlocker(x_field), QSignalBlocker(top_field):
            x_field.setValue(center_x)
            top_field.setValue(top)
        self._update_preview()

    def _reset(self):
        for key, field in self._fields.items():
            field.setValue(DEFAULT_MVP_BANNER_LAYOUT[key])

    def _choose_screenshot(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择游戏截图', '', '图片 (*.png *.jpg *.jpeg *.webp *.bmp)')
        if path and not self.preview.load_screenshot(path):
            InfoBar.error('无法读取截图', '请选择有效的图片文件。', parent=self.widget)
