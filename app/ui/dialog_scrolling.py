from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout
from qfluentwidgets import ScrollArea


def fit_dialog_contents(dialog):
    """Keep growing streak lists inside the current window, with fixed actions."""
    content = QWidget(dialog)
    content.setObjectName('scrollingDialogContent')
    content.setStyleSheet('QWidget#scrollingDialogContent { background: transparent; }')
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setAlignment(Qt.AlignTop)
    while dialog.viewLayout.count():
        item = dialog.viewLayout.takeAt(0)
        if item.widget() is not None:
            layout.addWidget(item.widget())
        elif item.layout() is not None:
            layout.addLayout(item.layout())
        else:
            layout.addItem(item)
    scroll = ScrollArea(dialog)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    content.setAutoFillBackground(False)
    scroll.setStyleSheet('ScrollArea { border: none; background: transparent; }')
    available = dialog.parentWidget().height() if dialog.parentWidget() else 780
    scroll.setFixedHeight(max(260, min(530, available-220)))
    dialog.viewLayout.addWidget(scroll)
    return scroll
