import os
from ...logic.flash_background import flash_image_extensions
from ...logic.kill_icon_config import apply_gif_size_default, gif_max_duration_ms, kill_icon_offsets
from ..kill_icon_label import KillIconLabel
from ..killconfirm_binding_dialog import KillConfirmBindingDialog
from ..builtin_media_dialog import BuiltinMediaDialog
from ..dialog_scrolling import fit_dialog_contents
from ...logic.kill_effect_presets import (effective_kill_settings, select_builtin_icon,
                                         set_scheme, set_kill_option)
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFileDialog, QColorDialog
from PySide6.QtCore import Qt, QTimer, QSize, QPropertyAnimation, QSignalBlocker
from shiboken6 import isValid
from qfluentwidgets import (ScrollArea, SettingCardGroup, SettingCard,
                           PushSettingCard, PushButton, FluentIcon as FIF, LineEdit, MessageBoxBase, SubtitleLabel, BodyLabel, SwitchButton, Slider, InfoBar, DoubleSpinBox, ComboBox, SpinBox)


def _web_only_targets(config_manager, visual_config):
    if visual_config.get('boss_key_target_type', 'url') != 'url':
        visual_config.update(boss_key_target_type='url', boss_key_target='',
                             boss_key_url='', boss_key_enabled=False)
        config_manager.set('visual', visual_config)
    return visual_config


class VisualSettingCard(SettingCard):
    def __init__(self, icon, title, content=None, parent=None, preview_text=None):
        super().__init__(icon, title, content, parent)

        self.preview_btn = PushButton(preview_text, self) if preview_text else None
        self.setting_btn = PushButton("设置", self)
        self.switch_btn = SwitchButton("关", self)
        self.switch_btn.setOnText("开")
        self.switch_btn.setOffText("关")

        if self.preview_btn:
            self.hBoxLayout.addWidget(self.preview_btn, 0, Qt.AlignmentFlag.AlignRight)
            self.hBoxLayout.addSpacing(8)
        self.hBoxLayout.addWidget(self.setting_btn, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)
        self.hBoxLayout.addWidget(self.switch_btn, 0, Qt.AlignmentFlag.AlignRight)
        self.hBoxLayout.addSpacing(16)


class CompatibilityDialog(MessageBoxBase):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.titleLabel = SubtitleLabel("兼容性", self)
        self.viewLayout.addWidget(self.titleLabel)

        self.borderless_switch = SwitchButton(self)
        self.borderless_switch.setOnText("开")
        self.borderless_switch.setOffText("关")
        self.borderless_switch.setChecked(config_manager.get("launch_borderless", True))
        self.borderless_switch.checkedChanged.connect(self._on_borderless_changed)
        borderless_layout = QHBoxLayout()
        borderless_layout.addWidget(BodyLabel("无边框窗口兼容模式"))
        borderless_layout.addStretch()
        borderless_layout.addWidget(self.borderless_switch)
        self.viewLayout.addLayout(borderless_layout)
        borderless_hint = BodyLabel("通过工具启动游戏时附加 -windowed -noborder，更改后需重启游戏。")
        borderless_hint.setWordWrap(True)
        self.viewLayout.addWidget(borderless_hint)

        self.vulkan_switch = SwitchButton(self)
        self.vulkan_switch.setOnText("开")
        self.vulkan_switch.setOffText("关")
        self.vulkan_switch.setChecked(config_manager.get("launch_use_vulkan", False))
        self.vulkan_switch.checkedChanged.connect(self._on_vulkan_changed)
        vulkan_layout = QHBoxLayout()
        vulkan_layout.addWidget(BodyLabel("Vulkan 兼容启动（需重启）"))
        vulkan_layout.addStretch()
        vulkan_layout.addWidget(self.vulkan_switch)
        self.viewLayout.addLayout(vulkan_layout)
        vulkan_hint = BodyLabel("仅通过工具启动游戏时附加 -vulkan。全屏模式可能遮挡闪光和击杀图标，建议使用全屏窗口化；此开关不保证独占全屏覆盖。")
        vulkan_hint.setWordWrap(True)
        self.viewLayout.addWidget(vulkan_hint)
        self.widget.setMinimumWidth(420)

    def _on_borderless_changed(self, checked):
        self.config_manager.set("launch_borderless", checked)

    def _on_vulkan_changed(self, checked):
        self.config_manager.set("launch_use_vulkan", checked)


