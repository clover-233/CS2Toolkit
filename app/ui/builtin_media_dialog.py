from PySide6.QtCore import Qt, QUrl, QTimer
from shiboken6 import isValid
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
from qfluentwidgets import (BodyLabel, ComboBox, LineEdit, ListWidget, MessageBoxBase,
                           PushButton, SubtitleLabel)

from ..logic.builtin_media import STYLE_NAMES, catalog_entries, media_path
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
        self.entries = catalog_entries(kind, library_root)
        self.entries.sort(key=lambda item: (not item.get('native_effect', False), item.get('style', ''), item.get('name', '')))
        self.visible_entries = []
        self.titleLabel = SubtitleLabel('选择软件已有的' + ('击杀图标' if kind == 'icon' else '音效'), self)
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
        self.preview_btn = PushButton('预览图片' if kind == 'icon' else '试听音效', self)
        self.preview_btn.clicked.connect(self._preview)
        self.viewLayout.addWidget(self.preview_btn)
        self.status_label = BodyLabel('', self)
        self.status_label.setWordWrap(True)
        self.viewLayout.addWidget(self.status_label)
        note = BodyLabel('素材来源：KillConfirm 5.0；游戏资源归原权利人所有。', self)
        note.setWordWrap(True)
        self.viewLayout.addWidget(note)
        self.yesButton.setText('使用此素材')
        self.cancelButton.setText('取消')
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._accept_selection)
        self.style_combo.currentIndexChanged.connect(self._reload)
        self.search_input.textChanged.connect(self._reload)
        self.media_list.currentRowChanged.connect(self._selection_changed)
        self.media_list.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        self._reload()
        self.widget.setMinimumWidth(480)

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
            self.preview_btn.setText('预览动画' if entry and entry.get('native_effect') else '预览图片')
        self.status_label.setText(f'共 {len(self.visible_entries)} 项；可预览后选择。' if entry else '没有匹配的素材。')
        if self.kind == 'icon' and entry:
            self._preview()

    def _preview(self, _checked=False, attempt=0):
        entry = self._selected()
        if not entry:
            return
        try:
            path = media_path(entry, self.library_root)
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
            elif entry.get('atlas'):
                self.status_label.setText('这是图集原图，选择后整张显示；不包含原程序实时绘制的动画。')
                self.preview_label.show()
            else:
                self.preview_label.show()
                self.status_label.setText('工具箱原生动画，预览只播放一次。' if entry.get('native_effect') else '可选择此图片用于击杀反馈。')
        else:
            if self.audio_player is None:
                self.audio_player = QMediaPlayer(self)
                self.audio_output = QAudioOutput(self)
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
