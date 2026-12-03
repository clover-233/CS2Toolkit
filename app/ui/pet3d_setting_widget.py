"""3D 桌宠设置控件（Pet3DSettingWidget）。

这个控件只做三件事：把 'pet3d' 配置渲染成控件、把用户改动立刻写回配置、
用信号把「试听」「换模型」这类需要渲染层的动作转交给上层页面。它自己
不持有渲染器，因此可以脱离 3D 环境单独实例化（见文件末尾的自测入口），
也让设置页在模型缺失、动作列表读取失败时依然能正常打开。
"""

from __future__ import annotations

import math

from PySide6.QtCore import (QByteArray, QEvent, QMimeData, QPoint, QSize, Qt,
                            QTimer, Signal)
from PySide6.QtGui import QColor, QDrag
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SettingCard,
    SettingCardGroup,
    SimpleCardWidget,
    Slider,
    SpinBox,
    SubtitleLabel,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from app.logic.pet3d import glb_meta, models_store, model_actions
from app.logic.pet3d.glb_meta import ModelMetaError
from app.logic.pet3d.keys import display_name, is_valid, qt_key_to_name
from app.ui.styles import UIStyles

# 配置在 ConfigManager 里的键名，读写都只通过这一个键
CONFIG_KEY = 'pet3d'

# 配置结构基线：界面只覆盖自己负责的字段，其它键原样保留
DEFAULTS = {
    'enabled': False,
    'model': '',
    'idle_animation': '',
    'zoom': 1.0,
    'vertical_offset': 0.0,
    'fps': 30,
    'size': 260,
    'offset_x': 50,
    'offset_y': 50,
    'display_mode': 'game',
    'preview_loop': False,
    'bindings': [
        {'key': 'W', 'trigger': 'press', 'animation': '', 'loop': True, 'interruptible': True},
    ],
    'events': [
        {'type': 'kill', 'animation': '', 'threshold': 30},
    ],
}

# 本控件负责写回的键。其余键（enabled、描边、动作过渡、配置档…）归别处管，
# 保存时必须沿用磁盘现值，否则旧快照会把它们抹掉。
OWNED_KEYS = (
    'model', 'idle_animation', 'zoom', 'vertical_offset', 'fps', 'size',
    'offset_x', 'offset_y', 'display_mode', 'bindings', 'events', 'model_actions', 'preview_loop',
)

# 新建绑定行的模板：不预填按键，免得和已有绑定抢同一个键
NEW_BINDING_TEMPLATE = {
    'key': '',
    'trigger': 'press',
    'animation': '',
    'loop': True,
    'interruptible': True,
}

DISPLAY_MODE_OPTIONS = (
    ('game', '游戏内显示'),
    ('capture', '主播输出窗口'),
)
DISPLAY_MODE_CODES = tuple(code for code, _label in DISPLAY_MODE_OPTIONS)

TRIGGER_OPTIONS = (
    ('press', '按下'),
    ('release', '抬起'),
)
TRIGGER_CODES = tuple(code for code, _label in TRIGGER_OPTIONS)

# 顺序即界面顺序；改这里就能改行顺序，配置里的未知事件会被原样保留
# 「待机」不在这里：待机动作由上面的「待机动作」统一决定，再放一行只会让人
# 以为有两个待机入口，而这一行实际上永远不会被触发。
GSI_EVENT_OPTIONS = (
    ('kill', '击杀'),
    ('death', '自己被击杀'),
    ('flashed', '被闪白'),
    ('low_health', '血量偏低'),
    ('round_start', '回合开始'),
)
GSI_EVENT_NAME_MAP = dict(GSI_EVENT_OPTIONS)
GSI_THRESHOLD_EVENTS = frozenset({'low_health'})

DEFAULT_THRESHOLD = 30

MIN_ZOOM = 0.25
MAX_ZOOM = 4.0
MIN_FPS = 15
MAX_FPS = 60
MIN_SIZE = 120
MAX_SIZE = 800
OFFSET_PERCENT_LIMIT = 100

IDLE_EMPTY_TEXT = '（绑定姿态）'
NO_ANIMATION_TEXT = '（无）'
NO_TRIGGER_TEXT = '（不触发）'
NO_MODEL_TEXT = '（暂无模型，请点击“添加模型”）'
UNSELECTED_MODEL_TEXT = '（未选择模型）'
STATUS_READY_TEXT = '就绪'

# 拖拽排序用的私有 MIME 类型，避免和外部拖放互相干扰
BINDING_MIME_TYPE = 'application/x-pet3d-binding'


def _set_style_sheet_if_changed(widget, qss):
    # Even assigning the same QSS repolishes the widget and its descendants.
    if widget.styleSheet() != qss:
        widget.setStyleSheet(qss)


def _set_label_colors_if_changed(label, light, dark):
    # setTextColor writes dynamic properties and re-registers Fluent styles.
    if label.lightColor != light or label.darkColor != dark:
        label.setTextColor(light, dark)


# ---------------------------------------------------------------------------
# 配置取值工具：配置可能被用户手改坏，任何取值都必须能落到安全默认值上
# ---------------------------------------------------------------------------

def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _as_str(value, default: str = '') -> str:
    return value if isinstance(value, str) else default


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return default


