from PySide6.QtCore import Qt, QUrl, QTimer
from shiboken6 import isValid
from PySide6.QtMultimedia import QMediaPlayer
from app.logic.audio_output_manager import create_audio_output
from qfluentwidgets import (BodyLabel, ComboBox, LineEdit, ListWidget, MessageBoxBase,
                           PushButton, SubtitleLabel, SpinBox)

from ..logic.builtin_media import STYLE_NAMES, catalog_choices, find_entry, media_path
from ..logic.builtin_resource_cache import active_controller
from .kill_icon_label import KillIconLabel


class BuiltinMediaDialog(MessageBoxBase):
    def __init__(self, kind, parent=None, library_root=None):
        super().__init__(parent)
        self.kind = kind
        self.library_root = library_root
        self.selected_path = ''
        self.selected_entry = None
        self._preview_generation = 0
        self.audio_player = None
        self.audio_output = None
        self.entries = catalog_choices(kind, library_root)
        self.entries.sort(key=lambda item: (not item.get('native_effect', False), item.get('style', ''), item.get('name', '')))
        self.visible_entries = []
        self.titleLabel = SubtitleLabel('选择软件已有的' + ('连杀风格' if kind == 'icon' else '音效'), self)
        self.viewLayout.addWidget(self.titleLabel)
        self.style_combo = ComboBox(self)
        self.style_combo.addItem('全部风格', userData='')
        for style in sorted({item.get('style', '') for item in self.entries}):
            self.style_combo.addItem(STYLE_NAMES.get(style, style), userData=style)
        self.viewLayout.addWidget(self.style_combo)
        self.search_input = LineEdit(self)
        self.search_input.setPlaceholderText('搜索名称或风格')
        self.viewLayout.addWidget(self.search_input)
        self.media_list = ListWidget(self)
        self.media_list.setMinimumHeight(180)
        self.media_list.setMaximumHeight(230)
        self.viewLayout.addWidget(self.media_list)
        self.preview_label = KillIconLabel(self)
        self.preview_label.setFixedSize(180, 130)
        self.preview_label.setVisible(kind == 'icon')
        self.viewLayout.addWidget(self.preview_label, 0, Qt.AlignHCenter)
        self.kill_preview_count = SpinBox(self)
        self.kill_preview_count.setRange(1, 50)
        self.kill_preview_count.setPrefix('预览第 ')
        self.kill_preview_count.setSuffix(' 杀')
        self.kill_preview_count.setVisible(kind == 'icon')
        self.kill_preview_count.valueChanged.connect(self._selection_changed)
        self.viewLayout.addWidget(self.kill_preview_count)
        self.preview_btn = PushButton('预览图片' if kind == 'icon' else '试听音效', self)
        self.preview_btn.clicked.connect(self._preview)
        self.viewLayout.addWidget(self.preview_btn)
        self.status_label = BodyLabel('', self)
        self.status_label.setWordWrap(True)
        self.viewLayout.addWidget(self.status_label)
        note = BodyLabel('素材来源：KillConfirm 5.0；游戏资源归原权利人所有。', self)
        note.setWordWrap(True)
        self.viewLayout.addWidget(note)
        self.yesButton.setText('使用整套风格' if kind == 'icon' else '使用此素材')
        self.cancelButton.setText('取消')
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._accept_selection)
        self.style_combo.currentIndexChanged.connect(self._reload)
        self.search_input.textChanged.connect(self._reload)
        self.media_list.currentRowChanged.connect(self._selection_changed)
        self.media_list.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        self._reload()
        controller=active_controller() if library_root is None else None
        if controller is not None:
            controller.ready.connect(self._resources_ready)
            controller.failed.connect(self._resources_failed)
            if controller.preparing:self.status_label.setText('正在后台准备内置资源，请稍候…')
        self.widget.setMinimumWidth(480)

    def _resources_ready(self):
        self.entries=catalog_choices(self.kind,self.library_root)
        self.entries.sort(key=lambda item:(not item.get('native_effect',False),item.get('style',''),item.get('name','')))
        style=self.style_combo.currentData()
        self.style_combo.blockSignals(True)
        self.style_combo.clear();self.style_combo.addItem('全部风格',userData='')
        for value in sorted({item.get('style','') for item in self.entries}):
            self.style_combo.addItem(STYLE_NAMES.get(value,value),userData=value)
        index=self.style_combo.findData(style)
        self.style_combo.setCurrentIndex(max(0,index));self.style_combo.blockSignals(False)
        self._reload()

    def _resources_failed(self, _error):
        self.status_label.setText('内置资源准备失败，请导出日志反馈或重新启动工具箱。')

    def _reload(self, *_args):
        style = self.style_combo.currentData()
        query = self.search_input.text().casefold().strip()
        self.visible_entries = [item for item in self.entries
                                if (not style or item.get('style') == style)
                                and (not query or query in (' '.join((item.get('name', ''),
                                     item.get('style', ''), STYLE_NAMES.get(item.get('style'), ''),
                                     item.get('file', '')))).casefold())]
        self.media_list.clear()
        for item in self.visible_entries:
            self.media_list.addItem(STYLE_NAMES.get(item.get('style'), item.get('style', '')) + ' · ' + item.get('name', ''))
        self.media_list.setCurrentRow(0 if self.visible_entries else -1)
        if not self.entries:
            self.status_label.setText('此版本未包含素材库，请使用完整测试包。')

    def _selected(self):
        row = self.media_list.currentRow()
        return self.visible_entries[row] if 0 <= row < len(self.visible_entries) else None

    def _selection_changed(self, _row):
        self._stop_preview()
        entry = self._selected()
        self.yesButton.setEnabled(entry is not None)
        self.preview_btn.setEnabled(entry is not None)
        if self.kind == 'icon':
            self.preview_btn.setText('预览此杀效果' if entry and entry.get('series') else '预览图片')
        self.status_label.setText(f'共 {len(self.visible_entries)} 项；可预览后选择。' if entry else '没有匹配的素材。')
        if self.kind == 'icon' and entry:
            self._preview()

    def _preview(self, _checked=False, attempt=0):
        entry = self._selected()
        if not entry:
            return
        try:
            preview_entry = entry
            if self.kind == 'icon' and entry.get('series'):
                identities = entry['series']
                preview_entry = find_entry('icon', identities[min(self.kill_preview_count.value()-1, len(identities)-1)], self.library_root)
            path = media_path(preview_entry, self.library_root)
        except ValueError:
            self.status_label.setText('素材文件缺失，请重新解压完整测试包。')
            return
        if self.kind == 'icon':
            if not self.preview_label.set_media(str(path), 3000):
                if path.suffix.lower() == '.killfx' and attempt < 12:
                    self.status_label.setText('正在后台准备动画预览…')
                    generation = self._preview_generation
                    def retry():
                        if isValid(self) and generation == self._preview_generation and self.isVisible():
                            self._preview(attempt=attempt+1)
                    QTimer.singleShot(100, retry)
                else:
                    self.status_label.setText('该素材尚未准备好，可稍后再次预览。')
            else:
                self.preview_label.show()
                self.status_label.setText((f"整套包含 {len(entry['series'])} 档连杀图标，自动配套音效；超过档数沿用最后一档。\n"
                                          + entry.get('description', '')) if entry.get('series') else '可选择此图片用于击杀反馈。')
        else:
            if self.audio_player is None:
                self.audio_player = QMediaPlayer(self)
                self.audio_output = create_audio_output(self)
                self.audio_output.setVolume(.5)
                self.audio_player.setAudioOutput(self.audio_output)
            self.audio_player.setSource(QUrl.fromLocalFile(str(path)))
            self.audio_player.play()

    def _accept_selection(self):
        entry = self._selected()
        if not entry:
            return
        try:
            self.selected_path = str(media_path(entry, self.library_root))
            self.selected_entry = dict(entry)
        except ValueError:
            self.status_label.setText('素材文件缺失，未更改选择。')
            return
        self.accept()

    def _stop_preview(self):
        self._preview_generation += 1
        self.preview_label.clear_media()
        if self.audio_player is not None:
            self.audio_player.stop()

    def hideEvent(self, event):
        if hasattr(self, 'preview_label'):
            self._stop_preview()
        super().hideEvent(event)
