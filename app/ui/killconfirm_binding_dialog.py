from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout
from qfluentwidgets import (BodyLabel, LineEdit, MessageBoxBase, PrimaryPushButton,
                           PushButton, SpinBox, SubtitleLabel)

from ..logic.killconfirm_bridge import (CONFIG_KEY, KillConfirmBridge, discover_state_dirs,
                                       is_bound, state_port)


class KillConfirmBindingDialog(MessageBoxBase):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.bridge = getattr(config_manager, 'killconfirm_bridge', None)
        if self.bridge is None:
            self.bridge = KillConfirmBridge(config_manager, parent=self)
        saved = config_manager.get(CONFIG_KEY, {}) or {}
        found = discover_state_dirs()
        folder = saved.get('state_dir') or (str(found[0]) if len(found) == 1 else '')
        self.titleLabel = SubtitleLabel('接入 KillConfirm 5.0', self)
        self.viewLayout.addWidget(self.titleLabel)
        self._note('先安装并启动 KillConfirm 5.0，在其设置中安装 GSI 配置。绑定后，击杀图标和击杀音效由它接管；其他工具箱效果保持原设置。')
        row = QHBoxLayout()
        row.addWidget(BodyLabel('外部服务端口：', self))
        self.port_spin = SpinBox(self)
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(saved.get('port') or state_port(folder))
        row.addWidget(self.port_spin)
        row.addStretch()
        self.viewLayout.addLayout(row)
        self._note('本机授权目录（LocalState，含 service-auth-token.txt）：')
        row = QHBoxLayout()
        self.state_entry = LineEdit(self)
        self.state_entry.setPlaceholderText('自动识别安装目录，或手动选择 LocalState 文件夹')
        self.state_entry.setText(folder)
        self.browse_btn = PushButton('选择目录', self)
        self.browse_btn.clicked.connect(self._browse)
        row.addWidget(self.state_entry, 1)
        row.addWidget(self.browse_btn)
        self.viewLayout.addLayout(row)
        self.status_label = BodyLabel(self.bridge.status, self)
        self.status_label.setWordWrap(True)
        self.viewLayout.addWidget(self.status_label)
        row = QHBoxLayout()
        self.bind_btn = PrimaryPushButton('绑定并接管', self)
        self.check_btn = PushButton('检测连接', self)
        self.unbind_btn = PushButton('解除绑定', self)
        self.bind_btn.clicked.connect(lambda: self._request('bind'))
        self.check_btn.clicked.connect(lambda: self._request('check'))
        self.unbind_btn.clicked.connect(lambda: self._request('unbind'))
        for button in (self.bind_btn, self.check_btn, self.unbind_btn):
            row.addWidget(button)
        self.viewLayout.addLayout(row)
        self._note('绑定立即生效；检测连接不更改绑定。外部工具退出后恢复内置配置，未配置时保持 CS2 默认图标和音效。解除绑定前请先完全退出 KillConfirm，避免两边同时播放。')
        self.project_btn = PushButton('打开 KillConfirm 下载与安装说明', self)
        self.project_btn.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl('https://github.com/eachkinji/CS2KillConfirmOverlay/releases/tag/v5.0.0.0')))
        self.viewLayout.addWidget(self.project_btn)
        self.yesButton.setText('完成')
        self.cancelButton.hide()
        self.bridge.status_changed.connect(self.status_label.setText)
        self.bridge.busy_changed.connect(self._busy_changed)
        self.bridge.ownership_changed.connect(self._ownership_changed)
        self._busy_changed(self.bridge.busy)
        self.widget.setMinimumWidth(500)

    def _note(self, text):
        label = BodyLabel(text, self)
        label.setWordWrap(True)
        self.viewLayout.addWidget(label)

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, '选择 KillConfirm 的 LocalState 文件夹', self.state_entry.text())
        if folder:
            self.state_entry.setText(folder)
            self.port_spin.setValue(state_port(folder, self.port_spin.value()))

    def _request(self, action):
        self.bridge.request(action, self.port_spin.value(), self.state_entry.text().strip(),
                            self.config_manager.get('steam_path', ''))

    def _busy_changed(self, busy):
        for widget in (self.bind_btn, self.check_btn, self.port_spin, self.state_entry, self.browse_btn, self.yesButton):
            widget.setEnabled(not busy)
        self.unbind_btn.setEnabled(not busy and is_bound(self.config_manager))

    def _ownership_changed(self, _enabled):
        self._busy_changed(self.bridge.busy)

    def reject(self):
        self.bridge.cancel()
        super().reject()

    def closeEvent(self, event):
        self.bridge.cancel()
        super().closeEvent(event)