def _as_int(value, default: int, minimum: int, maximum: int) -> int:
    # bool 是 int 的子类，这里故意不认，避免 True 被当成 1
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _as_float(value, default: float, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(minimum, min(maximum, number))


def _normalize_key_name(value) -> str:
    name = value if isinstance(value, str) else ''
    return name if is_valid(name) else ''


def _set_slider_value(slider: Slider, value: int) -> None:
    """静默设置滑块数值：加载配置时不该反过来触发一次写盘。"""
    slider.blockSignals(True)
    slider.setValue(value)
    slider.blockSignals(False)


def _set_combo_index(combo: ComboBox, index: int) -> None:
    combo.blockSignals(True)
    combo.setCurrentIndex(index)
    combo.blockSignals(False)


def _combo_value(combo: ComboBox, default: str = '') -> str:
    """取下拉框当前项携带的字符串数据，取不到时用默认值。"""
    if combo.currentIndex() < 0:
        return default
    data = combo.currentData()
    return data if isinstance(data, str) else default


def _fill_animation_combo(combo: ComboBox, empty_text: str, names, selected: str = '') -> None:
    """按当前模型的动作列表重建动作下拉框。

    第一项永远是「空字符串」项（绑定姿态 / 无 / 不触发），保证
    「不选动作」这个状态可以被显式表达出来。
    """
    # 动作名可能很长（如 01_Exs_Cutin_Droid_Kaiserpmc_Shield）。qfluentwidgets 的
    # ComboBox 会按最长条目决定宽度，且 setMaximumWidth 压不住它的最小宽度，
    # 只有固定宽度才能保证窄窗口下不横向溢出。
    combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    combo.setFixedWidth(190)
    combo.blockSignals(True)
    try:
        combo.clear()
        combo.addItem(empty_text, userData='')
        for name in names or ():
            if isinstance(name, str) and name:
                combo.addItem(name, userData=name)
        if selected and combo.findData(selected) < 0:
            combo.addItem('%s（当前模型无此动作）' % selected, userData=selected)
        index = combo.findData(selected) if selected else 0
        combo.setCurrentIndex(index if index >= 0 else 0)
    finally:
        combo.blockSignals(False)


# ---------------------------------------------------------------------------
# 快捷键捕获按钮
# ---------------------------------------------------------------------------

# 同一时间只允许一个按键框处于捕获态，避免多个按钮叠加时互相吞键。
_ACTIVE_CAPTURE = None


class KeyCaptureButton(PushButton):
    """点一下开始捕获，再按下目标键、鼠标键或滚动滚轮完成绑定。

    键盘通过应用级事件过滤器捕获（不再 grabKeyboard：抓取后若收不到有效按键，
    键盘会一直被扣住，整个设置页看起来就像卡死）。鼠标键必须在本按钮的
    mousePressEvent 里取，因为按下瞬间事件就被别的控件接走了。Esc 是普通可绑定
    按键，取消改成「再次点击按钮」，另有 6 秒兜底自动取消，避免卡在「捕获中…」。
    """

    keyCaptured = Signal(str)
    captureCancelled = Signal()

    _MOUSE_BUTTON_NAMES = {
        Qt.MouseButton.LeftButton: 'MouseLeft',
        Qt.MouseButton.RightButton: 'MouseRight',
        Qt.MouseButton.MiddleButton: 'MouseMiddle',
    }

    def __init__(self, key: str = '', parent=None):
        super().__init__(parent)
        self._key = _normalize_key_name(key)
        self._capturing = False
        # 捕获只靠应用级事件过滤器，不再 grabKeyboard：抓取后若收不到有效按键，
        # 键盘会一直被扣住，整个设置页就像卡死一样。定时器兜底自动取消。
        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.timeout.connect(self.cancel_capture)
        self.setMinimumWidth(120)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip('点击后按下任意按键（含 Esc）、鼠标键，或直接滚动滚轮完成绑定；'
                        '再次点击取消。要解除绑定请点右侧「取消绑定」')
        self.clicked.connect(self.begin_capture)
        self._refresh_text()

    def binding_key(self) -> str:
        return self._key

    def set_binding_key(self, name: str) -> None:
        self._key = _normalize_key_name(name)
        self._refresh_text()

    def is_capturing(self) -> bool:
        return self._capturing

    def begin_capture(self) -> None:
        global _ACTIVE_CAPTURE
        if self._capturing:
            # 再次点击取消：Esc 现在要留给用户绑定，不能再占用来取消
            self.cancel_capture()
            return
        # 只允许一个按键框处于捕获态：多个同时捕获会互相吞键。
        if _ACTIVE_CAPTURE is not None and _ACTIVE_CAPTURE is not self:
            try:
                _ACTIVE_CAPTURE.cancel_capture()
            except RuntimeError:
                pass
        _ACTIVE_CAPTURE = self
        self._capturing = True
        self.setText('捕获中…')
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self._capture_timer.start(6000)

    def cancel_capture(self) -> None:
        if not self._capturing:
            return
        self._stop_capture()
        self.captureCancelled.emit()

    def _finish_capture(self, name: str) -> None:
        self._stop_capture()
        if name and is_valid(name):
            self._key = name
            self._refresh_text()
            self.keyCaptured.emit(name)
            return
        self.captureCancelled.emit()

    def _stop_capture(self) -> None:
        """Always reachable: clears capture state whatever ended it."""
        global _ACTIVE_CAPTURE
        if _ACTIVE_CAPTURE is self:
            _ACTIVE_CAPTURE = None
        self._capturing = False
        self._capture_timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._refresh_text()

    def eventFilter(self, obj, event):
        if not self._capturing:
            return False
        if event.type() == QEvent.Type.KeyPress:
            # Esc 也当作普通按键绑定（取消捕获改为再次点击按钮 / 6 秒超时）
            name = qt_key_to_name(int(event.key()))
            if is_valid(name):
                self._finish_capture(name)
            # 捕获期间吞掉按键，避免误触界面上的快捷键
            return True
        if event.type() == QEvent.Type.Wheel:
            # 滚轮没有虚拟键码，只能从滚轮事件里识别；上下/左右分开映射
            angle = event.angleDelta()
            name = ''
            if angle.y() > 0:
                name = 'WheelUp'
            elif angle.y() < 0:
                name = 'WheelDown'
            elif angle.x() > 0:
                name = 'WheelRight'
            elif angle.x() < 0:
                name = 'WheelLeft'
            if name and is_valid(name):
                self._finish_capture(name)
            return True
        return False

    def _refresh_text(self) -> None:
        self.setText(display_name(self._key))

    # 捕获期间这些事件不能再交给按钮本身，否则会额外触发一次 clicked
    def keyPressEvent(self, event):
        if not self._capturing:
            super().keyPressEvent(event)
            return
        name = qt_key_to_name(int(event.key()))
        if is_valid(name):
            self._finish_capture(name)
        event.accept()

    def mousePressEvent(self, event):
        if not self._capturing:
            super().mousePressEvent(event)
            return
        name = self._MOUSE_BUTTON_NAMES.get(event.button())
        if name:
            self._finish_capture(name)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._capturing:
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event):
        self.cancel_capture()
        super().focusOutEvent(event)


# ---------------------------------------------------------------------------
# 一行按键绑定
# ---------------------------------------------------------------------------

