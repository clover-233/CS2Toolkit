import os

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, LineEdit, PrimaryPushButton, PushButton,
                           SimpleCardWidget, SubtitleLabel)

from ...logic.steam_utils import SteamUtils
from ...logic.video_replacer import VideoReplacer
from ..styles import UIStyles


class StartButtonPage(QWidget):
    def __init__(self, parent_window):
        super().__init__()
        self.parent_window = parent_window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 10, 20, 20)
        card = SimpleCardWidget(self)
        UIStyles.apply_styles(card)
        controls = QVBoxLayout(card)
        controls.setContentsMargins(20, 20, 20, 20)
        controls.addWidget(SubtitleLabel('替换开始按钮背景 (linemap.webm)', card))
        row = QHBoxLayout()
        self.video_entry = LineEdit(card)
        self.video_entry.setPlaceholderText('选择一个 WEBM 视频文件')
        self.video_entry.setText(parent_window.config_manager.get('current_start_button_path', '') or '')
        self.browse_btn = PushButton('选择文件', card)
        self.browse_btn.clicked.connect(self._browse)
        row.addWidget(self.video_entry, 1)
        row.addWidget(self.browse_btn)
        controls.addLayout(row)
        controls.addWidget(BodyLabel('替换前自动备份原文件；恢复所有设置时一并还原。请完全退出 CS2 后操作。', card))
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.restore_btn = PushButton('恢复原背景', card)
        self.execute_btn = PrimaryPushButton('执行替换', card)
        self.restore_btn.clicked.connect(self._restore)
        self.execute_btn.clicked.connect(self._replace)
        buttons.addWidget(self.restore_btn)
        buttons.addWidget(self.execute_btn)
        controls.addLayout(buttons)
        layout.addWidget(card)
        layout.addStretch()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择开始按钮背景视频', '', 'WEBM 视频 (*.webm)')
        if path:
            self.video_entry.setText(path)

    def _replacer(self):
        game_path = self.parent_window.steam_path
        library = SteamUtils.extract_steam_library_from_cs2_path(game_path) if game_path else None
        if not library or not os.path.isdir(game_path):
            self.parent_window.show_error('路径无效', '请先在主页设置有效的 CS2 安装路径。')
            return None
        return VideoReplacer(library)

    def _replace(self):
        replacer = self._replacer()
        if replacer is None:
            return
        path = self.video_entry.text().strip()
        result = replacer.replace_start_button(path)
        if not result.get('success'):
            self.parent_window.show_error('替换失败', result.get('error', '未知错误'))
            return
        self.parent_window.config_manager.set('current_start_button', os.path.basename(path))
        self.parent_window.config_manager.set('current_start_button_path', path)
        self.parent_window.show_success('替换成功', '开始按钮背景已替换，请重新启动 CS2 查看效果。')

    def _restore(self):
        replacer = self._replacer()
        if replacer is None:
            return
        result = replacer.restore_start_button()
        if not result.get('success'):
            self.parent_window.show_error('恢复失败', result.get('error', '未知错误'))
            return
        self.parent_window.config_manager.set('current_start_button', '')
        self.parent_window.config_manager.set('current_start_button_path', '')
        self.video_entry.clear()
        self.parent_window.show_success('恢复成功', '已从备份还原开始按钮背景，请重新启动 CS2。')
