from PySide6.QtCore import Qt, QObject, QEvent, QPoint, QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLayout
from qfluentwidgets import ScrollArea
from .numeric_wheel import install_numeric_wheel_guard


class _ResponsiveContents(QObject):
    def __init__(self, dialog, scroll):
        super().__init__(dialog)
        self.dialog,self.scroll=dialog,scroll
        self.parent=dialog.parentWidget()
        self.preferred_width=min(760,max(dialog.widget.minimumWidth(),dialog.widget.sizeHint().width()))
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.fit)
        for widget in {self.parent,self.parent.window()} if self.parent else ():
            widget.installEventFilter(self)
        dialog.layout().setSizeConstraint(QLayout.SetNoConstraint)
        dialog.setMinimumSize(0,0)
        self.fit()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize,QEvent.Move,QEvent.Show,QEvent.WindowStateChange):
            self.timer.start(0)
        return False

    def fit(self):
        if self.parent is None:return
        dialog=self.dialog;size=self.parent.size()
        # Fluent mask dialogs are child widgets, so their origin is local to
        # the page. Only an actual top-level dialog accepts desktop coordinates.
        origin=self.parent.mapToGlobal(QPoint(0,0)) if dialog.isWindow() else QPoint(0,0)
        dialog.setGeometry(origin.x(),origin.y(),size.width(),size.height())
        margins=dialog.viewLayout.contentsMargins()
        overhead=dialog.buttonGroup.height()+margins.top()+margins.bottom()
        height=max(1,min(530,size.height()-24-overhead))
        self.scroll.setFixedHeight(height)
        dialog.widget.setFixedWidth(max(1,min(self.preferred_width,size.width()-24)))
        dialog.widget.setFixedHeight(min(max(1,size.height()-24),height+overhead))


def fit_dialog_contents(dialog):
    """Keep growing streak lists inside the current window, with fixed actions."""
    install_numeric_wheel_guard()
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
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setWidget(content)
    content.setAutoFillBackground(False)
    scroll.setStyleSheet('ScrollArea { border: none; background: transparent; }')
    dialog.viewLayout.addWidget(scroll)
    dialog._responsive_contents=_ResponsiveContents(dialog,scroll)
    return scroll