class KeyBindingRow(SimpleCardWidget):
    """一条按键绑定：快捷键 + 触发时机 + 动作 + 循环/可打断 + 试听/删除。

    行控件只负责把自己这一条的编辑结果整理成配置字典，增删与排序交给外层，
    这样行之间不需要互相持有引用，重建时也不会有悬空指针。
    """

    MIME_TYPE = BINDING_MIME_TYPE

    changed = Signal()
    deleteRequested = Signal(object)
    previewRequested = Signal(str)

    def __init__(self, config=None, parent=None):
        super().__init__(parent)
        cfg = _as_dict(config)
        self.setObjectName('pet3dBindingCard')
        UIStyles.apply_styles(self)
        self._drag_start_pos = QPoint()
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._setup_ui(cfg)
        self.apply_theme_style()

    def _setup_ui(self, cfg: dict) -> None:
        # 默认窗口只有 750px 宽，一行塞不下「按键 + 取消绑定 + 触发时机 + 动作 +
        # 两个勾选 + 两个按钮」，会把整页撑出横向滚动条。所以拆成两行：
        # 上行选按键与动作，下行放开关与操作按钮。
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)

        self.key_button = KeyCaptureButton(_as_str(cfg.get('key')), self)
        self.key_button.keyCaptured.connect(self._on_key_captured)
        self.key_button.setMinimumWidth(96)
        top.addWidget(self.key_button)

        # 只想解除按键但保留这条动作配置时用，不必把整行删掉重加
        self.clear_key_button = PushButton('取消绑定', self)
        self.clear_key_button.setFixedWidth(84)
        self.clear_key_button.setToolTip('清空这一行的按键，动作配置保留')
        self.clear_key_button.clicked.connect(self._on_clear_key)

        self.trigger_combo = ComboBox(self)
        self.trigger_combo.setMinimumWidth(88)
        for code, label in TRIGGER_OPTIONS:
            self.trigger_combo.addItem(label, userData=code)
        trigger = _as_str(cfg.get('trigger'), 'press')
        _set_combo_index(self.trigger_combo, 1 if trigger == 'release' else 0)
        self.trigger_combo.currentIndexChanged.connect(self._emit_changed)
        top.addWidget(self.trigger_combo)

        self.animation_combo = ComboBox(self)
        self.animation_combo.setMinimumWidth(120)
        _fill_animation_combo(self.animation_combo, NO_ANIMATION_TEXT, [], '')
        self.animation_combo.currentIndexChanged.connect(self._emit_changed)
        top.addWidget(self.animation_combo, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        bottom.addWidget(self.clear_key_button)

        self.loop_check = CheckBox(self)
        self.loop_check.setText('循环')
        self.loop_check.setChecked(_as_bool(cfg.get('loop'), True))
        self.loop_check.toggled.connect(self._emit_changed)
        bottom.addWidget(self.loop_check)

        self.interruptible_check = CheckBox(self)
        self.interruptible_check.setText('可打断')
        self.interruptible_check.setChecked(_as_bool(cfg.get('interruptible'), True))
        self.interruptible_check.toggled.connect(self._emit_changed)
        bottom.addWidget(self.interruptible_check)

        bottom.addStretch(1)

        self.preview_button = TransparentToolButton(FIF.PLAY, self)
        self.preview_button.setFixedSize(32, 32)
        self.preview_button.setIconSize(QSize(16, 16))
        self.preview_button.setToolTip('试听这条绑定选择的动作')
        self.preview_button.clicked.connect(self._on_preview)
        bottom.addWidget(self.preview_button)

        # 图标工具按钮本身就按图标排版，不会像普通按钮那样把图标裁掉
        self.delete_button = TransparentToolButton(FIF.DELETE, self)
        self.delete_button.setFixedSize(32, 32)
        self.delete_button.setIconSize(QSize(16, 16))
        self.delete_button.setToolTip('删除这条绑定')
        self.delete_button.clicked.connect(lambda: self.deleteRequested.emit(self))
        bottom.addWidget(self.delete_button)

        outer.addLayout(top)
        outer.addLayout(bottom)

        self._sync_clear_button()

    # --- 对外接口 ---------------------------------------------------------

    def set_animations(self, names, selected: str = None) -> None:
        current = self.current_animation() if selected is None else selected
        _fill_animation_combo(self.animation_combo, NO_ANIMATION_TEXT, names, current or '')

    def current_animation(self) -> str:
        return _combo_value(self.animation_combo, '')

    def get_config(self) -> dict:
        trigger = _combo_value(self.trigger_combo, 'press')
        return {
            'key': self.key_button.binding_key(),
            'trigger': trigger if trigger in TRIGGER_CODES else 'press',
            'animation': self.current_animation(),
            'loop': self.loop_check.isChecked(),
            'interruptible': self.interruptible_check.isChecked(),
        }

    # --- 信号 -------------------------------------------------------------

    def _emit_changed(self, *args) -> None:
        self.changed.emit()

    def _on_key_captured(self, name: str = '') -> None:
        # 绑定新键后“取消绑定”要变成可用
        self._sync_clear_button()
        self._emit_changed()

    def _on_clear_key(self) -> None:
        if not self.key_button.binding_key():
            return
        self.key_button.set_binding_key('')
        self._sync_clear_button()
        self._emit_changed()

    def _sync_clear_button(self) -> None:
        self.clear_key_button.setEnabled(bool(self.key_button.binding_key()))

    def _on_preview(self) -> None:
        self.previewRequested.emit(self.current_animation())

    # --- 主题 -------------------------------------------------------------

    def apply_theme_style(self) -> None:
        dark = isDarkTheme()
        if dark:
            border = 'rgba(255, 255, 255, 0.08)'
            bg = 'rgba(255, 255, 255, 0.043)'
            hover_bg = 'rgba(255, 255, 255, 0.08)'
            hover_border = 'rgba(0, 120, 212, 0.6)'
        else:
            border = 'rgba(0, 0, 0, 0.08)'
            bg = 'rgba(255, 255, 255, 0.6)'
            hover_bg = 'rgba(255, 255, 255, 0.9)'
            hover_border = 'rgba(0, 120, 212, 0.4)'

        _set_style_sheet_if_changed(self, f"""
            SimpleCardWidget#pet3dBindingCard {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 8px;
            }}
            SimpleCardWidget#pet3dBindingCard:hover {{
                background-color: {hover_bg};
                border: 1px solid {hover_border};
            }}
        """)

    # --- 拖拽排序 ---------------------------------------------------------

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(event)
            return
        distance = (event.position().toPoint() - self._drag_start_pos).manhattanLength()
        if distance < QApplication.startDragDistance():
            super().mouseMoveEvent(event)
            return

        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(self.MIME_TYPE, QByteArray(b'move'))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(event.position().toPoint())
        drag.exec(Qt.DropAction.MoveAction)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)


class BindingListContainer(QWidget):
    """绑定行的投放容器：只判断「落到第几行之间」，真正的移动交给设置控件。"""

    MIME_TYPE = BINDING_MIME_TYPE

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(self.MIME_TYPE):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(self.MIME_TYPE):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        source = event.source()
        if not isinstance(source, KeyBindingRow):
            event.ignore()
            return
        self.owner.move_binding_row(source, self._drop_index(event.position().toPoint()))
        event.acceptProposedAction()

    def _drop_index(self, pos: QPoint) -> int:
        for index, row in enumerate(self.owner.binding_rows):
            if pos.y() < row.geometry().center().y():
                return index
        return len(self.owner.binding_rows)


# ---------------------------------------------------------------------------
# 一行 GSI 事件绑定
# ---------------------------------------------------------------------------

