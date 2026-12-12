"""Local music-kit editor and preview, sharing the application's GSI service."""
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFileDialog, QFontComboBox, QFormLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action, BodyLabel, CaptionLabel, ComboBox, DoubleSpinBox, DropDownPushButton,
    FluentIcon as FIF, InfoBar, LineEdit, ListWidget, MessageBox, MessageBoxBase,
    PrimaryPushButton, PushButton, RoundMenu, ScrollArea, SimpleCardWidget,
    Slider, SpinBox, SubtitleLabel, SwitchButton, TitleLabel,
)

from app.logic.music_box_events import SLOTS, SLOT_MAP, FINISH_BEFORE_SWITCH_EVENTS, BOMB_WARNING_EVENTS
from app.logic.music_box_library import AUDIO_EXTENSIONS, event_options, validate_clip
from app.ui.fluent_dialogs import TextInputDialog
from app.ui.mvp_banner import MvpBanner
from app.ui.mvp_banner_placement import MvpBannerPlacementDialog


class JobSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class AssetJob(QRunnable):
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.signals = JobSignals()

    def run(self):
        try:
            self.signals.done.emit(self.operation())
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class ClipDialog(MessageBoxBase):
    def __init__(self, controller, event, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.event = event
        self.clips = [dict(clip, path=str(controller.library.resolve(controller.kit, clip)))
                      for clip in controller.kit['tracks'].get(event, [])]
        self.current = -1
        self.loading = False
        self.viewLayout.addWidget(SubtitleLabel(SLOT_MAP[event].title, self))
        options = event_options(controller.kit, event)
        hint = BodyLabel('可添加多个备选切片。开启随机后，每次播放和循环换片时重新抽取，多首时不连续重复。', self)
        hint.setWordWrap(True)
        self.viewLayout.addWidget(hint)
        random_row = QHBoxLayout()
        random_row.addWidget(BodyLabel('随机播放', self), 1)
        self.random_play = SwitchButton(self)
        self.random_play.setOnText('每次重抽，多首时不连续重复')
        self.random_play.setOffText('固定播放当前选中切片')
        self.random_play.setChecked(options['random'])
        random_row.addWidget(self.random_play)
        self.viewLayout.addLayout(random_row)
        self.finish_before_switch = None
        self.finish_options = None
        self.t_round_end_override = None
        if event in BOMB_WARNING_EVENTS:
            t_row = QHBoxLayout()
            t_row.addWidget(BodyLabel('T 方延续播放', self), 1)
            self.t_round_end_override = SwitchButton(self)
            self.t_round_end_override.setOnText('爆炸获胜后继续播放')
            self.t_round_end_override.setOffText('按正常事件切换')
            self.t_round_end_override.setChecked(options['t_round_end_override'])
            t_row.addWidget(self.t_round_end_override)
            self.viewLayout.addLayout(t_row)
            t_hint = CaptionLabel('仅自己为 T 方且 C4 爆炸获胜时，用当前十秒曲目代替胜利/MVP；提前消灭 CT 或回合失败时，立即切换对应音乐。', self)
            t_hint.setWordWrap(True)
            self.viewLayout.addWidget(t_hint)
        if event in FINISH_BEFORE_SWITCH_EVENTS or event in BOMB_WARNING_EVENTS:
            self.finish_options = QWidget(self)
            finish_layout = QVBoxLayout(self.finish_options)
            finish_layout.setContentsMargins(0, 0, 0, 0)
            finish_row = QHBoxLayout()
            finish_row.addWidget(BodyLabel('完整播放后切换', self.finish_options), 1)
            self.finish_before_switch = SwitchButton(self.finish_options)
            self.finish_before_switch.setOnText('播完当前切片再切换')
            self.finish_before_switch.setOffText('允许新事件打断')
            self.finish_before_switch.setChecked(options['finish_before_switch'])
            finish_row.addWidget(self.finish_before_switch)
            finish_layout.addLayout(finish_row)
            text = ('开启后等待切片播完再切换准备阶段等后续音乐，0 秒为剩余完整音频。提前消灭 CT、回合失败和手动停止仍立即切换。'
                    if event in BOMB_WARNING_EVENTS else
                    '按设置时长完整播放一次；时长为 0 时播完剩余音频。停止播放和手动试听仍立即生效。')
            finish_hint = CaptionLabel(text, self.finish_options)
            finish_hint.setWordWrap(True)
            finish_layout.addWidget(finish_hint)
            self.viewLayout.addWidget(self.finish_options)
            if self.t_round_end_override is not None:
                self.finish_options.setVisible(self.t_round_end_override.isChecked())
        self.list = ListWidget(self)
        self.list.setFixedHeight(126)
        self.viewLayout.addWidget(self.list)
        row = QHBoxLayout()
        self.add_button = PushButton(FIF.ADD, '添加音频', self)
        self.remove_button = PushButton(FIF.DELETE, '移除', self)
        self.preview_button = PushButton(FIF.PLAY, '试听此切片', self)
        row.addWidget(self.add_button)
        row.addWidget(self.remove_button)
        row.addStretch()
        row.addWidget(self.preview_button)
        self.viewLayout.addLayout(row)

        form = QFormLayout()
        form.setSpacing(12)
        self.start = DoubleSpinBox(self)
        self.start.setRange(0, 86400)
        self.start.setDecimals(2)
        self.start.setSuffix(' 秒')
        self.duration = DoubleSpinBox(self)
        self.duration.setRange(0, 3600)
        self.duration.setDecimals(2)
        self.duration.setSuffix(' 秒')
        self.volume = Slider(Qt.Horizontal, self)
        self.volume.setRange(0, 100)
        self.volume_value = CaptionLabel('100%', self)
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.volume, 1)
        volume_row.addWidget(self.volume_value)
        self.loop = SwitchButton(self)
        self.loop.setOnText('连续播放')
        self.loop.setOffText('播放一次')
        form.addRow('从音频的位置开始', self.start)
        form.addRow('播放时长（0 为完整剩余音频）', self.duration)
        form.addRow('切片音量', volume_row)
        form.addRow('循环', self.loop)
        self.viewLayout.addLayout(form)
        note = CaptionLabel('开启随机后，循环播完会重新选片，多首时不连续重复；关闭随机则循环当前切片。试听时不循环。', self)
        note.setWordWrap(True)
        self.viewLayout.addWidget(note)
        self.widget.setMinimumWidth(540)
        self.yesButton.setText('保存切片')
        self.cancelButton.setText('取消')
        self.add_button.clicked.connect(self._add)
        self.remove_button.clicked.connect(self._remove)
        self.preview_button.clicked.connect(self._preview)
        self.list.currentRowChanged.connect(self._select)
        self.start.valueChanged.connect(self._store)
        self.duration.valueChanged.connect(self._store)
        self.volume.valueChanged.connect(self._store)
        self.loop.checkedChanged.connect(self._store)
        self.finished.connect(lambda _: controller.end_preview())
        self._refresh(options['selected_index'])
        if self.t_round_end_override is not None:
            self.t_round_end_override.checkedChanged.connect(self._set_t_finish_visible)
            self._set_t_finish_visible(self.t_round_end_override.isChecked())

    def _set_t_finish_visible(self, enabled):
        self.finish_options.setVisible(enabled)
        # Keep the extra setting inside the usual 750x780 application window;
        # the audio list remains scrollable when the child option is shown.
        self.list.setFixedHeight(80 if enabled else 126)

    def playback_options(self):
        return {'random': self.random_play.isChecked(), 'selected_index': max(0, self.current),
                'finish_before_switch': bool(self.finish_before_switch and self.finish_before_switch.isChecked()),
                't_round_end_override': bool(self.t_round_end_override and self.t_round_end_override.isChecked())}

    def _refresh(self, selected=0):
        self.current = -1
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addItems([clip.get('name') or Path(clip['path']).name for clip in self.clips])
        self.list.blockSignals(False)
        self.list.setCurrentRow(min(selected, len(self.clips) - 1))
        if not self.clips:
            self._select(-1)
        self.add_button.setEnabled(len(self.clips) < 64)

    def _select(self, index):
        self.current = index
        valid = 0 <= index < len(self.clips)
        for widget in (self.start, self.duration, self.volume, self.loop, self.remove_button, self.preview_button):
            widget.setEnabled(valid)
        if not valid:
            return
        self.loading = True
        clip = self.clips[index]
        self.start.setValue(clip['start'])
        self.duration.setValue(clip['duration'])
        self.volume.setValue(int(clip['volume']))
        self.volume_value.setText(f"{int(clip['volume'])}%")
        self.loop.setChecked(clip['loop'])
        self.loading = False

    def _store(self, *_):
        if self.loading or not 0 <= self.current < len(self.clips):
            return
        self.clips[self.current].update(start=self.start.value(), duration=self.duration.value(),
                                        volume=self.volume.value(), loop=self.loop.isChecked())
        self.volume_value.setText(f'{self.volume.value()}%')

    def _add(self):
        patterns = ' '.join('*' + ext for ext in sorted(AUDIO_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(self, '选择音频切片', '', f'音频文件 ({patterns})')
        if not paths:
            return
        start = len(self.clips)
        for path in paths[:64 - start]:
            self.clips.append(validate_clip({'path': path, 'name': Path(path).name}, self.event))
        self._refresh(start)

    def _remove(self):
        if 0 <= self.current < len(self.clips):
            index = self.current
            self.controller.end_preview()
            self.clips.pop(index)
            self._refresh(index)

    def _preview(self):
        if 0 <= self.current < len(self.clips):
            self.controller.preview(self.event, self.clips[self.current])


class MvpBannerDialog(MessageBoxBase):
    def __init__(self, controller, parent):
        super().__init__(parent)
        self.controller = controller
        settings = controller.current_mvp_banner()
        self.avatar_path = settings['avatar']
        self.cover_path = settings['music_cover']
        self.font_family = settings['font_family']
        self.banner_layout = settings['layout'].copy()
        self.widget.setMinimumWidth(535)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('MVP 横条', self))

        preview = QWidget(self)
        preview.setObjectName('mvpBannerPreview')
        preview.setAttribute(Qt.WA_StyledBackground)
        preview.setStyleSheet('#mvpBannerPreview { background: #1c2127; border-radius: 6px; }')
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(8, 4, 8, 4)
        self.banner = MvpBanner(preview)
        self.banner.setFixedHeight(80)
        preview_layout.addWidget(self.banner)
        self.viewLayout.addWidget(preview)

        preview_controls = QHBoxLayout()
        preview_controls.addWidget(CaptionLabel('预览阵营', self))
        self.preview_team = ComboBox(self)
        self.preview_team.addItem('CT 方 · 蓝色', userData='CT')
        self.preview_team.addItem('T 方 · 金色', userData='T')
        preview_controls.addWidget(self.preview_team)
        preview_controls.addStretch()
        placement = PushButton('调整位置和大小', self)
        placement.clicked.connect(self._edit_placement)
        preview_controls.addWidget(placement)
        replay = PushButton('重播动画', self)
        replay.clicked.connect(self._replay_preview)
        preview_controls.addWidget(replay)
        self.viewLayout.addLayout(preview_controls)

        form = QFormLayout()
        form.setVerticalSpacing(9)
        avatar_row = QHBoxLayout()
        self.avatar_button = PushButton(self)
        self.avatar_button.clicked.connect(self._choose_avatar)
        clear_avatar = PushButton('清除', self)
        clear_avatar.clicked.connect(self._clear_avatar)
        avatar_row.addWidget(self.avatar_button, 1)
        avatar_row.addWidget(clear_avatar)
        form.addRow('头像', avatar_row)

        cover_row = QHBoxLayout()
        self.cover_button = PushButton(self)
        self.cover_button.clicked.connect(self._choose_cover)
        clear_cover = PushButton('清除', self)
        clear_cover.setAccessibleName('清除音乐封面')
        clear_cover.clicked.connect(self._clear_cover)
        cover_row.addWidget(self.cover_button, 1)
        cover_row.addWidget(clear_cover)
        form.addRow('音乐封面', cover_row)

        font_row = QHBoxLayout()
        self.font_picker = QFontComboBox(self)
        self.font_picker.setMinimumHeight(32)
        self.font_picker.setAccessibleName('横条显示字体')
        self.font_picker.setToolTip('选择系统已安装的字体，应用于名字、音乐盒信息和奖项文案。')
        self.font_picker.setCurrentFont(QFont(self.font_family or MvpBanner.DEFAULT_FONT_FAMILY))
        self.font_picker.currentFontChanged.connect(self._set_font)
        font_row.addWidget(self.font_picker, 1)
        default_font = PushButton('恢复默认', self)
        default_font.clicked.connect(self._reset_font)
        font_row.addWidget(default_font)
        form.addRow('显示字体', font_row)

        self.name = LineEdit(self)
        self.name.setMaxLength(48)
        self.name.setPlaceholderText('留空时使用游戏内名称')
        self.name.setText(settings['name'])
        form.addRow('显示名', self.name)

        self.music = LineEdit(self)
        self.music.setMaxLength(100)
        self.music.setPlaceholderText('留空时使用当前音乐盒名称')
        self.music.setText(settings['music'])
        form.addRow('音乐盒信息', self.music)

        self.award = LineEdit(self)
        self.award.setMaxLength(80)
        self.award.setText(settings['award'])
        self.award.setToolTip('文案中的 {kills} 会替换为显示的击杀数')
        form.addRow('奖项文案', self.award)

        self.kills = SpinBox(self)
        self.kills.setRange(-1, 99)
        self.kills.setSpecialValueText('自动读取本回合')
        self.kills.setValue(-1 if settings['kills'] is None else settings['kills'])
        form.addRow('击杀数', self.kills)

        counter_row = QHBoxLayout()
        self.count_switch = SwitchButton(self)
        self.count_switch.setChecked(settings['count_enabled'])
        self.count_label = CaptionLabel(f'本音乐盒已累计 {controller.local_mvp_count()} 次 MVP', self)
        counter_row.addWidget(self.count_switch)
        counter_row.addWidget(self.count_label, 1)
        form.addRow('MVP 计数', counter_row)
        self.count_switch.setToolTip('仅累计开启后工具箱确认的本人 MVP，按音乐盒保存在本机；关闭保留次数。不是 Steam 库存中的官方计数。')

        self.seconds = SpinBox(self)
        self.seconds.setRange(1, 15)
        self.seconds.setSuffix(' 秒')
        self.seconds.setValue(settings['seconds'])
        form.addRow('最长显示时长', self.seconds)
        self.viewLayout.addLayout(form)

        for field in (self.name, self.music, self.award):
            field.textChanged.connect(self._update_preview)
        self.kills.valueChanged.connect(self._update_preview)
        self.count_switch.checkedChanged.connect(self._update_preview)
        self.preview_team.currentIndexChanged.connect(self._update_preview)
        self.finished.connect(self.banner.stop)
        self._update_preview()

    def settings(self):
        return dict(self.controller.current_mvp_banner(), avatar=self.avatar_path, music_cover=self.cover_path,
                    name=self.name.text(), music=self.music.text(), award=self.award.text(), font_family=self.font_family,
                    kills=None if self.kills.value() == -1 else self.kills.value(),
                    count_enabled=self.count_switch.isChecked(),
                    seconds=self.seconds.value(), layout=self.banner_layout.copy())

    def _choose_avatar(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择 MVP 头像', '', '图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)')
        if path:
            self.avatar_path = path
            self._update_preview()

    def _clear_avatar(self):
        self.avatar_path = ''
        self._update_preview()

    def _choose_cover(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择音乐封面', '', '图片 (*.png *.jpg *.jpeg *.webp *.bmp)')
        if path:
            self.cover_path = path
            self._update_preview()

    def _clear_cover(self):
        self.cover_path = ''
        self._update_preview()

    def _set_font(self, font):
        self.font_family = font.family()
        self._update_preview()

    def _reset_font(self):
        self.font_family = ''
        with QSignalBlocker(self.font_picker):
            self.font_picker.setCurrentFont(QFont(MvpBanner.DEFAULT_FONT_FAMILY))
        self._update_preview()

    def _replay_preview(self):
        self.banner.play(self.seconds.value() * 1000)

    def _edit_placement(self):
        dialog = MvpBannerPlacementDialog(self._preview_content(), self.banner_layout, self)
        if dialog.exec():
            self.banner_layout = dialog.placement()
        dialog.deleteLater()

    def _preview_content(self):
        content = self.controller.mvp_banner_content(self.settings(), '示例玩家', 3)
        return dict(content, team=self.preview_team.currentData())

    def _update_preview(self, *_):
        for button, path in ((self.avatar_button, self.avatar_path), (self.cover_button, self.cover_path)):
            filename = Path(path).name
            button.setText(filename[:32] if filename else '选择图片')
            button.setToolTip(path)
        self.banner.set_content(**self._preview_content())


class MusicBoxPage(ScrollArea):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.job = None
        self._completion = None
        self.view = QWidget(self)
        self.view.setObjectName('musicBoxView')
        self.layout = QVBoxLayout(self.view)
        self.layout.setContentsMargins(20, 14, 20, 24)
        self.layout.setSpacing(10)
        self.layout.setAlignment(Qt.AlignTop)
        self.setWidget(self.view)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet('QScrollArea {background: transparent; border: none;} #musicBoxView {background: transparent;}')
        self.layout.addWidget(TitleLabel('创意音乐盒', self))
        intro = BodyLabel('为游戏事件配置自己的音乐切片，支持独立音量、试听和音乐包分享。', self)
        intro.setWordWrap(True)
        self.layout.addWidget(intro)

        master = SimpleCardWidget(self)
        master_layout = QVBoxLayout(master)
        master_layout.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        row.addWidget(SubtitleLabel('启用创意音乐盒', master), 1)
        self.enable = SwitchButton(master)
        self.enable.setOnText('开')
        self.enable.setOffText('关')
        row.addWidget(self.enable)
        master_layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(BodyLabel('音乐音量', master))
        self.volume = Slider(Qt.Horizontal, master)
        self.volume.setRange(0, 100)
        row.addWidget(self.volume, 1)
        self.volume_value = CaptionLabel('50%', master)
        self.volume_value.setMinimumWidth(34)
        row.addWidget(self.volume_value)
        self.stop_button = PushButton('停止播放', master)
        row.addWidget(self.stop_button)
        master_layout.addLayout(row)
        self.status = CaptionLabel(controller.status, master)
        self.status.setWordWrap(True)
        master_layout.addWidget(self.status)
        self.layout.addWidget(master)

        row = QHBoxLayout()
        self.kits = ComboBox(self)
        self.kits.setMinimumWidth(160)
        row.addWidget(self.kits, 1)
        self.create_button = PrimaryPushButton('新建', self)
        self.import_button = PushButton('导入 ZIP', self)
        self.export_button = PushButton('导出', self)
        self.more = DropDownPushButton('管理', self)
        menu = RoundMenu(parent=self.more)
        menu.addAction(Action(FIF.EDIT, '重命名', triggered=self._rename))
        menu.addAction(Action(FIF.DELETE, '删除音乐盒', triggered=self._delete))
        self.more.setMenu(menu)
        for button in (self.create_button, self.import_button, self.export_button, self.more):
            row.addWidget(button)
        self.layout.addLayout(row)
        self.summary = CaptionLabel('', self)
        self.summary.setWordWrap(True)
        self.layout.addWidget(self.summary)

        mvp = SimpleCardWidget(self)
        mvp_layout = QHBoxLayout(mvp)
        mvp_layout.setContentsMargins(16, 12, 16, 12)
        mvp_layout.addWidget(BodyLabel('游戏内 MVP 横条', mvp), 1)
        self.mvp_settings = PushButton('设置与预览', mvp)
        self.mvp_settings.clicked.connect(self._edit_mvp_banner)
        mvp_layout.addWidget(self.mvp_settings)
        self.mvp_enable = SwitchButton(mvp)
        self.mvp_enable.setOnText('开')
        self.mvp_enable.setOffText('关')
        self.mvp_enable.checkedChanged.connect(self._toggle_mvp_banner)
        mvp_layout.addWidget(self.mvp_enable)
        self.layout.addWidget(mvp)

        timing = SimpleCardWidget(self)
        timing_layout = QVBoxLayout(timing)
        timing_layout.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        label = BodyLabel('缺少 C4 倒计时时允许估算', timing)
        row.addWidget(label, 1)
        self.estimate = SwitchButton(timing)
        self.estimate.setOnText('开')
        self.estimate.setOffText('关')
        row.addWidget(self.estimate)
        timing_layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(CaptionLabel('C4 总计时', timing))
        self.bomb_seconds = SpinBox(timing)
        self.bomb_seconds.setRange(11, 180)
        self.bomb_seconds.setSuffix(' 秒')
        row.addWidget(self.bomb_seconds)
        row.addSpacing(8)
        row.addWidget(CaptionLabel('回合实际剩余', timing))
        self.round_remaining = CaptionLabel('', timing)
        row.addWidget(self.round_remaining)
        timing_layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(CaptionLabel('C4 十秒提示提前补偿', timing), 1)
        self.warning_lead = SpinBox(timing)
        self.warning_lead.setRange(0, 2000)
        self.warning_lead.setSingleStep(50)
        self.warning_lead.setSuffix(' 毫秒')
        row.addWidget(self.warning_lead)
        timing_layout.addLayout(row)
        hint = CaptionLabel('回合开始时同步实际时间，随后本地倒计时；画面校时在临近十秒时短暂复核，确认前不播放十秒音乐。GSI 提供的时间优先，安包后使用 C4 计时。', timing)
        hint.setWordWrap(True)
        timing_layout.addWidget(hint)
        row = QHBoxLayout()
        row.addWidget(CaptionLabel('启动音效后再播放菜单音乐（0 为不等待）', timing), 1)
        self.startup_wait = SpinBox(timing)
        self.startup_wait.setRange(0, 120)
        self.startup_wait.setSuffix(' 秒')
        self.startup_wait.setToolTip('已配置启动音效时，从本次游戏首次菜单数据起等待；不会自动读取音效时长。')
        row.addWidget(self.startup_wait)
        timing_layout.addLayout(row)
        self.layout.addWidget(timing)

        visual = SimpleCardWidget(self)
        visual_layout = QVBoxLayout(visual)
        visual_layout.setContentsMargins(16, 12, 16, 12)
        row = QHBoxLayout()
        row.addWidget(BodyLabel('低延迟 C4 图标识别', visual), 1)
        self.visual_reset = PushButton('重新学习', visual)
        row.addWidget(self.visual_reset)
        visual_layout.addLayout(row)
        hint = CaptionLabel('随音乐盒自动启用，已内置图标模板；图标不匹配时可重新学习。切出游戏后停止读取，图标不可用时由 GSI 触发。', visual)
        hint.setWordWrap(True)
        visual_layout.addWidget(hint)
        self.visual_status = CaptionLabel(controller.visual_monitor.status, visual)
        self.visual_status.setWordWrap(True)
        visual_layout.addWidget(self.visual_status)
        self.layout.addWidget(visual)

        self.cards = {}
        for slot in SLOTS:
            card = SimpleCardWidget(self)
            layout = QHBoxLayout(card)
            layout.setContentsMargins(16, 12, 16, 12)
            text = QVBoxLayout()
            title = BodyLabel(slot.title, card)
            hint = CaptionLabel(slot.hint, card)
            hint.setWordWrap(True)
            count = CaptionLabel('未设置切片', card)
            text.addWidget(title)
            text.addWidget(hint)
            text.addWidget(count)
            layout.addLayout(text, 1)
            preview = PushButton('试听', card)
            edit = PushButton('设置', card)
            layout.addWidget(preview)
            layout.addWidget(edit)
            preview.clicked.connect(lambda checked=False, key=slot.key: controller.preview(key))
            edit.clicked.connect(lambda checked=False, key=slot.key: self._edit(key))
            self.cards[slot.key] = (count, preview, edit)
            self.layout.addWidget(card)

        note = CaptionLabel('首次使用请在设置中重新生成 GSI 配置并重启 CS2。若与游戏原音乐重叠，可在游戏中调低对应音乐音量。\n'
                            '计时器被遮挡或切出游戏时暂停读取；安包者信息缺失时使用通用切片。', self)
        note.setWordWrap(True)
        self.layout.addWidget(note)
        reference = BodyLabel('<a href="https://github.com/TYFALY/CS-Jukebox-V2">音乐事件设计参考 CS-Jukebox-V2</a>', self)
        reference.setOpenExternalLinks(True)
        self.layout.addWidget(reference)
        self.enable.checkedChanged.connect(controller.set_enabled)
        self.volume.valueChanged.connect(self._volume_changed)
        self.estimate.checkedChanged.connect(self._timing_changed)
        self.bomb_seconds.valueChanged.connect(self._timing_changed)
        controller.round_time_changed.connect(self._show_round_time)
        self.warning_lead.valueChanged.connect(controller.set_warning_lead)
        self.startup_wait.valueChanged.connect(controller.set_startup_wait)
        self.visual_reset.clicked.connect(controller.reset_visual_template)
        controller.visual_status_changed.connect(self.visual_status.setText)
        self.stop_button.clicked.connect(controller.stop)
        self.create_button.clicked.connect(self._create)
        self.import_button.clicked.connect(self._import)
        self.export_button.clicked.connect(self._export)
        self.kits.currentIndexChanged.connect(self._select)
        controller.changed.connect(self.refresh)
        controller.status_changed.connect(self.status.setText)
        controller.error.connect(self._error)
        self.refresh()

    def refresh(self):
        kit = self.controller.kit
        busy = self.job is not None
        self.enable.blockSignals(True)
        self.enable.setChecked(self.controller.enabled)
        self.enable.blockSignals(False)
        with QSignalBlocker(self.mvp_enable):
            self.mvp_enable.setChecked(self.controller.current_mvp_banner()['enabled'])
        self.volume.blockSignals(True)
        self.volume.setValue(int(self.controller.settings['volume']))
        self.volume.blockSignals(False)
        self.volume_value.setText(f'{self.volume.value()}%')
        self._show_round_time(self.controller.round_seconds_remaining)
        for widget, key in ((self.estimate, 'estimate_timers'), (self.bomb_seconds, 'bomb_seconds'), (self.warning_lead, 'c4_warning_lead_ms'), (self.startup_wait, 'startup_wait_seconds')):
            widget.blockSignals(True)
            if widget is self.estimate:
                widget.setChecked(bool(self.controller.settings[key]))
            else:
                widget.setValue(int(self.controller.settings[key]))
            widget.blockSignals(False)
        self.kits.blockSignals(True)
        self.kits.clear()
        kits = self.controller.library.list_kits()
        for item in kits:
            self.kits.addItem(item['name'], userData=item['id'])
        if kit:
            self.kits.setCurrentIndex(next((i for i, item in enumerate(kits) if item['id'] == kit['id']), -1))
        else:
            self.kits.setPlaceholderText('先新建或导入音乐盒')
        self.kits.blockSignals(False)
        count = sum(bool(clips) for clips in kit['tracks'].values()) if kit else 0
        self.summary.setText(f'已配置 {count} / {len(SLOTS)} 个事件；可在各事件设置中选择随机或固定播放。' if kit
                             else '音乐盒还没有音频。点击“新建”开始配置，或导入已有音乐包。')
        for widget in (self.kits, self.create_button, self.import_button, self.mvp_enable, self.mvp_settings):
            widget.setEnabled(not busy)
        for widget in (self.export_button, self.more):
            widget.setEnabled(bool(kit) and not busy)
        for key, (label, preview, edit) in self.cards.items():
            clips = kit['tracks'].get(key, []) if kit else []
            mode = '随机播放' if kit and event_options(kit, key)['random'] else '固定播放'
            label.setText(f'{len(clips)} 个切片 · {mode}' if clips else '未设置切片')
            preview.setEnabled(bool(clips) and not busy)
            edit.setEnabled(bool(kit) and not busy)

    def _volume_changed(self, value):
        self.controller.set_volume(value)
        self.volume_value.setText(f'{value}%')

    def _toggle_mvp_banner(self, enabled):
        try:
            self.controller.set_mvp_banner(dict(self.controller.current_mvp_banner(), enabled=enabled))
        except (OSError, ValueError) as exc:
            with QSignalBlocker(self.mvp_enable):
                self.mvp_enable.setChecked(self.controller.current_mvp_banner()['enabled'])
            self._error(str(exc))

    def _edit_mvp_banner(self):
        dialog = MvpBannerDialog(self.controller, self.window())
        if dialog.exec():
            try:
                self.controller.set_mvp_banner(dialog.settings())
            except (OSError, ValueError) as exc:
                self._error(str(exc))
        dialog.deleteLater()

    def _timing_changed(self, *_):
        self.controller.set_timing(self.estimate.isChecked(), self.bomb_seconds.value())

    def _show_round_time(self, seconds):
        source = '画面同步' if self.controller.round_time_source == 'hud' else '游戏数据'
        self.round_remaining.setText('等待实际计时' if seconds is None else f'{seconds // 60:02d}:{seconds % 60:02d}（{source}）')

    def _select(self, index):
        if index >= 0:
            self.controller.select_kit(self.kits.itemData(index))

    def _create(self):
        dialog = TextInputDialog('新建音乐盒', '音乐盒名称', '', self.window())
        if dialog.exec():
            try:
                kit = self.controller.library.create(dialog.get_text())
                self.controller.select_kit(kit['id'])
            except (OSError, ValueError) as exc:
                self._error(str(exc))
        dialog.deleteLater()

    def _rename(self):
        kit = self.controller.kit
        if not kit:
            return
        dialog = TextInputDialog('重命名音乐盒', '音乐盒名称', kit['name'], self.window())
        if dialog.exec():
            try:
                self.controller.library.rename(kit['id'], dialog.get_text())
                self.controller.reload_library()
            except (OSError, ValueError) as exc:
                self._error(str(exc))
        dialog.deleteLater()

    def _delete(self):
        kit = self.controller.kit
        if kit and MessageBox('删除音乐盒', f"确定删除“{kit['name']}”及其素材？", self.window()).exec():
            self.controller.stop()
            self._run_job(lambda: self.controller.library.delete(kit['id']), '音乐盒已删除')

    def _edit(self, event):
        if not self.controller.kit:
            return
        kit_id = self.controller.kit['id']
        dialog = ClipDialog(self.controller, event, self.window())
        if dialog.exec():
            clips = dialog.clips
            options = dialog.playback_options()
            self.controller.stop()
            self._run_job(lambda: self.controller.library.assign(kit_id, event, clips, options), '切片已保存')
        dialog.deleteLater()

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入音乐盒', '', '音乐包 (*.zip)')
        if path:
            self._run_job(lambda: self.controller.library.import_zip(path), '音乐盒已导入', select=True)

    def _export(self):
        kit = self.controller.kit
        if not kit:
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出音乐盒', 'music-kit.zip', '音乐包 (*.zip)')
        if path:
            if not path.lower().endswith('.zip'):
                path += '.zip'
            banner = self.controller.current_mvp_banner()
            self._run_job(lambda: self.controller.library.export(kit['id'], path, mvp_banner=banner), '音乐盒已导出')

    def _run_job(self, operation, message, select=False):
        if self.job is not None:
            return
        self._completion = (message, select)
        self.job = AssetJob(operation)
        self.job.signals.done.connect(self._job_done)
        self.job.signals.failed.connect(self._job_failed)
        self.status.setText('正在处理音乐文件…')
        self.refresh()
        QThreadPool.globalInstance().start(self.job)

    @Slot(object)
    def _job_done(self, result):
        message, select = self._completion
        self.job = None
        self.controller.reload_library()
        if select and isinstance(result, dict):
            self.controller.select_kit(result['id'])
        self.status.setText(message)
        InfoBar.success('创意音乐盒', message, parent=self.window(), duration=2500)

    @Slot(str)
    def _job_failed(self, message):
        self.job = None
        self.refresh()
        self._error(message)

    @Slot(str)
    def _error(self, message):
        self.status.setText(message)
        InfoBar.error('创意音乐盒', message, parent=self.window(), duration=7000)
