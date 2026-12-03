"""Pet page container: switches between the classic GO pet and the 3D pet.

Both pet types stay available side by side, but only one can be enabled so the
two never draw over each other.  The classic GO pet page keeps all of its
existing settings; the 3D page adds a renderer-backed pet whose animations come
from a ``.glb`` model.
"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QInputDialog, QMessageBox,
                               QStackedWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, ComboBox, PushButton,
                            SegmentedWidget, SettingCard, SettingCardGroup,
                            SimpleCardWidget, Slider, SubtitleLabel, SwitchButton,
                            SwitchSettingCard, FluentIcon as FIF, InfoBar, ScrollArea)

from app.logic.pet3d import profile_io, profiles
from app.logic.pet3d_manager import CONFIG_KEY as PET3D_KEY, DEFAULT_CONFIG as PET3D_DEFAULTS

PET_TYPE_KEY = 'pet_type'

# 与参考实现（ba-cafe-lite）一致：无 / 轮廓模式（屏幕空间后处理）/ 线条模式（几何外壳）
OUTLINE_MODES = [
    (0, '无'),
    (1, '轮廓模式'),
    (2, '线条模式'),
]

# 配置档按钮的最小宽度：要容得下三个汉字（「重命名」）
PROFILE_BUTTON_MIN_WIDTH = 76


class _ButtonRowCard(SimpleCardWidget):
    """标题 + 说明在上，按钮独占一整行。

    默认窗口只有 750px 宽，按钮如果和说明文字挤在同一行，空间不够时会被压到
    互相重叠；让按钮单独占一行就不会再有这个问题。
    """

    def __init__(self, title: str, hint: str = '', parent=None):
        super().__init__(parent)
        self.setObjectName('buttonRowCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        self.title_label = BodyLabel(title, self)
        layout.addWidget(self.title_label)

        self.hint_label = None
        if hint:
            self.hint_label = CaptionLabel(hint, self)
            self.hint_label.setWordWrap(True)
            layout.addWidget(self.hint_label)

        self.button_row = QHBoxLayout()
        self.button_row.setSpacing(6)
        self.button_row.addStretch(1)      # 按钮整体靠右
        layout.addLayout(self.button_row)

    def add_button(self, button) -> None:
        self.button_row.addWidget(button)


class _ComboSettingCard(SettingCard):
    """A SettingCard with a combo box on the right."""

    def __init__(self, icon, title, content, texts, parent=None):
        super().__init__(icon, title, content, parent)
        self.comboBox = ComboBox(self)
        self.comboBox.addItems(texts)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)


class PetPage(QWidget):
    """Hosts the GO pet page and the 3D pet settings behind a two-way switch."""

    def __init__(self, config_manager, parent_window=None, go_pet_page=None, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.parent_window = parent_window
        self.go_page = go_pet_page
        self.pet3d_widget = None

        self.setObjectName('petPage')
        self._build_ui()
        self.reload_from_config()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 0)
        layout.setSpacing(12)

        self.segment = SegmentedWidget(self)
        self.segment.addItem('go', '原版 GO 桌宠')
        self.segment.addItem('pet3d', '3D 桌宠')
        self.segment.setFixedWidth(320)
        layout.addWidget(self.segment)

        self.stack = QStackedWidget(self)
        layout.addWidget(self.stack, 1)

        # --- classic GO pet ------------------------------------------------
        if self.go_page is not None:
            self.stack.addWidget(self.go_page)
        else:
            placeholder = BodyLabel('GO 桌宠页面不可用', self)
            placeholder.setAlignment(Qt.AlignCenter)
            self.stack.addWidget(placeholder)

        # --- 3D pet --------------------------------------------------------
        self.stack.addWidget(self._build_pet3d_view())

        self.segment.setCurrentItem('go')
        self.segment.currentItemChanged.connect(self._on_section_changed)

    def _build_pet3d_view(self) -> QWidget:
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            'QScrollArea {background: transparent; border: none;}'
            ' #pet3dView {background: transparent;}')

        view = QWidget(scroll)
        view.setObjectName('pet3dView')
        layout = QVBoxLayout(view)
        layout.setContentsMargins(20, 16, 20, 24)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignTop)

        # 页头：先说明这块是干什么的，避免一进页面就是一排卡片
        header = QVBoxLayout()
        header.setSpacing(2)
        self.pet3d_title = SubtitleLabel('3D 桌宠', view)
        header.addWidget(self.pet3d_title)
        self.pet3d_hint = CaptionLabel(
            '读取 models 目录下的 .glb 模型，按 GSI 事件与快捷键播放动作，'
            '透明叠加在游戏之上。设置按配置档分别保存。'
            '游戏内显示请使用全屏窗口化，暂不支持独占全屏。', view)
        self.pet3d_hint.setWordWrap(True)
        header.addWidget(self.pet3d_hint)
        layout.addLayout(header)

        # --- 配置档：每个档独立保存模型 + 动作 + 按键绑定 ---
        self.profile_group = SettingCardGroup('配置档', view)

        self.profile_card = _ComboSettingCard(
            FIF.FOLDER,
            '当前配置',
            '切换配置会同时切换模型与动作设置',
            [],
            self.profile_group)
        self.profile_card.comboBox.setMinimumWidth(150)
        self.profile_card.comboBox.currentIndexChanged.connect(self._on_profile_selected)
        self.profile_group.addSettingCard(self.profile_card)
        layout.addWidget(self.profile_group)

        # 按钮单独一张卡片、独占一行：默认窗口窄，挤在说明文字同一行会重叠
        self.profile_actions_card = _ButtonRowCard(
            '配置档操作',
            '新建 / 重命名 / 删除，导入导出会把模型一起打包',
            view)
        self.new_profile_btn = PushButton('新建')
        self.new_profile_btn.clicked.connect(self._on_new_profile)
        self.rename_profile_btn = PushButton('重命名')
        self.rename_profile_btn.clicked.connect(self._on_rename_profile)
        self.delete_profile_btn = PushButton('删除')
        self.delete_profile_btn.clicked.connect(self._on_delete_profile)
        self.export_profile_btn = PushButton('导出')
        self.export_profile_btn.setToolTip('把配置和模型一起打包成 zip')
        self.export_profile_btn.clicked.connect(self._on_export_profile)
        self.import_profile_btn = PushButton('导入')
        self.import_profile_btn.setToolTip('从 zip 导入配置，模型文件会一并还原')
        self.import_profile_btn.clicked.connect(self._on_import_profile)
        for button in (self.new_profile_btn, self.rename_profile_btn,
                       self.delete_profile_btn, self.export_profile_btn,
                       self.import_profile_btn):
            button.setMinimumWidth(PROFILE_BUTTON_MIN_WIDTH)
            self.profile_actions_card.add_button(button)
        layout.addWidget(self.profile_actions_card)

        group = SettingCardGroup('基础设置', view)
        self.enable_card = SwitchSettingCard(
            icon=FIF.ROBOT,
            title='启用 3D 桌宠',
            content='在屏幕上显示由 .glb 模型驱动的 3D 桌宠（与 GO 桌宠互斥）',
            configItem=None,
            parent=group)
        self.enable_card.switchButton.checkedChanged.connect(self._on_pet3d_enabled)
        group.addSettingCard(self.enable_card)

        self.global_display_card = SwitchSettingCard(
            icon=FIF.GLOBE, title='全局显示桌宠',
            content='开启后在桌面、其他应用和游戏内持续显示；关闭后仅在 CS2 前台显示',
            configItem=None, parent=group)
        self.global_display_card.switchButton.checkedChanged.connect(self._on_global_display_changed)
        group.addSettingCard(self.global_display_card)

        self.edit_card = SettingCard(
            FIF.EDIT,
            '调节模式',
            '开启后可以直接在屏幕上拖动 3D 桌宠位置',
            group)
        self.edit_switch = SwitchButton('关', self.edit_card)
        self.edit_switch.setOnText('开')
        self.edit_switch.setOffText('关')
        self.edit_switch.checkedChanged.connect(self._on_edit_mode_changed)
        self.edit_card.hBoxLayout.addWidget(self.edit_switch, 0, Qt.AlignRight)
        self.edit_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(self.edit_card)
        layout.addWidget(group)

        # --- 画面：线条与过渡（与「基础设置」分开，避免一屏堆满卡片） ---
        picture_group = SettingCardGroup('画面', view)
        group = picture_group

        self.outline_card = _ComboSettingCard(
            FIF.BRUSH,
            '角色线条',
            '轮廓模式在画面外围描边，线条模式沿模型轮廓描边',
            [label for _, label in OUTLINE_MODES],
            group)
        self.outline_card.comboBox.currentIndexChanged.connect(self._on_outline_mode_changed)
        group.addSettingCard(self.outline_card)

        self.outline_width_card = SettingCard(
            FIF.ZOOM,
            '线条粗细',
            '10% - 300%，模式为“无”时不起作用',
            group)
        width_row = QHBoxLayout()
        self.outline_slider = Slider(Qt.Horizontal, self.outline_width_card)
        self.outline_slider.setRange(10, 300)
        self.outline_slider.setValue(100)
        self.outline_label = BodyLabel('100%')
        self.outline_slider.valueChanged.connect(self._on_outline_width_changed)
        width_row.addWidget(self.outline_slider, 1)
        width_row.addWidget(self.outline_label)
        self.outline_width_card.hBoxLayout.addLayout(width_row)
        self.outline_width_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(self.outline_width_card)

        self.transition_card = SettingCard(
            FIF.SYNC,
            '动作过渡',
            '切换动作时的交叉淡化时长，0 为立即切换',
            group)
        transition_row = QHBoxLayout()
        self.transition_slider = Slider(Qt.Horizontal, self.transition_card)
        self.transition_slider.setRange(0, 600)
        self.transition_slider.setValue(220)
        self.transition_label = BodyLabel('220 ms')
        self.transition_slider.valueChanged.connect(self._on_transition_changed)
        transition_row.addWidget(self.transition_slider, 1)
        transition_row.addWidget(self.transition_label)
        self.transition_card.hBoxLayout.addLayout(transition_row)
        self.transition_card.hBoxLayout.addSpacing(16)
        group.addSettingCard(self.transition_card)

        layout.addWidget(group)

        widget = self._make_pet3d_widget(view)
        if widget is not None:
            layout.addWidget(widget)
        else:
            hint = BodyLabel('3D 桌宠设置组件加载失败，请检查安装是否完整', view)
            hint.setWordWrap(True)
            layout.addWidget(hint)

        # 说明文字默认不折行，长句子会把卡片最小宽度顶到窗口之外，于是整页出现
        # 横向滚动条。这里统一允许换行，并显式留出两行高度、把卡片高度一并提高，
        # 否则 SettingCard 按单行高度排版，换行后两行文字会叠在一起。
        for card in view.findChildren(SettingCard):
            content = getattr(card, 'contentLabel', None)
            if content is None:
                continue
            content.setWordWrap(True)
            line_height = max(content.fontMetrics().height(), 12)
            content.setFixedHeight(line_height * 2)
            card.setFixedHeight(90)

        scroll.setWidget(view)
        return scroll

    def _make_pet3d_widget(self, parent):
        try:
            from app.ui.pet3d_setting_widget import Pet3DSettingWidget
        except Exception as exc:
            import traceback
            traceback.print_exc()
            print('[pet3d] 无法导入设置控件：%s' % exc, flush=True)
            return None

        try:
            # 外层页面自己滚动，控件不再套一层 ScrollArea
            widget = Pet3DSettingWidget(self.config_manager, parent, embedded=True)
        except TypeError:
            try:
                widget = Pet3DSettingWidget(self.config_manager, parent)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                print('[pet3d] 构建设置控件失败：%s' % exc, flush=True)
                return None
        except Exception as exc:
            # 构造失败过去会被静默吞掉，界面只表现为“控件不见了”，很难排查
            import traceback
            traceback.print_exc()
            print('[pet3d] 构建设置控件失败：%s' % exc, flush=True)
            return None

        self.pet3d_widget = widget
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            widget.configChanged.connect(self._on_widget_config_changed)
            widget.previewRequested.connect(self._on_preview_requested)
            widget.modelChanged.connect(self._on_model_changed)
        return widget

    # ------------------------------------------------------------------ events
    def _on_section_changed(self, route_key: str):
        self.stack.setCurrentIndex(0 if route_key == 'go' else 1)
        self.config_manager.set(PET_TYPE_KEY, route_key)

    def _on_edit_mode_changed(self, enabled: bool):
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is None:
            return
        manager.set_edit_mode(bool(enabled))
        if not enabled:
            # Manager saves the dragged geometry before restoring normal visibility.
            self._sync_active_profile()
            if self.pet3d_widget is not None:
                self.pet3d_widget.reload_from_config()

    def _on_global_display_changed(self, enabled):
        config = self._pet3d_config()
        config['show_globally'] = bool(enabled)
        self.config_manager.set(PET3D_KEY, config)
        self._refresh_pet3d_manager()

    def _on_outline_mode_changed(self, index: int):
        if not (0 <= index < len(OUTLINE_MODES)):
            return
        config = self._pet3d_config()
        config['outline_mode'] = OUTLINE_MODES[index][0]
        self.config_manager.set(PET3D_KEY, config)
        self._sync_outline_controls()
        self._refresh_pet3d_manager()

    def _on_outline_width_changed(self, value: int):
        self.outline_label.setText('%d%%' % value)
        config = self._pet3d_config()
        config['outline_width'] = float(value)
        self.config_manager.set(PET3D_KEY, config)
        self._refresh_pet3d_manager()

    def _on_transition_changed(self, value: int):
        self.transition_label.setText('%d ms' % value)
        config = self._pet3d_config()
        config['transition_ms'] = int(value)
        self.config_manager.set(PET3D_KEY, config)
        self._refresh_pet3d_manager()

    def _refresh_pet3d_manager(self):
        # 扁平设置就是当前配置档的工作副本，刷新管理器前先把改动收回去
        self._sync_active_profile()
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            manager.refresh_config()

    def _on_widget_config_changed(self):
        self._sync_active_profile()
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            manager.refresh_config()

    def _on_preview_requested(self, animation: str):
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is None:
            return
        if animation:
            manager.preview(animation)
        else:
            manager.stop_preview()

    def _sync_outline_controls(self):
        config = self._pet3d_config()
        try:
            mode = int(config.get('outline_mode', 2))
        except (TypeError, ValueError):
            mode = 2
        index = next((i for i, (value, _) in enumerate(OUTLINE_MODES) if value == mode), 2)
        combo = self.outline_card.comboBox
        combo.blockSignals(True)
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

        try:
            width = int(round(float(config.get('outline_width', 100.0))))
        except (TypeError, ValueError):
            width = 100
        width = max(10, min(width, 300))
        self.outline_slider.blockSignals(True)
        self.outline_slider.setValue(width)
        self.outline_slider.blockSignals(False)
        self.outline_label.setText('%d%%' % width)
        # 与参考实现一致：线条粗细只在有描边时可调
        self.outline_width_card.setEnabled(mode != 0)

        try:
            transition = int(round(float(config.get('transition_ms', 220))))
        except (TypeError, ValueError):
            transition = 220
        transition = max(0, min(transition, 600))
        self.transition_slider.blockSignals(True)
        self.transition_slider.setValue(transition)
        self.transition_slider.blockSignals(False)
        self.transition_label.setText('%d ms' % transition)

    def _on_model_changed(self, _model: str):
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            manager.stop_preview()

    def _on_pet3d_enabled(self, enabled: bool):
        config = self._pet3d_config()
        config['enabled'] = bool(enabled)
        self.config_manager.set(PET3D_KEY, config)

        if enabled:
            # 只有一种桌宠能同时显示
            self._disable_go_pet()

        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            manager.set_enabled(bool(enabled))
        if not enabled:
            self.edit_switch.blockSignals(True)
            self.edit_switch.setChecked(False)
            self.edit_switch.blockSignals(False)

        if enabled and self.pet3d_widget is not None:
            # 管理器会自动补选待机动作并写回配置；让控件重读一次保持一致，
            # 否则控件里的旧快照下次保存时又会把待机清空。
            try:
                self.pet3d_widget.reload_from_config()
            except Exception:
                pass

    def _disable_go_pet(self):
        go_config = dict(self.config_manager.get('go_pet', {}))
        if not go_config.get('enabled'):
            return
        go_config['enabled'] = False
        self.config_manager.set('go_pet', go_config)

        if self.go_page is not None:
            switch = getattr(getattr(self.go_page, 'enable_card', None), 'switchButton', None)
            if switch is not None:
                switch.blockSignals(True)
                switch.setChecked(False)
                switch.blockSignals(False)
            self.go_page.pet_config['enabled'] = False

        manager = getattr(self.parent_window, 'go_pet_manager', None)
        if manager is not None:
            manager.set_enabled(False)

    def _on_go_pet_enabled(self, enabled: bool):
        if not enabled:
            return
        config = self._pet3d_config()
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if (not config.get('enabled') and not getattr(manager, '_previewing', False)
                and not getattr(manager, '_editing', False)):
            return
        config['enabled'] = False
        self.config_manager.set(PET3D_KEY, config)
        switch = getattr(self.enable_card, 'switchButton', None)
        if switch is not None:
            switch.blockSignals(True)
            switch.setChecked(False)
            switch.blockSignals(False)
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is not None:
            manager.set_enabled(False)
        self.edit_switch.blockSignals(True)
        self.edit_switch.setChecked(False)
        self.edit_switch.blockSignals(False)

    # ------------------------------------------------------------------ config
    def _pet3d_config(self) -> dict:
        stored = self.config_manager.get(PET3D_KEY, {})
        config = dict(PET3D_DEFAULTS)
        if isinstance(stored, dict):
            config.update(stored)
        return config

    def _pet3d_stored(self) -> dict:
        """The stored dict itself: profile helpers mutate it in place."""
        stored = self.config_manager.get(PET3D_KEY, {})
        if not isinstance(stored, dict):
            stored = {}
            self.config_manager.set(PET3D_KEY, stored)
        return stored

    def _sync_active_profile(self):
        """把扁平的当前设置收回它所属的配置档。"""
        try:
            stored = self._pet3d_stored()
            profiles.sync_active(stored)
            self.config_manager.set(PET3D_KEY, stored)
        except Exception:
            pass

    def _reload_profiles(self):
        stored = self._pet3d_stored()
        items = profiles.profiles(stored)
        current = profiles.active_id(stored)

        combo = self.profile_card.comboBox
        combo.blockSignals(True)
        combo.clear()
        for item in items:
            combo.addItem(str(item.get('name') or '未命名'), userData=item.get('id'))
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

        self.delete_profile_btn.setEnabled(len(items) > 1)

    def _activate_profile(self, profile_id: str):
        stored = self._pet3d_stored()
        if not profiles.activate(stored, profile_id):
            return
        self.config_manager.set(PET3D_KEY, stored)

        if self.pet3d_widget is not None:
            try:
                self.pet3d_widget.reload_from_config()
            except Exception:
                pass
        try:
            self._sync_outline_controls()
        except Exception:
            pass
        self._refresh_pet3d_manager()

    def _on_profile_selected(self, index: int):
        if index < 0:
            return
        profile_id = self.profile_card.comboBox.itemData(index)
        if profile_id:
            self._activate_profile(str(profile_id))

    def _on_new_profile(self):
        name, ok = QInputDialog.getText(self, '新建配置', '配置名称：')
        if not ok:
            return
        stored = self._pet3d_stored()
        # 先把当前编辑收回到旧档，再新建，避免丢改动
        profiles.sync_active(stored)
        profile = profiles.add(stored, (name or '').strip() or '新配置')
        self.config_manager.set(PET3D_KEY, stored)
        self._reload_profiles()
        self._activate_profile(profile['id'])

    def _on_rename_profile(self):
        stored = self._pet3d_stored()
        current = profiles.find(stored, profiles.active_id(stored))
        if current is None:
            return
        name, ok = QInputDialog.getText(self, '重命名配置', '配置名称：',
                                        text=str(current.get('name') or ''))
        if not ok or not (name or '').strip():
            return
        profiles.rename(stored, current['id'], name)
        self.config_manager.set(PET3D_KEY, stored)
        self._reload_profiles()

    def _on_delete_profile(self):
        stored = self._pet3d_stored()
        current = profiles.find(stored, profiles.active_id(stored))
        if current is None:
            return
        answer = QMessageBox.question(
            self, '删除配置',
            '确定删除配置「%s」吗？模型文件不会被删除。' % (current.get('name') or '未命名'))
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not profiles.remove(stored, current['id']):
            InfoBar.warning('无法删除', '至少要保留一个配置', parent=self)
            return
        self.config_manager.set(PET3D_KEY, stored)
        self._reload_profiles()
        self._activate_profile(profiles.active_id(stored))

    def _on_export_profile(self):
        stored = self._pet3d_stored()
        profiles.sync_active(stored)
        profile = profiles.find(stored, profiles.active_id(stored))
        if profile is None:
            return
        model_name = str(profile.get('model') or '')
        if not model_name:
            InfoBar.warning('无法导出', '这个配置还没有选择模型', parent=self)
            return

        suggested = '%s.zip' % (profile.get('name') or 'pet3d-profile')
        path, _ = QFileDialog.getSaveFileName(self, '导出配置（含模型）',
                                              suggested, '压缩包 (*.zip)')
        if not path:
            return
        try:
            profile_io.export_profile(path, stored, profile)
        except profile_io.ProfileArchiveError as exc:
            InfoBar.error('导出失败', str(exc), parent=self)
            return
        InfoBar.success('导出成功', '配置与模型已打包', parent=self)

    def _on_import_profile(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入配置', '', '压缩包 (*.zip)')
        if not path:
            return
        stored = self._pet3d_stored()
        profiles.sync_active(stored)
        try:
            profile = profile_io.import_profile(path, stored)
        except profile_io.ProfileArchiveError as exc:
            InfoBar.error('导入失败', str(exc), parent=self)
            return

        self.config_manager.set(PET3D_KEY, stored)
        self._reload_profiles()
        self._activate_profile(profile['id'])
        InfoBar.success('导入成功', '已切换到「%s」' % (profile.get('name') or ''), parent=self)

    def reload_from_config(self):
        pet_type = self.config_manager.get(PET_TYPE_KEY, 'go')
        if pet_type not in ('go', 'pet3d'):
            pet_type = 'go'
        self.segment.setCurrentItem(pet_type)
        self.stack.setCurrentIndex(0 if pet_type == 'go' else 1)

        config = self._pet3d_config()
        self.global_display_card.switchButton.blockSignals(True)
        self.global_display_card.switchButton.setChecked(bool(config.get('show_globally')))
        self.global_display_card.switchButton.blockSignals(False)
        switch = getattr(self.enable_card, 'switchButton', None)
        if switch is not None:
            switch.blockSignals(True)
            switch.setChecked(bool(config.get('enabled')))
            switch.blockSignals(False)

        try:
            self._sync_outline_controls()
        except Exception:
            pass

        try:
            self._reload_profiles()
        except Exception:
            pass

        if self.pet3d_widget is not None:
            try:
                self.pet3d_widget.reload_from_config()
            except Exception:
                pass

        if self.go_page is not None:
            switch = getattr(getattr(self.go_page, 'enable_card', None), 'switchButton', None)
            if switch is not None and not getattr(self, '_go_hooked', False):
                switch.checkedChanged.connect(self._on_go_pet_enabled)
                self._go_hooked = True

        # 启动或导入配置后以配置为准同步一次管理器；延后到事件循环空闲，
        # 避免在建界面时同步加载模型（约 1 秒）拖慢启动。
        if getattr(self.parent_window, 'pet3d_manager', None) is not None:
            QTimer.singleShot(0, self._sync_pet3d_from_config)

    def _sync_pet3d_from_config(self):
        manager = getattr(self.parent_window, 'pet3d_manager', None)
        if manager is None:
            return
        try:
            manager.apply_external_config()
        except Exception:
            pass
        if self.pet3d_widget is not None:
            try:
                self.pet3d_widget.reload_from_config()
            except Exception:
                pass
