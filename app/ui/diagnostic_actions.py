"""User-controlled local diagnostics and update failure notices."""
from datetime import datetime
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QEvent, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QSystemTrayIcon
from qfluentwidgets import InfoBar, PushButton

from app.logic.diagnostic_bundle import export_logs as write_log_bundle, log_directory


class DiagnosticActions(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.failure_bar = None
        self._failure_notice = False
        self._install_failure = False
        self._export_active = False
        self._clicks = []
        self._gesture_timer = QTimer(self)
        self._gesture_timer.setSingleShot(True)
        self._gesture_timer.timeout.connect(self.export_logs)
        self.icon = window.titleBar.iconLabel
        self.icon.installEventFilter(self)
        window.tray_icon.messageClicked.connect(self._notice_clicked)

    def eventFilter(self, watched, event):
        if watched is self.icon and event.type() == QEvent.MouseMove and event.buttons() & Qt.LeftButton:
            return True  # Keep a logo click from turning into a title-bar drag.
        if watched is self.icon and event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if event.button() == Qt.LeftButton:
                now = monotonic()
                self._clicks = [stamp for stamp in self._clicks if now-stamp <= 3]
                self._clicks.append(now)
                if len(self._clicks) >= 5:
                    self._clicks.clear()
                    if not self._gesture_timer.isActive() and not self._export_active:
                        self._gesture_timer.start(0)
                return True
        return super().eventFilter(watched, event)

    def reset_notification_action(self):
        self._failure_notice = False

    def clear_failure(self, preserve_install=False):
        if preserve_install and self._install_failure:
            return
        if self.failure_bar is not None:
            try:
                self.failure_bar.close()
            except RuntimeError:
                pass  # A user may already have closed this InfoBar.
            self.failure_bar = None

    def show_failure(self, details):
        self.clear_failure()
        self._install_failure = details.get('stage') == 'install'
        title = '上次更新安装失败' if self._install_failure else '自动更新失败'
        content = '当前版本可继续使用，请手动下载新版。可查看日志，或导出日志包发送给开发者排查问题。'
        self.failure_bar = InfoBar.error(title, content, orient=Qt.Vertical,
                                        duration=-1, isClosable=True, parent=self.window)
        for label, name, callback in (
                ('查看日志', 'update_failure_logs', self.open_logs),
                ('导出日志', 'update_failure_export', self.export_logs),
                ('手动下载', 'update_failure_download', self.open_downloads)):
            button = PushButton(label, self.failure_bar)
            button.setObjectName(name)
            button.clicked.connect(callback)
            self.failure_bar.addWidget(button)
        self._failure_notice = True
        self.window.tray_icon.showMessage(
            'CS2 工具箱' + title,
            '当前版本保持可用。点击查看日志；可导出日志包发送给开发者，或从项目 Release 手动下载新版。',
            QSystemTrayIcon.MessageIcon.Warning, 10000)

    def _notice_clicked(self):
        if self._failure_notice:
            self.open_logs()

    def open_logs(self):
        directory = log_directory()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                raise OSError('无法打开日志目录')
        except OSError as error:
            self.window.show_error('打开日志失败', str(error))

    def open_downloads(self):
        if not QDesktopServices.openUrl(QUrl(self.window.repo_url.rstrip('/') + '/releases')):
            self.window.show_error('打开下载页失败', '请手动打开项目的 Release 页面下载新版。')

    def export_logs(self):
        if self._export_active:
            return
        self._export_active = True
        try:
            name = 'CS2Toolkit_logs_' + self.window.version + '_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.zip'
            destination, _ = QFileDialog.getSaveFileName(
                self.window, '选择诊断日志 ZIP 的保存位置', str(Path.home()/name), 'ZIP 压缩包 (*.zip)')
            if not destination:
                return
            if not destination.lower().endswith('.zip'):
                destination += '.zip'
            write_log_bundle([log_directory(), Path(self.window.config_manager.work_dir)],
                                      Path(destination), self.window.version, self.window.auto_updater.cache)
            self.window.show_success('日志导出成功', '日志包已保存，可将 ZIP 发送给开发者排查问题。')
        except Exception as error:
            self.window.show_error('日志导出失败', '无法保存日志包，请选择可写入的位置。' + str(error))
        finally:
            self._export_active = False