class GsiEventRow(SimpleCardWidget):
    """固定事件类型的一行：只允许挑动作，低血量额外允许挑阈值。"""

    changed = Signal()

    def __init__(self, event_type: str, title: str, parent=None):
        super().__init__(parent)
        self.event_type = event_type
        self.setObjectName('pet3dGsiCard')
        UIStyles.apply_styles(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        self.title_label = BodyLabel(title, self)
        self.title_label.setMinimumWidth(88)
        top_row.addWidget(self.title_label)

        self.animation_combo = ComboBox(self)
        # 宽度由 _fill_animation_combo 统一固定，这里不要再设最小宽度，
        # 否则会和固定宽度冲突并把行撑宽
        _fill_animation_combo(self.animation_combo, NO_TRIGGER_TEXT, [], '')
        self.animation_combo.currentIndexChanged.connect(self._emit_changed)
        top_row.addWidget(self.animation_combo, 1)

        layout.addLayout(top_row)

        # 阈值只对「血量偏低」有效，其它事件直接隐藏，免得用户以为它不起作用；
        # 单独一行放，避免和标题、下拉挤在同一行把卡片撑宽。
        self.threshold_container = QWidget(self)
        threshold_layout = QHBoxLayout(self.threshold_container)
        threshold_layout.setContentsMargins(0, 0, 0, 0)
        threshold_layout.setSpacing(8)
        self.threshold_label = BodyLabel('血量低于', self.threshold_container)
        self.threshold_spin = SpinBox(self.threshold_container)
        self.threshold_spin.setRange(1, 100)
        self.threshold_spin.setValue(DEFAULT_THRESHOLD)
        self.threshold_spin.valueChanged.connect(self._emit_changed)
        threshold_layout.addWidget(self.threshold_label)
        threshold_layout.addWidget(self.threshold_spin)
        threshold_layout.addStretch(1)
        self.threshold_container.setVisible(event_type in GSI_THRESHOLD_EVENTS)
        layout.addWidget(self.threshold_container)

        self.apply_theme_style()

    def apply_config(self, config, animation_names) -> None:
        cfg = _as_dict(config)
        self.threshold_spin.blockSignals(True)
        self.threshold_spin.setValue(_as_int(cfg.get('threshold'), DEFAULT_THRESHOLD, 1, 100))
        self.threshold_spin.blockSignals(False)
        _fill_animation_combo(
            self.animation_combo,
            NO_TRIGGER_TEXT,
            animation_names,
            _as_str(cfg.get('animation')),
        )

    def current_animation(self) -> str:
        return _combo_value(self.animation_combo, '')

    def get_config(self) -> dict:
        return {
            'type': self.event_type,
            'animation': self.current_animation(),
            'threshold': _as_int(self.threshold_spin.value(), DEFAULT_THRESHOLD, 1, 100),
        }

    def _emit_changed(self, *args) -> None:
        self.changed.emit()

    def apply_theme_style(self) -> None:
        dark = isDarkTheme()
        if dark:
            border = 'rgba(255, 255, 255, 0.08)'
            bg = 'rgba(255, 255, 255, 0.043)'
            hover_bg = 'rgba(255, 255, 255, 0.08)'
            hover_border = 'rgba(0, 120, 212, 0.6)'
        else:
            border = 'rgba(0, 0, 0, 0.08)'
            bg = 'rgba(255, 255, 255, 0.6)'
            hover_bg = 'rgba(255, 255, 255, 0.9)'
            hover_border = 'rgba(0, 120, 212, 0.4)'

        _set_style_sheet_if_changed(self, f"""
            SimpleCardWidget#pet3dGsiCard {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 8px;
            }}
            SimpleCardWidget#pet3dGsiCard:hover {{
                background-color: {hover_bg};
                border: 1px solid {hover_border};
            }}
        """)


# ---------------------------------------------------------------------------
# 设置控件主体
# ---------------------------------------------------------------------------

class Pet3DSettingWidget(QWidget):
    """3D 桌宠设置面板。

    上层页面只通过三个信号与本控件交互：配置改动（configChanged）、
    试听某个动作（previewRequested）、模型变化（modelChanged）。
    """

    configChanged = Signal()
    previewRequested = Signal(str)
    modelChanged = Signal(str)

    def __init__(self, config_manager, parent=None, embedded: bool = False):
        super().__init__(parent)
        self.config_manager = config_manager
        # embedded=True 表示外层页面已经提供了滚动区域；此时不再自建 ScrollArea，
        # 否则会出现双滚动条，而且两层 20px 边距叠加会把内容挤得很窄。
        self._embedded = bool(embedded)
        self._loading = True
        self._applying_theme = False
        # Do not mutate descendant QSS inside Qt/Fluent's stylesheet traversal.
        # A child timer coalesces changes and is cancelled when this widget dies.
        self._theme_timer = QTimer(self)
        self._theme_timer.setSingleShot(True)
        self._theme_timer.timeout.connect(self.apply_theme_style)
        qconfig.themeChangedFinished.connect(self._queue_theme_style)
        self._status_error = False
        self._model_names = []
        self._animation_names = []
        self._model_loaded = False
        self._unknown_events = []
        self._binding_rows = []
        self._gsi_rows = []
        self._cfg = self._normalize_config(DEFAULTS)

        self._setup_ui()
        self.reload_from_config()

    # ------------------------------------------------------------------
    # 对外契约
    # ------------------------------------------------------------------

    def reload_from_config(self) -> None:
        """重新从配置加载并刷新所有控件（切页、外部改配置时调用）。"""
        self._loading = True
        try:
            raw = self._read_config()
            self._cfg = self._normalize_config(raw)
            self._refresh_model_combo()
            self._reload_animations()
            self._sanitize_animation_refs()
            self._sync_model_buttons()
            self._sync_action_controls()
            self._rebuild_binding_rows()
            self._sync_gsi_rows()
            self.apply_theme_style()
            if self._cfg != raw:
                # 补默认值、清理失效动作名的结果要落盘，否则下次启动还会读到脏数据
                self._write_config(emit=False)
        finally:
            self._loading = False

    def set_status(self, text: str, error: bool = False) -> None:
        """底部状态提示；error=True 用红色，便于一眼看出导入/删除失败。"""
        self._status_error = bool(error)
        self.status_label.setText(str(text) if text is not None else '')
        self._apply_status_style()

    # ------------------------------------------------------------------
    # 界面搭建
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        if self._embedded:
            # 外层页面已经在滚动了，这里再套一层会出现双滚动条，且两层内边距
            # 叠加会把内容挤得很窄——那正是「所有东西挤在一起」的来源。
            self.scroll_area = None
            self.view = QWidget(self)
            self.view.setObjectName('view')
            root.addWidget(self.view, 1)
            margins = (0, 0, 0, 0)
            spacing = 14
        else:
            self.scroll_area = ScrollArea(self)
            self.scroll_area.setObjectName('pet3dSettingScroll')
            self.scroll_area.setWidgetResizable(True)
            # 背景交给外层页面，滚动区本身必须透明，否则会挡住卡片圆角
            self.scroll_area.setStyleSheet(
                'QScrollArea {background: transparent; border: none;} #view {background: transparent;}'
            )
            self.view = QWidget(self.scroll_area)
            self.view.setObjectName('view')
            root.addWidget(self.scroll_area, 1)
            margins = (20, 20, 20, 20)
            spacing = 8

        self.content_layout = QVBoxLayout(self.view)
        self.content_layout.setContentsMargins(*margins)
        self.content_layout.setSpacing(spacing)
        self.content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._build_model_group()
        self._build_action_group()
        self._build_binding_section()
        self._build_gsi_section()
        self.content_layout.addStretch(1)

        if self.scroll_area is not None:
            self.scroll_area.setWidget(self.view)

        self.status_label = CaptionLabel(STATUS_READY_TEXT, self)
        self.status_label.setObjectName('pet3dStatusLabel')
        self.status_label.setContentsMargins(*((0, 10, 0, 4) if self._embedded
                                               else (20, 4, 20, 10)))
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    def _build_model_group(self) -> None:
        self.model_group = SettingCardGroup('模型', self.view)

        self.model_card = SettingCard(
            FIF.VIEW,
            '模型文件',
            '桌宠使用的骨骼动画模型，支持 .glb / .gltf',
            self.model_group,
        )

        # 下拉框与两个按钮并排会超出窄窗口的可用宽度，改为上下两行
        controls = QVBoxLayout()
        controls.setSpacing(6)

        self.model_combo = ComboBox(self.model_card)
        # 固定宽度：模型文件名可能很长，允许它自撑会把卡片顶宽
        self.model_combo.setSizePolicy(QSizePolicy.Policy.Fixed,
                                       QSizePolicy.Policy.Fixed)
        self.model_combo.setFixedWidth(210)
        self.model_combo.currentIndexChanged.connect(self._on_model_combo_changed)
        controls.addWidget(self.model_combo)

        model_buttons = QHBoxLayout()
        model_buttons.setSpacing(8)
        model_buttons.addStretch(1)
        self.add_model_button = PushButton(FIF.FOLDER_ADD, '添加模型', self.model_card)
        self.add_model_button.clicked.connect(self._on_add_model)
        model_buttons.addWidget(self.add_model_button)
        self.delete_model_button = PushButton(FIF.DELETE, '删除此模型', self.model_card)
        self.delete_model_button.clicked.connect(self._on_delete_model)
        model_buttons.addWidget(self.delete_model_button)
        controls.addLayout(model_buttons)

        self.model_card.hBoxLayout.addLayout(controls, 1)
        self.model_card.hBoxLayout.addSpacing(16)

        self.model_group.addSettingCard(self.model_card)
        self.content_layout.addWidget(self.model_group)

    def _add_slider_row(self, card: SettingCard, minimum: int, maximum: int,
                        value: int, label_text: str):
        """在设置卡片右侧塞一条「滑块 + 数值」的行，返回两者供后续更新。"""
        row = QHBoxLayout()
        row.setSpacing(10)
        # 方向必须显式给：Slider(parent) 在这个版本里会退化成竖向滑块
        slider = Slider(Qt.Orientation.Horizontal, card)
        slider.setRange(minimum, maximum)
        slider.setValue(value)
        label = BodyLabel(label_text, card)
        label.setMinimumWidth(70)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(slider, 1)
        row.addWidget(label)
        card.hBoxLayout.addLayout(row, 1)
        card.hBoxLayout.addSpacing(16)
        return slider, label

    def _build_action_group(self) -> None:
        self.action_group = SettingCardGroup('动作', self.view)

        # 1. 待机动作
        self.idle_card = SettingCard(
            FIF.GAME,
            '待机动作',
            '没有按键触发时循环播放的动作；选“（绑定姿态）”则保持模型默认姿势',
            self.action_group,
        )
        self.idle_combo = ComboBox(self.idle_card)
        self.idle_combo.setMinimumWidth(200)
        self.idle_combo.setMaximumWidth(320)
        _fill_animation_combo(self.idle_combo, IDLE_EMPTY_TEXT, [], '')
        self.idle_combo.currentIndexChanged.connect(self._on_idle_animation_changed)
        self.idle_card.hBoxLayout.addWidget(self.idle_combo, 0, Qt.AlignmentFlag.AlignRight)
        self.idle_card.hBoxLayout.addSpacing(12)

        self.idle_preview_button = PushButton('▶', self.idle_card)
        self.idle_preview_button.setFixedWidth(40)
        self.idle_preview_button.setToolTip('试听当前待机动作')
        self.idle_preview_button.clicked.connect(self._on_preview_idle)
        self.idle_card.hBoxLayout.addWidget(
            self.idle_preview_button, 0, Qt.AlignmentFlag.AlignRight
        )
        self.idle_card.hBoxLayout.addSpacing(16)
        self.action_group.addSettingCard(self.idle_card)

        self.preview_card = SettingCard(FIF.PLAY, '动作预览',
            '', self.action_group)
        self.preview_loop_check = CheckBox('循环播放', self.preview_card)
        self.preview_loop_check.setToolTip('仅循环预览；按键动作仍使用各自的循环设置')
        self.preview_loop_check.toggled.connect(self._on_preview_loop_changed)
        self.stop_preview_button = PushButton('停止预览', self.preview_card)
        self.stop_preview_button.clicked.connect(lambda: self._emit_preview(''))
        self.preview_card.hBoxLayout.addWidget(self.preview_loop_check)
        self.preview_card.hBoxLayout.addSpacing(12)
        self.preview_card.hBoxLayout.addWidget(self.stop_preview_button)
        self.preview_card.hBoxLayout.addSpacing(16)
        self.action_group.addSettingCard(self.preview_card)

        # 2. 渲染帧率
        self.fps_card = SettingCard(
            FIF.SPEED_HIGH,
            '渲染帧率',
            '帧率越高动作越流畅，也越占用显卡',
            self.action_group,
        )
        self.fps_slider, self.fps_label = self._add_slider_row(
            self.fps_card, MIN_FPS, MAX_FPS, DEFAULTS['fps'], '%d FPS' % DEFAULTS['fps']
        )
        self.fps_slider.valueChanged.connect(self._on_fps_changed)
        self.action_group.addSettingCard(self.fps_card)

        # 3. 相机缩放（滑块用整数百分比，配置里存 0.25~4.0 的浮点）
        self.zoom_card = SettingCard(
            FIF.ZOOM_IN,
            '相机缩放',
            '放大或缩小模型在画面中的占比',
            self.action_group,
        )
        self.zoom_slider, self.zoom_label = self._add_slider_row(
            self.zoom_card,
            int(MIN_ZOOM * 100),
            int(MAX_ZOOM * 100),
            int(DEFAULTS['zoom'] * 100),
            '%.2f×' % DEFAULTS['zoom'],
        )
        self.zoom_slider.valueChanged.connect(self._on_zoom_changed)
        self.action_group.addSettingCard(self.zoom_card)

        # 4. 纵向微调
        self.vertical_card = SettingCard(
            FIF.MOVE,
            '纵向微调',
            '上下移动模型，修正脚底到屏幕边缘的距离',
            self.action_group,
        )
        self.vertical_slider, self.vertical_label = self._add_slider_row(
            self.vertical_card,
            -OFFSET_PERCENT_LIMIT,
            OFFSET_PERCENT_LIMIT,
            int(DEFAULTS['vertical_offset'] * 100),
            '%+.2f' % DEFAULTS['vertical_offset'],
        )
        self.vertical_slider.valueChanged.connect(self._on_vertical_offset_changed)
        self.action_group.addSettingCard(self.vertical_card)

        # 5. 屏幕显示尺寸
        self.size_card = SettingCard(
            FIF.ZOOM,
            '显示尺寸',
            '桌宠窗口在屏幕上的显示大小',
            self.action_group,
        )
        self.size_slider, self.size_label = self._add_slider_row(
            self.size_card, MIN_SIZE, MAX_SIZE, DEFAULTS['size'], '%d px' % DEFAULTS['size']
        )
        self.size_slider.valueChanged.connect(self._on_size_changed)
        self.action_group.addSettingCard(self.size_card)

        # 6. 显示模式
        self.display_mode_card = SettingCard(
            FIF.SEND,
            '显示模式',
            '选择在游戏内显示，或生成专门给 OBS 捕获的输出窗口',
            self.action_group,
        )
        self.display_mode_combo = ComboBox(self.display_mode_card)
        self.display_mode_combo.setMinimumWidth(160)
        for code, label in DISPLAY_MODE_OPTIONS:
            self.display_mode_combo.addItem(label, userData=code)
        self.display_mode_combo.currentIndexChanged.connect(self._on_display_mode_changed)
        self.display_mode_card.hBoxLayout.addWidget(
            self.display_mode_combo, 0, Qt.AlignmentFlag.AlignRight
        )
        self.display_mode_card.hBoxLayout.addSpacing(16)
        self.action_group.addSettingCard(self.display_mode_card)

        self.content_layout.addWidget(self.action_group)

    def _build_binding_section(self) -> None:
        self.binding_title = SubtitleLabel('按键绑定', self.view)
        self.content_layout.addWidget(self.binding_title)

        self.binding_hint = CaptionLabel('按下快捷键播放对应动作，作用于游戏窗口', self.view)
        self.content_layout.addWidget(self.binding_hint)

        self.binding_card = SimpleCardWidget(self.view)
        self.binding_card.setObjectName('pet3dBindingPanel')
        UIStyles.apply_styles(self.binding_card)
        binding_layout = QVBoxLayout(self.binding_card)
        binding_layout.setContentsMargins(16, 16, 16, 16)
        binding_layout.setSpacing(10)

        self.binding_container = BindingListContainer(self, self.binding_card)
        self.binding_container.setObjectName('customPanel')
        self.binding_layout = QVBoxLayout(self.binding_container)
        self.binding_layout.setContentsMargins(0, 0, 0, 0)
        self.binding_layout.setSpacing(8)
        binding_layout.addWidget(self.binding_container)

        self.binding_empty_label = CaptionLabel(
            '还没有按键绑定，点击“添加绑定”开始配置', self.binding_card
        )
        self.binding_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.binding_empty_label.setContentsMargins(0, 8, 0, 8)
        binding_layout.addWidget(self.binding_empty_label)

        button_row = QHBoxLayout()
        self.add_binding_button = PrimaryPushButton(FIF.ADD, '添加绑定', self.binding_card)
        self.add_binding_button.clicked.connect(self._on_add_binding)
        button_row.addStretch(1)
        button_row.addWidget(self.add_binding_button)
        binding_layout.addLayout(button_row)

        self.content_layout.addWidget(self.binding_card)

    def _build_gsi_section(self) -> None:
        self.gsi_title = SubtitleLabel('GSI 事件', self.view)
        self.content_layout.addWidget(self.gsi_title)

        self.gsi_hint = CaptionLabel('由游戏状态自动触发动作', self.view)
        self.content_layout.addWidget(self.gsi_hint)

        self.gsi_card = SimpleCardWidget(self.view)
        self.gsi_card.setObjectName('pet3dGsiPanel')
        UIStyles.apply_styles(self.gsi_card)
        gsi_layout = QVBoxLayout(self.gsi_card)
        gsi_layout.setContentsMargins(16, 16, 16, 16)
        gsi_layout.setSpacing(8)

        for event_type, title in GSI_EVENT_OPTIONS:
            row = GsiEventRow(event_type, title, self.gsi_card)
            row.changed.connect(self._on_gsi_changed)
            self._gsi_rows.append(row)
            gsi_layout.addWidget(row)

        self.content_layout.addWidget(self.gsi_card)

    # ------------------------------------------------------------------
    # 配置读写
    # ------------------------------------------------------------------

    def _read_config(self) -> dict:
        if self.config_manager is None:
            return {}
        try:
            raw = self.config_manager.get(CONFIG_KEY, {})
        except Exception as exc:  # 配置层坏掉时也要能把界面画出来
            self.set_status('读取配置失败：%s' % exc, error=True)
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_config(self, emit: bool = True) -> bool:
        if self.config_manager is None:
            return False

        stored = {}
        try:
            raw = self.config_manager.get(CONFIG_KEY, {})
            if isinstance(raw, dict):
                stored = raw
        except Exception:
            stored = {}

        # 只覆盖本控件负责的键；enabled、描边、动作过渡、配置档等由别处维护，
        # 必须以磁盘现值为准，否则控件加载时的旧快照会把它们整段抹掉
        # （表现就是：改了描边、换个模型后描边设置消失）。
        merged = dict(stored)
        for key in OWNED_KEYS:
            if key in self._cfg:
                merged[key] = self._cfg[key]
        merged.setdefault('enabled', self._cfg.get('enabled', False))
        self._cfg = merged

        try:
            self.config_manager.set(CONFIG_KEY, merged)
        except Exception as exc:
            self.set_status('保存配置失败：%s' % exc, error=True)
            return False
        if emit:
            self.configChanged.emit()
        return True

    def _save(self) -> None:
        """控件改动后的统一出口：加载期间不回写，避免把默认值盖到磁盘上。"""
        if self._loading:
            return
        self._write_config(emit=True)

    def _normalize_config(self, raw) -> dict:
        """把任意形状的配置收敛成界面可以放心使用的结构。"""
        source = _as_dict(raw)
        cfg = dict(source)  # 未知键原样保留，方便以后加字段

        # enabled 由上层页面控制：这里既不显示也不改写，只保证键存在
        cfg.setdefault('enabled', DEFAULTS['enabled'])

        cfg['model'] = _as_str(cfg.get('model')).strip()
        cfg['idle_animation'] = _as_str(cfg.get('idle_animation'))
        cfg['zoom'] = _as_float(cfg.get('zoom'), DEFAULTS['zoom'], MIN_ZOOM, MAX_ZOOM)
        cfg['vertical_offset'] = _as_float(
            cfg.get('vertical_offset'), DEFAULTS['vertical_offset'], -1.0, 1.0
        )
        cfg['fps'] = _as_int(cfg.get('fps'), DEFAULTS['fps'], MIN_FPS, MAX_FPS)
        cfg['size'] = _as_int(cfg.get('size'), DEFAULTS['size'], MIN_SIZE, MAX_SIZE)
        cfg['offset_x'] = _as_int(cfg.get('offset_x'), DEFAULTS['offset_x'], -65536, 65536)
        cfg['offset_y'] = _as_int(cfg.get('offset_y'), DEFAULTS['offset_y'], -65536, 65536)
        cfg['preview_loop'] = _as_bool(cfg.get('preview_loop'), False)

        mode = _as_str(cfg.get('display_mode'))
        cfg['display_mode'] = mode if mode in DISPLAY_MODE_CODES else DEFAULTS['display_mode']

        cfg['bindings'] = [
            self._normalize_binding(item)
            for item in _as_list(cfg.get('bindings'))
            if isinstance(item, dict)
        ]
        cfg['events'] = self._normalize_events(cfg.get('events'))
        return cfg

    def _normalize_binding(self, item: dict) -> dict:
        trigger = _as_str(item.get('trigger'))
        return {
            'key': _normalize_key_name(item.get('key')),
            'trigger': trigger if trigger in TRIGGER_CODES else 'press',
            'animation': _as_str(item.get('animation')),
            'loop': _as_bool(item.get('loop'), True),
            'interruptible': _as_bool(item.get('interruptible'), True),
        }

    def _normalize_events(self, value) -> list:
        """六种 GSI 事件固定存在；认不出来的事件原样留在列表末尾，不丢用户数据。"""
        known = {}
        extras = []
        for item in _as_list(value):
            if not isinstance(item, dict):
                continue
            event_type = item.get('type')
            if event_type in GSI_EVENT_NAME_MAP:
                known[event_type] = {
                    'type': event_type,
                    'animation': _as_str(item.get('animation')),
                    'threshold': _as_int(item.get('threshold'), DEFAULT_THRESHOLD, 1, 100),
                }
            else:
                extras.append(dict(item))

        self._unknown_events = extras
        events = []
        for event_type, _title in GSI_EVENT_OPTIONS:
            events.append(known.get(event_type) or {
                'type': event_type,
                'animation': '',
                'threshold': DEFAULT_THRESHOLD,
            })
        return events + extras

    # ------------------------------------------------------------------
    # 模型与动作列表
    # ------------------------------------------------------------------

    def _refresh_model_combo(self) -> None:
        try:
            names = models_store.list_models()
        except Exception:
            names = []
        self._model_names = [name for name in names if isinstance(name, str)]
        current = _as_str(self._cfg.get('model'))

        combo = self.model_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            if not self._model_names:
                combo.addItem(NO_MODEL_TEXT, userData='')
            elif current and current not in self._model_names:
                # 文件被外部删掉时仍然显示名字，用户才知道配置指向的是哪个模型
                combo.addItem('%s（文件缺失）' % current, userData=current)
            elif not current:
                combo.addItem(UNSELECTED_MODEL_TEXT, userData='')
            for name in self._model_names:
                combo.addItem(name, userData=name)
            index = combo.findData(current)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.setEnabled(bool(self._model_names) or bool(current))
        finally:
            combo.blockSignals(False)

    def _sync_model_buttons(self) -> None:
        self.delete_model_button.setEnabled(bool(_as_str(self._cfg.get('model'))))

    def _reload_animations(self) -> None:
        """重新读取当前模型的动作列表；任何失败都只落到状态栏，不抛异常。"""
        self._animation_names = []
        self._model_loaded = False
        model = _as_str(self._cfg.get('model'))
        if not model:
            self.set_status('尚未选择模型，桌宠将保持默认姿态')
            return

        try:
            path = models_store.model_path(model)
        except Exception:
            path = ''
        if not path:
            self.set_status('找不到模型文件：%s' % model, error=True)
            return

        try:
            entries = glb_meta.read_animation_list(path)
        except ModelMetaError as exc:
            self.set_status('动作列表读取失败：%s' % exc, error=True)
            return
        except Exception as exc:  # 解析层的意外同样不能把设置页带崩
            self.set_status('动作列表读取失败：%s' % exc, error=True)
            return

        seen = set()
        names = []
        for entry in entries or ():
            if not isinstance(entry, dict):
                continue
            name = _as_str(entry.get('name'))
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
        self._animation_names = names
        self._model_loaded = True
        if names:
            self.set_status('模型「%s」共有 %d 个动作' % (model, len(names)))
        else:
            self.set_status('模型「%s」没有内置动作，只能使用绑定姿态' % model)

    def _sanitize_animation_refs(self) -> bool:
        """保留未匹配的动作；下拉框标记不可用，避免换模型时丢失绑定。"""
        if not self._model_loaded:
            return False
        model_actions.adapt_actions(self._cfg, self._animation_names)
        return False

    def _fill_idle_combo(self) -> None:
        _fill_animation_combo(
            self.idle_combo,
            IDLE_EMPTY_TEXT,
            self._animation_names,
            _as_str(self._cfg.get('idle_animation')),
        )

    def _refresh_animation_widgets(self) -> None:
        """换模型之后，所有动作下拉框都要按新列表重建。"""
        self._fill_idle_combo()
        self._rebuild_binding_rows()
        self._sync_gsi_rows()

    # ------------------------------------------------------------------
    # 控件同步
    # ------------------------------------------------------------------

    def _sync_action_controls(self) -> None:
        cfg = self._cfg
        self._fill_idle_combo()

        _set_slider_value(self.fps_slider, cfg['fps'])
        self.fps_label.setText('%d FPS' % cfg['fps'])

        zoom = cfg['zoom']
        _set_slider_value(self.zoom_slider, int(round(zoom * 100)))
        self.zoom_label.setText('%.2f×' % zoom)

        offset = cfg['vertical_offset']
        _set_slider_value(self.vertical_slider, int(round(offset * 100)))
        self.vertical_label.setText('%+.2f' % offset)

        _set_slider_value(self.size_slider, cfg['size'])
        self.size_label.setText('%d px' % cfg['size'])

        _set_combo_index(self.display_mode_combo, 1 if cfg['display_mode'] == 'capture' else 0)
        self.preview_loop_check.blockSignals(True)
        self.preview_loop_check.setChecked(cfg['preview_loop'])
        self.preview_loop_check.blockSignals(False)

    def _sync_gsi_rows(self) -> None:
        events = {}
        for item in _as_list(self._cfg.get('events')):
            if isinstance(item, dict) and item.get('type') in GSI_EVENT_NAME_MAP:
                events[item.get('type')] = item
        for row in self._gsi_rows:
            row.apply_config(events.get(row.event_type, {}), self._animation_names)

    def _collect_bindings(self) -> None:
        self._cfg['bindings'] = [row.get_config() for row in self._binding_rows]

    def _update_binding_empty_state(self) -> None:
        self.binding_empty_label.setVisible(not self._binding_rows)

    # ------------------------------------------------------------------
    # 按键绑定增删排序
    # ------------------------------------------------------------------

    def _clear_binding_rows(self) -> None:
        while self.binding_layout.count():
            item = self.binding_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._binding_rows = []

    def _rebuild_binding_rows(self) -> None:
        self._clear_binding_rows()
        for binding in _as_list(self._cfg.get('bindings')):
            self._add_binding_row_widget(binding)
        self._update_binding_empty_state()

    def _add_binding_row_widget(self, config) -> None:
        cfg = _as_dict(config)
        row = KeyBindingRow(cfg, self.binding_container)
        row.deleteRequested.connect(self._on_binding_delete_requested)
        row.previewRequested.connect(self._on_row_preview)
        row.changed.connect(self._on_binding_row_changed)
        self._binding_rows.append(row)
        self.binding_layout.addWidget(row)
        row.set_animations(self._animation_names, _as_str(cfg.get('animation')))

    def _on_add_binding(self) -> None:
        if self._loading:
            return
        self._add_binding_row_widget(dict(NEW_BINDING_TEMPLATE))
        self._update_binding_empty_state()
        self._collect_bindings()
        self._save()

    def _on_binding_row_changed(self, *args) -> None:
        if self._loading:
            return
        self._collect_bindings()
        self._save()

    def _on_binding_delete_requested(self, row) -> None:
        if self._loading:
            return
        if row in self._binding_rows:
            self._binding_rows.remove(row)
            self.binding_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._update_binding_empty_state()
        self._collect_bindings()
        self._save()

    def move_binding_row(self, row, target_index: int) -> None:
        """拖拽落点换算成列表位置；索引要按「先取后插」修正一次。"""
        if row not in self._binding_rows:
            return
        source_index = self._binding_rows.index(row)
        if target_index > source_index:
            target_index -= 1
        target_index = max(0, min(target_index, len(self._binding_rows) - 1))
        if target_index == source_index:
            return

        self._binding_rows.pop(source_index)
        self._binding_rows.insert(target_index, row)
        self.binding_layout.removeWidget(row)
        self.binding_layout.insertWidget(target_index, row)
        self._collect_bindings()
        self._save()

    # ------------------------------------------------------------------
    # 预览
    # ------------------------------------------------------------------

    def _emit_preview(self, animation: str) -> None:
        if self._loading:
            return
        name = animation or ''
        self.previewRequested.emit(name)
        self.set_status('试听动作：%s' % name if name else '已停止试听')

    def _on_preview_idle(self) -> None:
        self._emit_preview(_as_str(self._cfg.get('idle_animation')))

    def _on_row_preview(self, animation: str) -> None:
        self._emit_preview(animation)

    def _on_preview_loop_changed(self, checked: bool) -> None:
        if not self._loading:
            self._cfg['preview_loop'] = bool(checked)
            self._save()

    # ------------------------------------------------------------------
    # 控件事件
    # ------------------------------------------------------------------

    def _on_fps_changed(self, value) -> None:
        if self._loading:
            return
        self._cfg['fps'] = _as_int(value, DEFAULTS['fps'], MIN_FPS, MAX_FPS)
        self.fps_label.setText('%d FPS' % self._cfg['fps'])
        self._save()

    def _on_zoom_changed(self, value) -> None:
        if self._loading:
            return
        zoom = _as_float(float(value) / 100.0, DEFAULTS['zoom'], MIN_ZOOM, MAX_ZOOM)
        self._cfg['zoom'] = round(zoom, 2)
        self.zoom_label.setText('%.2f×' % self._cfg['zoom'])
        self._save()

    def _on_vertical_offset_changed(self, value) -> None:
        if self._loading:
            return
        offset = _as_float(float(value) / 100.0, 0.0, -1.0, 1.0)
        self._cfg['vertical_offset'] = round(offset, 2)
        self.vertical_label.setText('%+.2f' % self._cfg['vertical_offset'])
        self._save()

    def _on_size_changed(self, value) -> None:
        if self._loading:
            return
        self._cfg['size'] = _as_int(value, DEFAULTS['size'], MIN_SIZE, MAX_SIZE)
        self.size_label.setText('%d px' % self._cfg['size'])
        self._save()

    def _on_idle_animation_changed(self, index) -> None:
        if self._loading:
            return
        self._cfg['idle_animation'] = _combo_value(self.idle_combo, '')
        self._save()

    def _on_display_mode_changed(self, index) -> None:
        if self._loading:
            return
        mode = _combo_value(self.display_mode_combo, DEFAULTS['display_mode'])
        self._cfg['display_mode'] = (
            mode if mode in DISPLAY_MODE_CODES else DEFAULTS['display_mode']
        )
        self._save()

    def _on_gsi_changed(self, *args) -> None:
        if self._loading:
            return
        self._cfg['events'] = (
            [row.get_config() for row in self._gsi_rows] + list(self._unknown_events)
        )
        self._save()

    def _on_model_combo_changed(self, index) -> None:
        if self._loading:
            return
        name = _combo_value(self.model_combo, '')
        if name == _as_str(self._cfg.get('model')):
            return
        self._select_model(name)

    def _select_model(self, name):
        old_model = self._cfg.get('model', '')
        self._cfg['model'] = name
        self._reload_animations()
        self._cfg['model'] = old_model
        model_actions.switch_model(self._cfg, name, self._animation_names)
        self._refresh_model_combo()
        self._refresh_animation_widgets()
        self._sync_model_buttons()
        self._write_config(emit=False)
        self.modelChanged.emit(name)
        self.configChanged.emit()

    # ------------------------------------------------------------------
    # 模型的导入与删除
    # ------------------------------------------------------------------

    def _show_error(self, title: str, message: str) -> None:
        self.set_status('%s：%s' % (title, message), error=True)
        InfoBar.error(title, message, parent=self)

    def _on_add_model(self) -> None:
        if self._loading:
            return
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            '选择 3D 模型',
            '',
            '3D 模型 (*.glb *.gltf);;所有文件 (*)',
        )
        if not path:
            return

        try:
            name = models_store.import_model(path)
        except Exception as exc:  # 复制失败（路径不可写、文件被占用……）只提示不抛
            self._show_error('导入模型失败', str(exc))
            return

        self._select_model(_as_str(name).strip())

        self.set_status('已导入模型：%s' % self._cfg['model'])
        InfoBar.success('导入成功', '已导入模型：%s' % self._cfg['model'], parent=self)

    def _on_delete_model(self) -> None:
        if self._loading:
            return
        model = _as_str(self._cfg.get('model'))
        if not model:
            self._show_error('删除模型失败', '当前没有选择任何模型')
            return

        answer = QMessageBox.question(
            self,
            '删除模型',
            '确定要从模型库删除「%s」吗？该操作不可撤销。' % model,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            removed = models_store.delete_model(model)
        except Exception as exc:
            self._show_error('删除模型失败', str(exc))
            return
        if not removed:
            self._show_error('删除模型失败', '无法删除文件「%s」' % model)
            return

        # 删除的可能正是当前模型：退到列表里剩下的第一个，没有就清空
        try:
            remaining = [name for name in models_store.list_models() if isinstance(name, str)]
        except Exception:
            remaining = []
        self._select_model(remaining[0] if remaining else '')

        self.set_status('已删除模型：%s' % model)
        InfoBar.success('删除成功', '已删除模型：%s' % model, parent=self)

    # ------------------------------------------------------------------
    # 主题适配
    # ------------------------------------------------------------------

    def apply_theme_style(self) -> None:
        """深/浅色主题下重刷卡片背景、边框和提示文字颜色。"""
        if self._applying_theme or not hasattr(self, 'binding_card'):
            return
        self._theme_timer.stop()
        self._applying_theme = True
        try:
            dark = isDarkTheme()
            if dark:
                border = 'rgba(255, 255, 255, 0.08)'
                bg = 'rgba(255, 255, 255, 0.043)'
                hover_bg = 'rgba(255, 255, 255, 0.08)'
                hover_border = 'rgba(0, 120, 212, 0.6)'
            else:
                border = 'rgba(0, 0, 0, 0.08)'
                bg = 'rgba(255, 255, 255, 0.6)'
                hover_bg = 'rgba(255, 255, 255, 0.9)'
                hover_border = 'rgba(0, 120, 212, 0.4)'

            _set_style_sheet_if_changed(self.binding_card, f"""
                SimpleCardWidget#pet3dBindingPanel {{
                    background-color: {bg};
                    border: 1px solid {border};
                    border-radius: 8px;
                }}
                SimpleCardWidget#pet3dBindingPanel:hover {{
                    background-color: {hover_bg};
                    border: 1px solid {hover_border};
                }}
            """)
            _set_style_sheet_if_changed(self.gsi_card, f"""
                SimpleCardWidget#pet3dGsiPanel {{
                    background-color: {bg};
                    border: 1px solid {border};
                    border-radius: 8px;
                }}
                SimpleCardWidget#pet3dGsiPanel:hover {{
                    background-color: {hover_bg};
                    border: 1px solid {hover_border};
                }}
            """)
            _set_style_sheet_if_changed(self.binding_container,
                'QWidget#customPanel { background-color: transparent; }'
            )

            for row in self._binding_rows:
                row.apply_theme_style()
            for row in self._gsi_rows:
                row.apply_theme_style()
            self._apply_status_style()
        finally:
            self._applying_theme = False

    def _apply_status_style(self) -> None:
        """状态行和说明文字用标签自带的 setTextColor。

        这里不能直接 setStyleSheet('color: …')：qfluentwidgets 的标签会在主题变化时
        重新应用自己的样式表，把颜色覆盖回默认值。setTextColor 会同时登记浅色/深色
        两套颜色，主题切换后由标签自己刷新成对应的那一套。
        """
        hint_light = QColor(0, 0, 0, 153)
        hint_dark = QColor(255, 255, 255, 158)
        for label in (self.binding_hint, self.gsi_hint):
            _set_label_colors_if_changed(label, hint_light, hint_dark)

        if self._status_error:
            _set_label_colors_if_changed(self.status_label, QColor('#c42b1c'), QColor('#ff99a4'))
        else:
            _set_label_colors_if_changed(self.status_label, QColor(0, 0, 0), QColor(255, 255, 255))

    def _queue_theme_style(self):
        timer = getattr(self, '_theme_timer', None)
        if timer is not None and not self._applying_theme and not timer.isActive():
            timer.start(0)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.ThemeChange,
            QEvent.Type.ApplicationPaletteChange,
            QEvent.Type.StyleChange,
        ):
            self._queue_theme_style()


# ---------------------------------------------------------------------------
# 自测入口：python -m app.ui.pet3d_setting_widget
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    import sys

    from PySide6.QtCore import QTimer

    class MemoryConfigManager:
        """内存版配置读写，只为自测：接口与 ConfigManager 的 get/set 一致。"""

        def __init__(self):
            self._values = {}

        def get(self, key, default=None):
            return self._values.get(key, default)

        def set(self, key, value):
            self._values[key] = value

    app = QApplication.instance() or QApplication(sys.argv)

    window = QWidget()
    window.setWindowTitle('3D pet settings self test')
    window.resize(1000, 760)
    window_layout = QVBoxLayout(window)
    window_layout.setContentsMargins(0, 0, 0, 0)

    widget = Pet3DSettingWidget(MemoryConfigManager(), window)
    window_layout.addWidget(widget)
    window.show()

    model_file = models_store.model_path('Hoshino (Battle).glb')
    try:
        animation_count = len(glb_meta.read_animation_list(model_file))
        print('animation count: %d' % animation_count)
    except ModelMetaError:
        print('animation count: 0 (model unavailable)')

    # 自动退出，避免命令行自测时卡在事件循环里
    QTimer.singleShot(500, app.quit)
    sys.exit(app.exec())
