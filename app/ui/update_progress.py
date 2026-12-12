"""A shared persistent download/verification view for notifications and About."""
from PySide6.QtWidgets import QWidget, QVBoxLayout, QProgressBar
from qfluentwidgets import CaptionLabel


class UpdateProgressView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.label = CaptionLabel(self)
        self.label.setWordWrap(True)
        self.bar = QProgressBar(self)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self.setMinimumWidth(200)

    def apply(self, details):
        stage = details.get('stage', 'download')
        version = details.get('version', '')
        if stage == 'download':
            received = max(0, int(details.get('received_bytes', 0)))
            total = max(0, int(details.get('total_bytes', 0)))
            if total:
                percent = min(100, int(received * 100 / total))
                self.bar.setRange(0, 100)
                self.bar.setValue(percent)
                size = f'{received / 1048576:.1f} / {total / 1048576:.1f} MiB · {percent}%'
            else:
                self.bar.setRange(0, 0)
                size = f'{received / 1048576:.1f} MiB · 总大小未知'
            self.label.setText(f'正在自动下载 {version} · {size}')
        elif stage == 'ready':
            self.bar.setRange(0, 100)
            self.bar.setValue(100)
            self.label.setText(f'{version} 更新已就绪 · 完全退出工具箱后安装')
        elif stage in ('failed', 'fallback'):
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self.label.setText('当前线路失败，正在尝试备用线路' if stage == 'fallback' else '更新失败，请查看日志')
        else:
            self.bar.setRange(0, 0)
            self.label.setText(f'{version} 已下载，正在校验更新包…')
        self.show()
