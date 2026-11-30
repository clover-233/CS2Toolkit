"""Flash image collections, adapted from the panel contributed by tszxxsy."""
import copy
import hashlib
from pathlib import Path
import shutil
import uuid

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QPixmap, QImageReader, QPainter, QPalette
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QLabel, QListWidgetItem, QAbstractItemView, QFileDialog
from qfluentwidgets import (MessageBoxBase, SubtitleLabel, BodyLabel, CaptionLabel,
                           StrongBodyLabel, ComboBox, ListWidget, TransparentToolButton,
                           SwitchButton, PushButton, LineEdit, FluentIcon as FIF, InfoBar, ScrollArea)

from ..logic.flash_library import initial_collections
from ..logic.flash_background import compose_flash_image, flash_image_extensions


MODES = ('fixed', 'sequential', 'random')
SCALES = ('stretch', 'keep_aspect_crop', 'keep_aspect_fit', 'center', 'tile')


def local_drop_paths(event):
    return [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]


class FlashImageList(ListWidget):
    filesDropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            if local_drop_paths(event) and event.possibleActions() & Qt.CopyAction:
                event.setDropAction(Qt.CopyAction)
                event.accept()
            else:
                event.ignore()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            if local_drop_paths(event) and event.possibleActions() & Qt.CopyAction:
                event.setDropAction(Qt.CopyAction)
                event.accept()
            else:
                event.ignore()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = local_drop_paths(event)
            if paths and event.possibleActions() & Qt.CopyAction:
                self.filesDropped.emit(paths)
                event.setDropAction(Qt.CopyAction)
                event.accept()
            else:
                event.ignore()
        else:
            super().dropEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.count():
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().color(QPalette.PlaceholderText))
            painter.drawText(self.viewport().rect(), Qt.AlignCenter,
                             '将图片或文件夹拖到这里\n也可点击“添加图片”')
            painter.end()