class VisualConfigDialog(MessageBoxBase):
    def __init__(self, config_manager, dialog_type, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.dialog_type = dialog_type # 'flash', 'death', 'boss_key'
        self.visual_config = _web_only_targets(config_manager, config_manager.get('visual', {}))
        self._setup_ui()

    def _setup_ui(self):
        if self.dialog_type == 'flash':
            self.titleLabel = SubtitleLabel('闪光替换设置', self)
            self.viewLayout.addWidget(self.titleLabel)

            self.manage_images_btn = PushButton("管理闪光图片集", self)
            self.manage_images_btn.clicked.connect(self._open_flash_manager)
            self.viewLayout.addWidget(self.manage_images_btn)

            self.flash_collection_summary = BodyLabel(self)
            self.flash_collection_summary.setWordWrap(True)
            self.viewLayout.addWidget(self.flash_collection_summary)
            self._refresh_flash_collection_summary()

            background_layout = QHBoxLayout()
            background_layout.addWidget(BodyLabel("半透明图片显示原画面:"))
            self.flash_background_switch = SwitchButton(self)
            self.flash_background_switch.setOnText("开")
            self.flash_background_switch.setOffText("关")
            self.flash_background_switch.setChecked(self.visual_config.get('flash_freeze_background_enabled', True))
            self.flash_background_switch.checkedChanged.connect(self._on_flash_background_changed)
            background_layout.addStretch()
            background_layout.addWidget(self.flash_background_switch)
            self.viewLayout.addLayout(background_layout)
            background_hint = BodyLabel("开启：透明区域显示闪光前的静止画面；关闭：普通透明叠加。")
            background_hint.setWordWrap(True)
            self.viewLayout.addWidget(background_hint)

            capture_layout = QHBoxLayout()
            capture_layout.addWidget(BodyLabel("原画面捕获:"))
            self.capture_combo = ComboBox(self)
            self.capture_combo.addItems(["低占用（6 帧/秒）", "兼容（12 帧/秒，占用较高）"])
            self.capture_combo.setCurrentIndex(1 if self.visual_config.get('flash_capture_mode') == 'compat' else 0)
            self.capture_combo.currentIndexChanged.connect(self._on_capture_mode_changed)
            capture_layout.addWidget(self.capture_combo, 1)
            self.viewLayout.addLayout(capture_layout)
            self.viewLayout.addWidget(BodyLabel("原画面异常时可切换兼容模式。"))

            reduce_layout = QHBoxLayout()
            reduce_layout.addWidget(BodyLabel("闪光弹降噪:"))
            self.flash_audio_switch = SwitchButton(self)
            self.flash_audio_switch.setOnText("开")
            self.flash_audio_switch.setOffText("关")
            self.flash_audio_switch.setChecked(self.visual_config.get('flash_reduce_volume_enabled', False))
            self.flash_audio_switch.checkedChanged.connect(self._on_flash_audio_switch_changed)
            reduce_layout.addStretch()
            reduce_layout.addWidget(self.flash_audio_switch)
            self.viewLayout.addLayout(reduce_layout)

            reduce_slider_layout = QHBoxLayout()
            reduce_slider_layout.addWidget(BodyLabel("闪后保留音量:"))
            self.flash_audio_slider = Slider(Qt.Horizontal, self)
            self.flash_audio_slider.setRange(0, 100)
            self.flash_audio_slider.setValue(self.visual_config.get('flash_reduce_volume_percent', 25))
            self.flash_audio_slider.valueChanged.connect(self._on_flash_audio_percent_changed)
            self.flash_audio_value = BodyLabel(f"{self.flash_audio_slider.value()}%")
            reduce_slider_layout.addWidget(self.flash_audio_slider, 1)
            reduce_slider_layout.addWidget(self.flash_audio_value)
            self.viewLayout.addLayout(reduce_slider_layout)

        elif self.dialog_type == 'death':
            self.titleLabel = SubtitleLabel('自定义死亡画面', self)
            self.viewLayout.addWidget(self.titleLabel)
            self.viewLayout.addWidget(BodyLabel("提示：PNG 图片支持透明/半透明显示。"))

            selection_layout = QHBoxLayout()
            selection_layout.addWidget(BodyLabel("媒体路径:"))

            path_val = self.visual_config.get('death_media_path', '')
            self.path_label = BodyLabel(os.path.basename(path_val) if path_val else "未选择")
            self.path_label.setStyleSheet("color: #666666;")
            selection_layout.addWidget(self.path_label, 1)

            self.select_btn = PushButton("选择文件", self)
            self.select_btn.clicked.connect(self._browse_death_media)
            selection_layout.addWidget(self.select_btn)
            self.viewLayout.addLayout(selection_layout)

            # Scale mode selection
            scale_layout = QHBoxLayout()
            scale_layout.addWidget(BodyLabel("图片缩放模式:"))
            self.death_scale_combo = ComboBox(self)
            self.death_scale_combo.addItems(["拉伸拉满 (忽略比例)", "保持比例拉满 (可能裁剪)", "保持比例完整 (可能显示不全)"])

            scale_val = self.visual_config.get('death_scale_mode', 'stretch')
            if scale_val == 'stretch':
                idx = 0
            elif scale_val == 'keep_aspect_crop':
                idx = 1
            else:
                idx = 2
            self.death_scale_combo.setCurrentIndex(idx)
            self.death_scale_combo.currentIndexChanged.connect(self._on_death_scale_changed)
            scale_layout.addWidget(self.death_scale_combo, 1)
            self.viewLayout.addLayout(scale_layout)

        elif self.dialog_type == 'boss_key':
            self.titleLabel = SubtitleLabel('死后自动打开内容', self)
            self.viewLayout.addWidget(self.titleLabel)

            type_layout = QHBoxLayout()
            type_layout.addWidget(BodyLabel("打开类型:"))
            from qfluentwidgets import SpinBox
            self.target_type_combo = ComboBox(self)
            self.target_type_combo.addItem("网页")
            type_layout.addWidget(self.target_type_combo, 1)
            self.viewLayout.addLayout(type_layout)

            target_layout = QHBoxLayout()
            target_layout.addWidget(BodyLabel("目标内容:"))
            self.target_input = LineEdit(self)
            self.target_input.setPlaceholderText('输入要打开的网页地址')
            default_target = self.visual_config.get('boss_key_target', self.visual_config.get('boss_key_url', 'https://www.douyin.com/?recommend=1&from_nav=1'))
            self.target_input.setText(default_target)
            self.target_input.textChanged.connect(self._on_target_changed)
            target_layout.addWidget(self.target_input, 1)
            self.viewLayout.addLayout(target_layout)

            delay_layout = QHBoxLayout()
            delay_layout.addWidget(BodyLabel("延迟打开(秒):"))
            self.delay_spin = SpinBox(self)
            self.delay_spin.setRange(0, 60)
            self.delay_spin.setValue(self.visual_config.get('boss_key_delay', 0))
            self.delay_spin.valueChanged.connect(self._on_delay_changed)
            delay_layout.addWidget(self.delay_spin, 1)
            self.viewLayout.addLayout(delay_layout)

            action_layout = QHBoxLayout()
            action_layout.addWidget(BodyLabel("新回合动作:"))
            self.action_combo = ComboBox(self)
            self.action_combo.addItems(["无操作 (仅切回游戏)", "关闭浏览器进程 (强制关闭浏览器)", "定向暂停/播放目标媒体"])

            action_val = self.visual_config.get('boss_key_action', 'none')
            if action_val == 'none':
                idx = 0
            elif action_val == 'close':
                idx = 1
            else:
                idx = 2
            self.action_combo.setCurrentIndex(idx)
            self.action_combo.currentIndexChanged.connect(self._on_action_changed)
            action_layout.addWidget(self.action_combo, 1)
            self.viewLayout.addLayout(action_layout)
            guard_hint = BodyLabel("热身阶段、死斗、军备竞赛、回合结束或确认队友全灭时不切屏；数据不足时短暂等待后正常切屏。切回游戏后会继续暂停目标网页的延迟播放。")
            guard_hint.setWordWrap(True)
            self.viewLayout.addWidget(guard_hint)
            extension_hint = BodyLabel('安装扩展，获得更稳定的网页切换和播放/暂停体验。未连接扩展时自动使用系统媒体控制。', self)
            extension_hint.setWordWrap(True)
            self.viewLayout.addWidget(extension_hint)
            self.extension_install_button = PushButton('安装浏览器扩展', self)
            self.extension_install_button.clicked.connect(self._install_browser_extension)
            self.viewLayout.addWidget(self.extension_install_button)
            self.extension_status = BodyLabel(self)
            self.extension_status.setWordWrap(True)
            self.viewLayout.addWidget(self.extension_status)
            bridge = getattr(self.config_manager, 'browser_bridge', None)
            self.extension_install_button.setEnabled(bridge is not None)
            if bridge is not None:
                bridge.changed.connect(self._update_extension_status)
            self._update_extension_status()

        self.widget.setMinimumWidth(400)

    def _update_extension_status(self):
        bridge = getattr(self.config_manager, 'browser_bridge', None)
        self.extension_status.setText(bridge.description() if bridge is not None else '扩展未连接，使用系统媒体控制')

    def _install_browser_extension(self):
        bridge = getattr(self.config_manager, 'browser_bridge', None)
        if bridge is not None:
            bridge.install(self)

    def _on_flash_background_changed(self, checked):
        self.visual_config['flash_freeze_background_enabled'] = checked
        self.config_manager.set('visual', self.visual_config)

    def _on_capture_mode_changed(self, index):
        self.visual_config['flash_capture_mode'] = 'compat' if index == 1 else 'low'
        self.config_manager.set('visual', self.visual_config)

    def _refresh_flash_collection_summary(self):
        visual = self.config_manager.get('visual', {})
        preset = next((p for p in visual.get('flash_presets', [])
                       if p.get('id') == visual.get('flash_preset_id')), None)
        if preset is not None:
            count = sum(bool(image.get('enabled', True)) for image in preset.get('images', []))
            self.flash_collection_summary.setText(f"当前图片集：{preset.get('name', '未命名集')} · {count} 张已启用")
        elif visual.get('flash_path'):
            self.flash_collection_summary.setText('当前使用旧图片配置，打开管理面板即可整理为图片集。')
        else:
            self.flash_collection_summary.setText('在图片集管理中添加或拖入图片，并设置播放与缩放方式。')

    def _open_flash_manager(self):
        from ..flash_image_manager import FlashImageManagerDialog
        handler = getattr(self.window(), 'visual_handler', None)
        def preview(path, scale):
            if handler is None:
                return
            handler.overlay.preview_flash(path, scale)
        dialog = FlashImageManagerDialog(self.config_manager, self.window(), preview if handler else None)
        dialog.exec()
        self.visual_config = self.config_manager.get('visual', {})
        self._refresh_flash_collection_summary()
        if handler:
            if handler.overlay._preview_active:
                handler.overlay.preview_timer.stop()
                handler.overlay._finish_flash_preview()
            handler._update_config(force=True)

    def _browse_death_media(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择媒体文件", "", "媒体文件 (*.png *.jpg *.mp4 *.webm *.avi)")
        if path:
            self.visual_config['death_media_path'] = path
            self.path_label.setText(os.path.basename(path))
            self.config_manager.set('visual', self.visual_config)

    def _on_target_changed(self, text):
        self.visual_config['boss_key_target'] = text
        self.visual_config['boss_key_url'] = text
        self.config_manager.set('visual', self.visual_config)
        bridge = getattr(self.config_manager, 'browser_bridge', None)
        if bridge is not None:
            bridge.configure_url(text)

    def _on_delay_changed(self, value):
        self.visual_config['boss_key_delay'] = value
        self.config_manager.set('visual', self.visual_config)

    def _on_action_changed(self, index):
        if index == 0:
            val = 'none'
        elif index == 1:
            val = 'close'
        else:
            val = 'pause'
        self.visual_config['boss_key_action'] = val
        self.config_manager.set('visual', self.visual_config)

    def _on_flash_audio_switch_changed(self, checked):
        self.visual_config['flash_reduce_volume_enabled'] = checked
        self.config_manager.set('visual', self.visual_config)

    def _on_flash_audio_percent_changed(self, value):
        self.flash_audio_value.setText(f"{value}%")
        self.visual_config['flash_reduce_volume_percent'] = value
        self.config_manager.set('visual', self.visual_config)

    def _on_death_scale_changed(self, index):
        if index == 0:
            val = 'stretch'
        elif index == 1:
            val = 'keep_aspect_crop'
        else:
            val = 'keep_aspect_fit'
        self.visual_config['death_scale_mode'] = val
        self.config_manager.set('visual', self.visual_config)

class KillIconDialog(MessageBoxBase):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.visual_config = self.config_manager.get('visual', {})
        icons = self.visual_config.get('kill_icons_1_5', [])
        icons = icons if isinstance(icons, list) else []
        self.visual_config['kill_icons_1_5'] = [dict(icons[i]) if i < len(icons) and isinstance(icons[i], dict)
                                               else {} for i in range(max(5, min(50, len(icons))))]
        if self.visual_config.get('kill_icon_scheme') != 'builtin' and apply_gif_size_default(self.visual_config):
            self.config_manager.set('visual', self.visual_config)
        self.display_config = effective_kill_settings(self.visual_config)
        self._setup_ui()

    def _setup_ui(self):
        self.titleLabel = SubtitleLabel('配置击杀图标', self)
        self.viewLayout.addWidget(self.titleLabel)
        scheme_layout = QHBoxLayout()
        scheme_layout.addWidget(BodyLabel('当前方案:', self))
        self.scheme_combo = ComboBox(self)
        self.scheme_combo.addItems(['自定义', '内置方案（自动匹配音效）'])
        self.scheme_combo.setCurrentIndex(1 if self.visual_config.get('kill_icon_scheme') == 'builtin' else 0)
        self.scheme_combo.setToolTip('自定义配置单独保留；切换内置方案不会覆盖原有图标和音效。')
        scheme_layout.addWidget(self.scheme_combo, 1)
        self.viewLayout.addLayout(scheme_layout)
        self.binding_btn = PushButton('接入 / 管理 KillConfirm 5.0', self)
        self.binding_btn.clicked.connect(self._open_killconfirm_binding)
        self.viewLayout.addWidget(self.binding_btn)
        auto_layout = QHBoxLayout()
        auto_layout.addWidget(BodyLabel('KillConfirm 启动时自动绑定', self))
        self.auto_bind_switch = SwitchButton(self)
        self.auto_bind_switch.setOnText('开')
        self.auto_bind_switch.setOffText('关')
        self.auto_bind_switch.setChecked(bool(self.config_manager.get('killconfirm_auto_bind', False)))
        self.auto_bind_switch.checkedChanged.connect(self._auto_bind_changed)
        auto_layout.addStretch()
        auto_layout.addWidget(self.auto_bind_switch)
        self.viewLayout.addLayout(auto_layout)

        self.is_advanced = self.display_config.get('kill_icon_is_advanced', False)

        # 基础设置
        self.basic_container = QWidget()
        basic_layout = QVBoxLayout(self.basic_container)
        basic_layout.setContentsMargins(0, 0, 0, 0)

        selection_layout = QHBoxLayout()
        selection_layout.addWidget(BodyLabel("全局图标路径:"))
        path_val = self.display_config.get('kill_icon_path', '')
        self.path_label = BodyLabel(self._path_caption(path_val))
        self.path_label.setToolTip(path_val)
        self.path_label.setStyleSheet("color: #666666;")
        selection_layout.addWidget(self.path_label, 1)

        self.select_btn = PushButton("选择素材", self)
        self.select_btn.clicked.connect(self._browse_basic_image)
        selection_layout.addWidget(self.select_btn)
        self.preview_btn = PushButton("预览", self)
        self.preview_btn.clicked.connect(lambda: self._preview_icon())
        selection_layout.addWidget(self.preview_btn)
        self.builtin_btn = PushButton('选择内置连杀风格', self)
        self.builtin_btn.clicked.connect(lambda: self._choose_builtin_icon())
        selection_layout.addWidget(self.builtin_btn)
        basic_layout.addLayout(selection_layout)

        # 高级设置开关
        adv_switch_layout = QHBoxLayout()
        adv_switch_layout.addWidget(BodyLabel("启用连杀独立配置（可添加至 50 杀）:"))
        self.adv_switch = SwitchButton(self)
        self.adv_switch.setOnText("开")
        self.adv_switch.setOffText("关")
        self.adv_switch.setChecked(self.is_advanced)
        self.adv_switch.checkedChanged.connect(self._on_advanced_toggled)
        adv_switch_layout.addStretch()
        adv_switch_layout.addWidget(self.adv_switch)
        basic_layout.addLayout(adv_switch_layout)

        # 图标宽度设置
        width_layout = QHBoxLayout()
        width_layout.addWidget(BodyLabel("图标宽度:"))
        self.width_slider = Slider(Qt.Horizontal, self)
        self.width_slider.setRange(50, 500)
        self.width_slider.setValue(self.display_config.get('kill_icon_width', 120))

        self.width_value_label = BodyLabel(f"{self.width_slider.value()} px")
        self.width_slider.valueChanged.connect(self._on_width_changed)

        width_layout.addWidget(self.width_slider, 1)
        width_layout.addWidget(self.width_value_label)
        basic_layout.addLayout(width_layout)

        # 图标高度设置
        height_layout = QHBoxLayout()
        height_layout.addWidget(BodyLabel("图标高度:"))
        self.height_slider = Slider(Qt.Horizontal, self)
        self.height_slider.setRange(50, 500)
        self.height_slider.setValue(self.display_config.get('kill_icon_height', 120))

        self.height_value_label = BodyLabel(f"{self.height_slider.value()} px")
        self.height_slider.valueChanged.connect(self._on_height_changed)

        height_layout.addWidget(self.height_slider, 1)
        height_layout.addWidget(self.height_value_label)
        basic_layout.addLayout(height_layout)

        offset_x, offset_y = kill_icon_offsets(self.display_config)
        for axis, label, value, symbols in (('x', '水平位置:', offset_x, ('←', '→')),
                                            ('y', '垂直位置:', offset_y, ('↑', '↓'))):
            row = QHBoxLayout()
            row.addWidget(BodyLabel(label, self))
            spin = SpinBox(self)
            spin.setRange(-8192, 8192)
            spin.setSuffix(' px')
            spin.setValue(value)
            spin.setToolTip('负值向左 / 向上，正值向右 / 向下；仅调整工具箱内置图标。')
            spin.valueChanged.connect(lambda number, coordinate=axis: self._on_position_changed(coordinate, number))
            row.addWidget(spin, 1)
            buttons = []
            for text, step in zip(symbols, (-10, 10)):
                button = PushButton(text, self)
                button.setFixedWidth(36)
                button.clicked.connect(lambda checked=False, control=spin, distance=step:
                                       control.setValue(control.value()+distance))
                row.addWidget(button)
                buttons.append(button)
            if axis == 'x':
                self.x_spin = spin
                self.move_left_btn, self.move_right_btn = buttons
            else:
                self.y_spin = spin
                self.move_up_btn, self.move_down_btn = buttons
            basic_layout.addLayout(row)

        duration_layout = QHBoxLayout()
        duration_layout.addWidget(BodyLabel("GIF 最长播放时间:"))
        self.gif_duration_spin = DoubleSpinBox(self)
        self.gif_duration_spin.setRange(.1, 30)
        self.gif_duration_spin.setDecimals(1)
        self.gif_duration_spin.setSingleStep(.1)
        self.gif_duration_spin.setSuffix(" 秒")
        self.gif_duration_spin.setValue(gif_max_duration_ms(self.display_config)/1000)
        self.gif_duration_spin.valueChanged.connect(self._on_gif_duration_changed)
        duration_layout.addWidget(self.gif_duration_spin, 1)
        basic_layout.addLayout(duration_layout)

        self.viewLayout.addWidget(self.basic_container)

        # 高级设置容器
        self.adv_container = QWidget()
        self.adv_layout = QVBoxLayout(self.adv_container)
        self.adv_layout.setContentsMargins(0, 0, 0, 0)
        self.adv_labels = []
        self._adv_rows = []
        icons_config = self.display_config.get('kill_icons_1_5', [{} for _ in range(5)])
        for i in range(max(5, min(50, len(icons_config)))):
            self._append_icon_row(i, icons_config[i].get('path', '') if i < len(icons_config) else '')
        self.add_kill_slot_btn = PushButton('添加下一杀配置', self)
        self.add_kill_slot_btn.clicked.connect(self._add_kill_slot)
        self.adv_layout.addWidget(self.add_kill_slot_btn)

        self.viewLayout.addWidget(self.adv_container)

        self.viewLayout.addWidget(BodyLabel("GIF 只播放一次，播完或达到上限后立即消失。", self))
        self.preview_label = KillIconLabel(self)
        self.preview_label.hide()
        self.viewLayout.addWidget(self.preview_label, 0, Qt.AlignHCenter)
        self.preview_fade = QPropertyAnimation(self.preview_label, b'mediaOpacity', self)
        self.preview_fade.setDuration(500)
        self.preview_fade.setStartValue(1.0)
        self.preview_fade.setEndValue(0.0)
        self.preview_fade.finished.connect(self._clear_preview)
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.timeout.connect(self.preview_fade.start)
        self.preview_label.failed.connect(self._clear_preview)
        self.preview_label.finished.connect(self._clear_preview)

        self._update_visibility()
        self.scheme_combo.currentIndexChanged.connect(self._scheme_changed)
        self.widget.setMinimumWidth(600)
        self.contents_scroll = fit_dialog_contents(self)

    def _append_icon_row(self, index, path=''):
        row = QWidget(self.adv_container)
        layout = QHBoxLayout(row); layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(BodyLabel(f'{index+1} 杀图标:', row))
        label = BodyLabel(self._path_caption(path), row); label.setToolTip(path)
        layout.addWidget(label, 1)
        choose = PushButton('选择素材', row)
        choose.clicked.connect(lambda checked=False, idx=index: self._browse_adv_image(idx))
        builtin = PushButton('选择软件已有', row)
        builtin.clicked.connect(lambda checked=False, idx=index: self._choose_builtin_icon(idx))
        preview = PushButton('预览', row)
        preview.clicked.connect(lambda checked=False, idx=index: self._preview_icon(idx))
        for button in (choose, builtin, preview): layout.addWidget(button)
        if hasattr(self, 'add_kill_slot_btn'):
            self.adv_layout.insertWidget(self.adv_layout.count()-1, row)
        else:
            self.adv_layout.addWidget(row)
        self.adv_labels.append(label); self._adv_rows.append(row)

    def _add_kill_slot(self):
        active = effective_kill_settings(self.visual_config)
        count = len(active.get('kill_icons_1_5', []))
        if count >= 50:
            return
        if self.visual_config.get('kill_icon_scheme') == 'builtin':
            builtin = self.visual_config.setdefault('kill_icon_builtin', {})
            ids = list(builtin.get('icons_1_5', []))
            ids += [None] * max(0, count-len(ids))
            ids.append(None); builtin['icons_1_5'] = ids
        else:
            self.visual_config.setdefault('kill_icons_1_5', []).append({})
        self.config_manager.set('visual', self.visual_config)
        self._refresh_scheme_controls()

    @staticmethod
    def _path_caption(path):
        name = os.path.basename(path) if path else '未选择'
        return name if len(name) <= 24 else name[:21] + '…'

    def _scheme_changed(self, index):
        if index == 1 and not self.visual_config.get('kill_icon_builtin', {}).get('icon_id'):
            self._choose_builtin_icon()
        else:
            set_scheme(self.config_manager, 'builtin' if index == 1 else 'custom')
        self.visual_config = self.config_manager.get('visual', {})
        self._refresh_scheme_controls()

    def _refresh_scheme_controls(self):
        self.display_config = effective_kill_settings(self.visual_config)
        with QSignalBlocker(self.scheme_combo), QSignalBlocker(self.adv_switch), \
                QSignalBlocker(self.width_slider), QSignalBlocker(self.height_slider), \
                QSignalBlocker(self.x_spin), QSignalBlocker(self.y_spin), QSignalBlocker(self.gif_duration_spin):
            self.scheme_combo.setCurrentIndex(1 if self.visual_config.get('kill_icon_scheme') == 'builtin' else 0)
            self.is_advanced = bool(self.display_config.get('kill_icon_is_advanced', False))
            self.adv_switch.setChecked(self.is_advanced)
            self.width_slider.setValue(self.display_config.get('kill_icon_width', 120))
            self.height_slider.setValue(self.display_config.get('kill_icon_height', 120))
            self.x_spin.setValue(kill_icon_offsets(self.display_config)[0])
            self.y_spin.setValue(kill_icon_offsets(self.display_config)[1])
            self.gif_duration_spin.setValue(gif_max_duration_ms(self.display_config)/1000)
        self.width_value_label.setText(f'{self.width_slider.value()} px')
        self.height_value_label.setText(f'{self.height_slider.value()} px')
        path = self.display_config.get('kill_icon_path', '')
        self.path_label.setText(self.display_config.get('kill_icon_preset_name') or self._path_caption(path)); self.path_label.setToolTip(path)
        icons = self.display_config.get('kill_icons_1_5', [])
        while len(self.adv_labels) < min(50, max(5, len(icons))):
            self._append_icon_row(len(self.adv_labels))
        for index, label in enumerate(self.adv_labels):
            self._adv_rows[index].setVisible(index < max(5, len(icons)))
            path = icons[index].get('path', '') if index < len(icons) else ''
            label.setText(self._path_caption(path)); label.setToolTip(path)
        self._update_visibility()
        self.add_kill_slot_btn.setEnabled(len(icons) < 50)
        self._resize_preview()
        paths = [icon.get('path', '') for icon in icons] if self.is_advanced else [self.display_config.get('kill_icon_path', '')]
        paths = [path for path in paths if str(path).endswith('.killfx')][:1]
        self.preview_label.prewarm_media(paths, QSize(self.width_slider.value(), self.height_slider.value()))

    def _update_visibility(self):
        if self.is_advanced:
            self.adv_container.show()
        else:
            self.adv_container.hide()

    def _open_killconfirm_binding(self):
        dialog = KillConfirmBindingDialog(self.config_manager, self)
        dialog.exec()
        dialog.deleteLater()

    def _auto_bind_changed(self, checked):
        self.config_manager.set('killconfirm_auto_bind', bool(checked))
        bridge = getattr(self.config_manager, 'killconfirm_bridge', None)
        if not checked and bridge is not None:
            bridge.cancel_auto_binding()
        if checked and bridge is not None and bridge._process_running:
            bridge.try_auto_bind()

    def _on_advanced_toggled(self, checked):
        self.is_advanced = checked
        set_kill_option(self.visual_config, 'kill_icon_is_advanced', checked)
        self._set_gif_default_size()
        self._update_visibility()
        self.config_manager.set('visual', self.visual_config)

    def _on_width_changed(self, value):
        self.width_value_label.setText(f"{value} px")
        set_kill_option(self.visual_config, 'kill_icon_width', value)
        set_kill_option(self.visual_config, 'kill_icon_size_customized', True)
        self.config_manager.set('visual', self.visual_config)
        self._resize_preview()

    def _on_gif_duration_changed(self, value):
        set_kill_option(self.visual_config, 'kill_icon_gif_max_seconds', value)
        self.config_manager.set('visual', self.visual_config)

    def _on_height_changed(self, value):
        self.height_value_label.setText(f"{value} px")
        set_kill_option(self.visual_config, 'kill_icon_height', value)
        set_kill_option(self.visual_config, 'kill_icon_size_customized', True)
        self.config_manager.set('visual', self.visual_config)
        self._resize_preview()

    def _on_position_changed(self, axis, value):
        set_kill_option(self.visual_config, 'kill_icon_offset_' + axis, value)
        self.config_manager.set('visual', self.visual_config)

    def _browse_basic_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择击杀图标", "", "媒体文件 (*.png *.jpg *.jpeg *.bmp *.gif *.mp4 *.webm)")
        if path:
            self._apply_icon(path)

    def _browse_adv_image(self, index):
        path, _ = QFileDialog.getOpenFileName(self, f"选择 {index+1} 杀图标", "", "媒体文件 (*.png *.jpg *.jpeg *.bmp *.gif *.mp4 *.webm)")
        if path:
            self._apply_icon(path, index)

    def _choose_builtin_icon(self, index=None):
        dialog = BuiltinMediaDialog('icon', self)
        if dialog.exec():
            select_builtin_icon(self.config_manager, dialog.selected_entry, index)
            self.visual_config = self.config_manager.get('visual', {})
            self._refresh_scheme_controls()
        dialog.deleteLater()

    def _apply_icon(self, path, index=None):
        self.visual_config['kill_icon_scheme'] = 'custom'
        if index is None:
            self.visual_config['kill_icon_path'] = path
            self.path_label.setText(os.path.basename(path))
        else:
            icons = self.visual_config.get('kill_icons_1_5', [{} for _ in range(5)])
            icons = [dict(item) if isinstance(item, dict) else {} for item in icons]
            icons += [{} for _ in range(max(0, index+1-len(icons)))]
            icons[index]['path'] = path
            self.visual_config['kill_icon_is_advanced'] = True
            self.visual_config['kill_icons_1_5'] = icons
            self.adv_labels[index].setText(os.path.basename(path))
        self._set_gif_default_size(path)
        self.config_manager.set('visual', self.visual_config)
        self._refresh_scheme_controls()

    def _set_gif_default_size(self, path=None):
        if self.visual_config.get('kill_icon_scheme') == 'builtin':
            return
        if apply_gif_size_default(self.visual_config, path):
            with QSignalBlocker(self.width_slider), QSignalBlocker(self.height_slider):
                self.width_slider.setValue(320)
                self.height_slider.setValue(320)
            self.width_value_label.setText('320 px')
            self.height_value_label.setText('320 px')
            self._resize_preview()

    def _resize_preview(self):
        if hasattr(self, 'preview_label'):
            size = QSize(self.width_slider.value(), self.height_slider.value())
            self.preview_label.setFixedSize(size.scaled(QSize(240, 160), Qt.KeepAspectRatio))

    def _preview_icon(self, index=None):
        self._clear_preview()
        visual = effective_kill_settings(self.visual_config)
        path = (visual.get('kill_icon_path', '') if index is None
                else visual['kill_icons_1_5'][index].get('path', ''))
        self._resize_preview()
        generation = self._preview_generation
        def attempt(number=0):
            if not isValid(self) or generation != self._preview_generation:
                return
            if not self.preview_label.set_media(path, gif_max_duration_ms(visual)):
                if str(path).endswith('.killfx') and number < 12:
                    QTimer.singleShot(100, lambda: attempt(number+1))
                else:
                    InfoBar.warning('无法预览', '素材尚未准备好或无法读取；视频请在游戏内查看。', parent=self)
                return
            self.preview_label.mediaOpacity = 1.0
            self.preview_label.show()
            if self.preview_label.movie() is None:
                self.preview_timer.start(3000)
        attempt()

    def _clear_preview(self):
        self._preview_generation = getattr(self, '_preview_generation', 0)+1
        self.preview_timer.stop()
        self.preview_fade.stop()
        self.preview_label.hide()
        self.preview_label.clear_media()

    def hideEvent(self, event):
        if hasattr(self, 'preview_timer'):
            self._clear_preview()
        super().hideEvent(event)

class VisualPage(ScrollArea):
    def __init__(self, config_manager, parent=None):
        super().__init__(parent=parent)
        self.config_manager = config_manager
        self.parent_window = parent

        self.view = QWidget(self)
        self.view.setObjectName("view")
        self.layout = QVBoxLayout(self.view)
        self.layout.setContentsMargins(20, 20, 20, 20)
        self.layout.setSpacing(15)
        self.layout.setAlignment(Qt.AlignTop)

        self.setWidget(self.view)
        self.setWidgetResizable(True)
        self.setObjectName("visualPage")
        self.setStyleSheet("QScrollArea {background: transparent; border: none;} #view {background: transparent;}")

        self._init_config()
        self._setup_ui()

    def _init_config(self):
        self.visual_config = _web_only_targets(self.config_manager, self.config_manager.get('visual', {
            'visual_master_enabled': True,
            'flash_enabled': False,
            'flash_path': '',
            'flash_scale_mode': 'stretch',
            'flash_freeze_background_enabled': True,
            'flash_reduce_volume_enabled': False,
            'flash_reduce_volume_percent': 25,
            'death_media_enabled': False,
            'death_media_path': '',
            'death_scale_mode': 'stretch',
            'boss_key_enabled': False,
            'boss_key_target_type': 'url',
            'boss_key_target': 'https://www.douyin.com/?recommend=1&from_nav=1',
            'boss_key_url': 'https://www.douyin.com/?recommend=1&from_nav=1',
            'boss_key_delay': 0,
            'boss_key_action': 'none',
            'kill_icon_enabled': False,
            'kill_icon_is_advanced': False,
            'kill_icon_width': 120,
            'kill_icon_height': 120,
            'kill_icon_bottom': 100,
            'kill_icon_path': '',
            'kill_icons_1_5': [{} for _ in range(5)]
        }))

    def _update_ui_from_config(self):
        self._init_config()
        self.flash_card.switch_btn.blockSignals(True)
        self.flash_card.switch_btn.setChecked(self.visual_config.get('flash_enabled', False))
        self.flash_card.switch_btn.blockSignals(False)

        self.kill_icon_card.switch_btn.blockSignals(True)
        self.kill_icon_card.switch_btn.setChecked(self.visual_config.get('kill_icon_enabled', False))
        self.kill_icon_card.switch_btn.blockSignals(False)

        self.death_card.switch_btn.blockSignals(True)
        self.death_card.switch_btn.setChecked(self.visual_config.get('death_media_enabled', False))
        self.death_card.switch_btn.blockSignals(False)

        self.boss_key_card.switch_btn.blockSignals(True)
        self.boss_key_card.switch_btn.setChecked(self.visual_config.get('boss_key_enabled', False))
        self.boss_key_card.switch_btn.blockSignals(False)

    def _save_config(self):
        self.config_manager.set('visual', self.visual_config)

    def _setup_ui(self):
        self.practical_group = SettingCardGroup("实用功能", self.view)

        # 1. 闪光弹设置
        self.flash_card = VisualSettingCard(
            icon=FIF.PHOTO,
            title="自定义闪光效果",
            content="当被闪白时，在屏幕上叠加自定义图片",
            parent=self.practical_group,
            preview_text="预览闪光"
        )
        self.flash_card.switch_btn.setChecked(self.visual_config.get('flash_enabled', False))
        self.flash_card.switch_btn.checkedChanged.connect(self._on_flash_switch_changed)
        self.flash_card.setting_btn.clicked.connect(lambda: self._open_settings('flash'))
        self.flash_card.preview_btn.clicked.connect(self._preview_flash)
        self.practical_group.addSettingCard(self.flash_card)

        # 2. 击杀图标设置
        self.kill_icon_card = VisualSettingCard(
            icon=FIF.GAME,
            title="击杀图标显示",
            content="显示自定义或内置击杀效果，支持四向位置调整和最多 50 档连杀配置",
            parent=self.practical_group
        )
        self.kill_icon_card.switch_btn.setChecked(self.visual_config.get('kill_icon_enabled', False))
        self.kill_icon_card.switch_btn.checkedChanged.connect(self._on_kill_icon_switch_changed)
        self.kill_icon_card.setting_btn.clicked.connect(lambda: self._open_settings('kill_icon'))
        self.practical_group.addSettingCard(self.kill_icon_card)

        self.compatibility_card = PushSettingCard(
            text="设置",
            icon=FIF.GAME,
            title="兼容性",
            content="配置无边框窗口模式与 Vulkan 全屏支持",
            parent=self.practical_group)
        self.compatibility_card.clicked.connect(self._open_compatibility_settings)
        self.practical_group.addSettingCard(self.compatibility_card)

        self.layout.addWidget(self.practical_group)

        self.flash_status_label = BodyLabel(self.view)
        self.flash_status_label.setWordWrap(True)
        self.layout.addWidget(self.flash_status_label)
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self._refresh_flash_status)
        self.status_timer.start(500)
        self._refresh_flash_status()

        self.entertainment_group = SettingCardGroup("娱乐功能", self.view)

        # 3. 死亡画面设置
        self.death_card = VisualSettingCard(
            icon=FIF.VIDEO,
            title="自定义死亡画面",
            content="死亡时在屏幕上播放指定的图片或视频",
            parent=self.entertainment_group
        )
        self.death_card.switch_btn.setChecked(self.visual_config.get('death_media_enabled', False))
        self.death_card.switch_btn.checkedChanged.connect(self._on_death_switch_changed)
        self.death_card.setting_btn.clicked.connect(lambda: self._open_settings('death'))
        self.entertainment_group.addSettingCard(self.death_card)

        # 4. 死亡一键切屏 (老板键)
        self.boss_key_card = VisualSettingCard(
            icon=FIF.HIDE,
            title="死亡一键切屏",
            content="死亡后自动最小化游戏并打开指定网页，新回合开始时自动切回",
            parent=self.entertainment_group
        )
        self.boss_key_card.switch_btn.setChecked(self.visual_config.get('boss_key_enabled', False))
        self.boss_key_card.switch_btn.checkedChanged.connect(self._on_boss_key_switch_changed)
        self.boss_key_card.setting_btn.clicked.connect(lambda: self._open_settings('boss_key'))
        self.entertainment_group.addSettingCard(self.boss_key_card)

        self.layout.addWidget(self.entertainment_group)

    def _open_settings(self, type):
        if type == 'kill_icon':
            dialog = KillIconDialog(self.config_manager, self)
        else:
            dialog = VisualConfigDialog(self.config_manager, type, self)
        dialog.exec()
        self._update_ui_from_config()

    def _open_compatibility_settings(self):
        CompatibilityDialog(self.config_manager, self).exec()

    def _refresh_flash_status(self):
        handler = getattr(self.parent_window, 'visual_handler', None)
        if handler:
            self.flash_status_label.setText(handler.flash_status())

    def _preview_flash(self):
        handler = getattr(self.parent_window, 'visual_handler', None)
        if not handler:
            return
        handler._update_config(force=True)
        if not handler.overlay.preview_flash():
            InfoBar.warning("无法预览", "请先在闪光设置中选择可读取的图片或图片文件夹。", parent=self)

    def _on_flash_switch_changed(self, is_checked):
        self.visual_config['flash_enabled'] = is_checked
        self._save_config()
        if hasattr(self.parent_window, 'update_home_status'):
            self.parent_window.update_home_status()

    def _on_kill_icon_switch_changed(self, is_checked):
        self.visual_config['kill_icon_enabled'] = is_checked
        self._save_config()
        if hasattr(self.parent_window, 'update_home_status'):
            self.parent_window.update_home_status()

    def _on_death_switch_changed(self, is_checked):
        self.visual_config['death_media_enabled'] = is_checked
        self._save_config()
        if hasattr(self.parent_window, 'update_home_status'):
            self.parent_window.update_home_status()

    def _on_boss_key_switch_changed(self, is_checked):
        self.visual_config['boss_key_enabled'] = is_checked
        self._save_config()
        if hasattr(self.parent_window, 'update_home_status'):
            self.parent_window.update_home_status()