class FlashImageManagerDialog(MessageBoxBase):
    def __init__(self, config_manager, parent=None, preview=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.config_manager = config_manager
        self.preview = preview
        self.presets, self.current_preset_id = initial_collections(config_manager.get('visual', {}))
        self.titleLabel = SubtitleLabel('管理闪光图片集', self)
        self.viewLayout.addWidget(self.titleLabel)
        row = QHBoxLayout()
        row.addWidget(BodyLabel('当前图片集:'))
        self.preset_combo = ComboBox(self)
        row.addWidget(self.preset_combo, 1)
        self.add_preset_btn = TransparentToolButton(FIF.ADD, self)
        self.del_preset_btn = TransparentToolButton(FIF.DELETE, self)
        row.addWidget(self.add_preset_btn); row.addWidget(self.del_preset_btn)
        self.viewLayout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(BodyLabel('播放模式:'))
        self.play_mode_combo = ComboBox(self)
        self.play_mode_combo.addItems(['固定播放', '顺序播放', '随机播放'])
        row.addWidget(self.play_mode_combo, 1)
        row.addWidget(BodyLabel('缩放模式:'))
        self.scale_mode_combo = ComboBox(self)
        self.scale_mode_combo.addItems(['拉伸拉满', '保持比例拉满', '保持比例完整', '居中显示', '平铺显示'])
        row.addWidget(self.scale_mode_combo, 1)
        self.viewLayout.addLayout(row)
        self.viewLayout.addWidget(CaptionLabel('固定播放使用列表中第一张已启用的图片；顺序和随机在每次闪光后换图。'))
        self.mode_preview_area = QLabel(self)
        self.mode_preview_area.setFixedSize(200, 120)
        self.viewLayout.addWidget(self.mode_preview_area, 0, Qt.AlignHCenter)
        self.viewLayout.addWidget(StrongBodyLabel('图片列表（支持从文件夹拖入，可上下拖动排序）'))
        self.image_list = FlashImageList(self)
        self.image_list.setMinimumHeight(180)
        self.image_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.image_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.viewLayout.addWidget(self.image_list)
        row = QHBoxLayout()
        self.add_img_btn = PushButton('添加图片', self, FIF.PHOTO)
        self.set_cat_btn = PushButton('设置分类', self, FIF.LABEL)
        row.addWidget(self.add_img_btn); row.addWidget(self.set_cat_btn)
        self.viewLayout.addLayout(row)
        self.widget.setMinimumWidth(520)
        self.yesButton.setText('确定'); self.cancelButton.setText('取消')
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.play_mode_combo.currentIndexChanged.connect(self._save_current_preset_settings)
        self.scale_mode_combo.currentIndexChanged.connect(self._save_current_preset_settings)
        self.add_preset_btn.clicked.connect(self._add_new_preset)
        self.del_preset_btn.clicked.connect(self._delete_current_preset)
        self.add_img_btn.clicked.connect(self._add_images)
        self.set_cat_btn.clicked.connect(self._set_category_for_selected)
        self.image_list.model().rowsMoved.connect(self._on_rows_moved)
        self.image_list.filesDropped.connect(self.add_images)
        self._refresh_preset_combo()
        self._refresh_image_list()
        # Keep confirmation buttons reachable on low-resolution desktops.
        content = QWidget(self)
        layout = QVBoxLayout(content)
        while self.viewLayout.count():
            item = self.viewLayout.takeAt(0)
            if item.widget() is not None:
                layout.addWidget(item.widget())
            elif item.layout() is not None:
                layout.addLayout(item.layout())
            else:
                layout.addItem(item)
        scroll = ScrollArea(self)
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedHeight(min(540, max(160, self.screen().availableGeometry().height() - 200)))
        self.viewLayout.addWidget(scroll)

    def _get_current_preset(self):
        return next(p for p in self.presets if p['id'] == self.current_preset_id)

    def dragEnterEvent(self, event):
        if local_drop_paths(event) and event.possibleActions() & Qt.CopyAction:
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = local_drop_paths(event)
        if paths and event.possibleActions() & Qt.CopyAction:
            self.add_images(paths)
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def _refresh_preset_combo(self):
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        for preset in self.presets:
            self.preset_combo.addItem(preset['name'], userData=preset['id'])
        self.preset_combo.setCurrentIndex(self.preset_combo.findData(self.current_preset_id))
        self.preset_combo.blockSignals(False)
        self._update_preset_ui()
        self.del_preset_btn.setEnabled(len(self.presets) > 1)

    def _on_preset_changed(self, index):
        if index >= 0:
            self.current_preset_id = self.preset_combo.itemData(index)
            self._update_preset_ui()
            self._refresh_image_list()

    def _update_preset_ui(self):
        preset = self._get_current_preset()
        for combo, key, values in ((self.play_mode_combo, 'play_mode', MODES),
                                   (self.scale_mode_combo, 'scale_mode', SCALES)):
            combo.blockSignals(True)
            value = preset.get(key, values[0])
            combo.setCurrentIndex(values.index(value) if value in values else 0)
            combo.blockSignals(False)
        self._update_mode_preview()

    def _save_current_preset_settings(self):
        preset = self._get_current_preset()
        preset['play_mode'] = MODES[max(0, self.play_mode_combo.currentIndex())]
        preset['scale_mode'] = SCALES[max(0, self.scale_mode_combo.currentIndex())]
        self._update_mode_preview()

    def _update_mode_preview(self):
        preset = self._get_current_preset()
        images = preset.get('images', [])
        selected = next((x for x in images if x.get('enabled', True)), None)
        sample = QPixmap(selected['path']) if selected else QPixmap()
        frame = compose_flash_image(sample.toImage(), None, QSize(200, 120), preset.get('scale_mode', 'stretch'))
        self.mode_preview_area.setPixmap(QPixmap.fromImage(frame))

    def _ask_text(self, title, placeholder):
        dialog = MessageBoxBase(self.window())
        dialog.viewLayout.addWidget(SubtitleLabel(title, dialog))
        entry = LineEdit(dialog)
        entry.setPlaceholderText(placeholder)
        dialog.viewLayout.addWidget(entry)
        dialog.yesButton.setText('确定'); dialog.cancelButton.setText('取消')
        return entry.text().strip() if dialog.exec() else None

    def _add_new_preset(self):
        name = self._ask_text('新建图片集', '输入图片集名称')
        if name is None:
            return
        self.current_preset_id = str(uuid.uuid4())
        self.presets.append({'id': self.current_preset_id, 'name': name or '未命名集',
                             'images': [], 'scale_mode': 'stretch', 'play_mode': 'random'})
        self._refresh_preset_combo(); self._refresh_image_list()

    def _delete_current_preset(self):
        if len(self.presets) > 1:
            self.presets.remove(self._get_current_preset())
            self.current_preset_id = self.presets[0]['id']
            self._refresh_preset_combo(); self._refresh_image_list()

    def _refresh_image_list(self):
        self.image_list.clear()
        images = self._get_current_preset().setdefault('images', [])
        images.sort(key=lambda x: x.get('order', 0))
        for image in images:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, image['id'])
            item.setSizeHint(QSize(0, 76))
            widget = QWidget(self.image_list)
            row = QHBoxLayout(widget)
            enabled = SwitchButton(widget)
            enabled.setOnText('开'); enabled.setOffText('关')
            enabled.setChecked(image.get('enabled', True))
            enabled.checkedChanged.connect(lambda value, image=image: self._toggle_image(image, value))
            row.addWidget(enabled)
            thumb = QLabel(widget)
            thumb.setFixedSize(60, 60)
            thumb.setPixmap(QPixmap(image['path']).scaled(60, 60, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            row.addWidget(thumb)
            info = QVBoxLayout()
            info.addWidget(StrongBodyLabel(image.get('original_name') or Path(image['path']).name))
            info.addWidget(CaptionLabel('分类: '+image.get('category', '默认')))
            row.addLayout(info, 1)
            play = TransparentToolButton(FIF.PLAY, widget)
            play.setEnabled(self.preview is not None and Path(image['path']).is_file())
            play.clicked.connect(lambda checked=False, image=image: self.preview(image['path'], self._get_current_preset().get('scale_mode', 'stretch')))
            row.addWidget(play)
            remove = TransparentToolButton(FIF.DELETE, widget)
            remove.clicked.connect(lambda checked=False, image=image: self._remove_image(image))
            row.addWidget(remove)
            self.image_list.addItem(item)
            self.image_list.setItemWidget(item, widget)
        self._update_mode_preview()

    def _add_images(self):
        filters = ' '.join('*'+ext for ext in sorted(flash_image_extensions()))
        paths, _ = QFileDialog.getOpenFileNames(self, '选择图片', '', f'图片文件 ({filters})')
        self.add_images(paths)

    def add_images(self, paths):
        images = self._get_current_preset()['images']
        known = {str(Path(image['path']).resolve()).casefold() for image in images}
        named_paths = {}
        for image in images:
            name = (image.get('original_name') or Path(image['path']).name).casefold()
            named_paths.setdefault(name, []).append(Path(image['path']))
        digests = {}
        def digest(path):
            if path not in digests:
                result = hashlib.sha256()
                with path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        result.update(chunk)
                digests[path] = result.digest()
            return digests[path]
        candidates = []
        for path in paths:
            path = Path(path)
            try:
                if path.is_dir():
                    candidates.extend(sorted((p for p in path.iterdir() if p.is_file()), key=lambda p: p.name.casefold()))
                else:
                    candidates.append(path)
            except OSError:
                continue
        added = 0
        for path in candidates:
            try:
                resolved = path.resolve()
                key = str(resolved).casefold()
                if key in known or not resolved.is_file() or not QImageReader(str(resolved)).canRead():
                    continue
                duplicates = named_paths.get(path.name.casefold(), [])
                if any(other.is_file() and other.stat().st_size == resolved.stat().st_size
                       and digest(other) == digest(resolved) for other in duplicates):
                    continue
                known.add(key)
                named_paths.setdefault(path.name.casefold(), []).append(resolved)
                images.append({'id': str(uuid.uuid4()), 'path': str(resolved),
                               'original_name': path.name, 'enabled': True,
                               'order': len(images), 'category': '默认'})
                added += 1
            except OSError:
                continue
        self._refresh_image_list()
        if paths and not added:
            InfoBar.warning('未添加图片', '未找到可添加的图片，或图片已在当前集中。文件夹仅导入第一层图片。', parent=self)

    def _remove_image(self, image):
        self._get_current_preset()['images'].remove(image)
        self._refresh_image_list()

    def _toggle_image(self, image, value):
        image['enabled'] = value
        self._update_mode_preview()

    def _on_rows_moved(self, *args):
        images = self._get_current_preset()['images']
        by_id = {image['id']: image for image in images}
        ordered = [by_id[self.image_list.item(i).data(Qt.UserRole)] for i in range(self.image_list.count())]
        for i, image in enumerate(ordered):
            image['order'] = i
        self._get_current_preset()['images'] = ordered
        self._update_mode_preview()

    def _set_category_for_selected(self):
        selected = {item.data(Qt.UserRole) for item in self.image_list.selectedItems()}
        if not selected:
            return
        category = self._ask_text('设置分类', '输入分类名称')
        if category is not None:
            for image in self._get_current_preset()['images']:
                if image['id'] in selected:
                    image['category'] = category or '默认'
            self._refresh_image_list()

    def accept(self):
        # Copy on confirmation only. Cancel never deletes or rewrites user files.
        managed = (Path(self.config_manager.work_dir)/'flash_images').resolve()
        copied = []
        previous = copy.deepcopy(self.config_manager.get('visual', {}))
        presets = copy.deepcopy(self.presets)
        try:
            for preset in presets:
                for image in preset.get('images', []):
                    source = Path(image['path']).resolve()
                    if source.parent != managed and source.is_file():
                        managed.mkdir(parents=True, exist_ok=True)
                        target = managed/(uuid.uuid4().hex+source.suffix.lower())
                        copied.append(target)
                        shutil.copy2(source, target)
                        image['path'] = str(target)
            visual = copy.deepcopy(previous)
            visual.update(flash_presets=presets, flash_preset_id=self.current_preset_id)
            self.config_manager.set('visual', visual)
        except OSError as error:
            self.config_manager.config['visual'] = previous
            for target in copied:
                target.unlink(missing_ok=True)
            InfoBar.error('保存图片集失败', str(error), parent=self)
            return
        # Only remove managed files no longer referenced by any saved collection.
        retained = {Path(x['path']).resolve() for p in presets for x in p.get('images', [])}
        for preset in previous.get('flash_presets', []):
            for image in preset.get('images', []):
                path = Path(image['path']).resolve()
                if path.parent == managed and path not in retained:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
        super().accept()
