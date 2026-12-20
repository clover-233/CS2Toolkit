from PySide6.QtWidgets import QWidget, QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QFileDialog, QDialogButtonBox, QGroupBox, QGridLayout, QCompleter
from PySide6.QtCore import Qt
from qfluentwidgets import (
    TitleLabel, SubtitleLabel, BodyLabel, LineEdit, ComboBox, 
    PushButton, Slider, MessageBox, CheckBox, EditableComboBox, MessageBoxBase, DoubleSpinBox,
    ToolButton, FluentIcon, CaptionLabel, StrongBodyLabel
)
import os
from .components import REALTIME_EVENT_ITEMS, REALTIME_EVENT_MAPPING, RETIRED_REALTIME_EVENTS, FIXED_EVENT_TARGETS
from ..logic.sound_player import SoundPlayer, clip_seconds
from ..logic.kill_feedback import kill_master_volume
from .builtin_media_dialog import BuiltinMediaDialog
from .dialog_scrolling import fit_dialog_contents



class ResultClip(QWidget):
    def __init__(self, title, preview, parent):
        super().__init__(parent)
        self.path = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(StrongBodyLabel(title))
        files = QHBoxLayout()
        self.file = LineEdit()
        self.file.setReadOnly(True)
        self.file.setPlaceholderText('未设置')
        files.addWidget(self.file, 1)
        browse = PushButton('浏览')
        browse.clicked.connect(self._browse)
        builtin = PushButton('选择软件已有')
        builtin.clicked.connect(self._builtin)
        self.clear = ToolButton(FluentIcon.DELETE)
        self.clear.setToolTip('清除音效')
        self.clear.clicked.connect(lambda: self.set_path(''))
        self.listen = ToolButton(FluentIcon.PLAY)
        self.listen.setToolTip('按设置时长试听')
        self.listen.clicked.connect(lambda: preview(self))
        for control in (browse, builtin, self.listen, self.clear):
            files.addWidget(control)
        layout.addLayout(files)
        options = QHBoxLayout()
        self.volume = Slider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(50)
        level = BodyLabel('50%')
        level.setFixedWidth(44)
        self.volume.valueChanged.connect(lambda value: level.setText(f'{value}%'))
        self.duration = DoubleSpinBox()
        self.duration.setRange(0, 3600)
        self.duration.setDecimals(2)
        self.duration.setSingleStep(.1)
        self.duration.setSuffix(' 秒')
        self.duration.setMinimumWidth(140)
        options.addWidget(BodyLabel('音量'))
        options.addWidget(self.volume, 1)
        options.addWidget(level)
        options.addWidget(BodyLabel('最长播放'))
        options.addWidget(self.duration)
        layout.addLayout(options)
        self.set_path('')

    def set_path(self, path):
        self.path = path or ''
        self.file.setText(os.path.basename(self.path))
        self.file.setToolTip(self.path)
        self.listen.setEnabled(bool(self.path))
        self.clear.setEnabled(bool(self.path))

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择音效', '', '音效文件 (*.mp3 *.wav)')
        if path:
            self.set_path(path)

    def _builtin(self):
        dialog = BuiltinMediaDialog('audio', self.window())
        if dialog.exec():
            self.set_path(dialog.selected_path)
        dialog.deleteLater()

    def load(self, config, prefix):
        self.set_path(config.get(prefix + 'sound'))
        self.volume.setValue(config.get(prefix + 'volume', 50))
        self.duration.setValue(clip_seconds(config.get(prefix + 'duration')))

    def save(self, prefix):
        return {prefix + 'sound': self.path, prefix + 'volume': self.volume.value(),
                prefix + 'duration': self.duration.value()}


class AddEventDialog(MessageBoxBase):
    # 添加GSI事件的对话框
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sound_path = ""
        self.preview_player = SoundPlayer()
        self.finished.connect(lambda *_: self.preview_player.stop_channel('preview'))

        # Remove the TitleLabel we previously added since we use MessageBoxBase's title now
        self.titleLabel = SubtitleLabel('添加新的事件', self)
        self.viewLayout.addWidget(self.titleLabel)

        self._setup_ui()
        self.widget.setMinimumWidth(600)
        self.contents_scroll = fit_dialog_contents(self)
        
        # Override the button texts from MessageBoxBase
        self.yesButton.setText('确定')
        self.cancelButton.setText('取消')
        
    def _setup_ui(self):
        # 表单布局
        form_layout = QFormLayout()
        form_layout.setSpacing(10)
        
        # 事件类型选择
        self.event_type_combo = ComboBox()
        # 分类添加事件类型
        self.event_type_combo.addItems(REALTIME_EVENT_ITEMS)
        self.event_type_combo.currentIndexChanged.connect(self._on_event_type_changed)
        form_layout.addRow(BodyLabel("事件类型:"), self.event_type_combo)
        
        # 武器名称输入
        self.weapon_name_input = EditableComboBox()
        self.weapon_name_input.setPlaceholderText("选择或输入武器名称")
        
        # 武器名称中文映射
        weapon_names_cn = [
            "所有枪械",
            "AK-47", "M4A4", "M4A1-S消音版", "AWP",
            "沙漠之鹰", "R8 左轮", "格洛克18", "USP消音版", "P250",
            "Five-SeveN", "Tec-9", "CZ75-Auto", "P2000",
            "双持贝瑞塔", "P90", "PP-Bizon", "MAC-10",
            "MP7", "MP9", "MP5-SD", "UMP-45", "XM1014",
            "短管霰弹枪", "新星", "MAG-7", "内格夫",
            "M249", "加利尔AR", "法玛斯", "SG 553",
            "AUG", "SCAR-20", "G3SG1", "SSG 08",
            "电击枪 (Zeus x27)", "默认刀", "T方默认刀", "刺刀", "海豹短刀", "折叠刀",
            "穿肠刀", "爪子刀", "M9刺刀", "猎杀者匕首", "弯刀",
            "鲍伊猎刀", "蝴蝶刀", "暗影双匕", "系绳匕首", "求生匕首",
            "熊刀", "折刀", "流浪者匕首", "短剑", "锯齿爪刀",
            "骷髅匕首", "廓尔喀刀"
        ]
        
        # 对应的英文武器名称（用于配置保存）
        weapon_names_en = [
            "all_weapons",
            "weapon_ak47", "weapon_m4a1", "weapon_m4a1_silencer", "weapon_awp",
            "weapon_deagle", "weapon_revolver", "weapon_glock", "weapon_usp_silencer", "weapon_p250",
            "weapon_fiveseven", "weapon_tec9", "weapon_cz75a", "weapon_p2000",
            "weapon_elite", "weapon_p90", "weapon_bizon", "weapon_mac10",
            "weapon_mp7", "weapon_mp9", "weapon_mp5sd", "weapon_ump45", "weapon_xm1014",
            "weapon_sawedoff", "weapon_nova", "weapon_mag7", "weapon_negev",
            "weapon_m249", "weapon_galilar", "weapon_famas", "weapon_sg556",
            "weapon_aug", "weapon_scar20", "weapon_g3sg1", "weapon_ssg08",
            "weapon_taser", "weapon_knife", "weapon_knife_t", "weapon_bayonet", "weapon_knife_css", "weapon_knife_flip",
            "weapon_knife_gut", "weapon_knife_karambit", "weapon_knife_m9_bayonet", "weapon_knife_huntsman", "weapon_knife_falchion",
            "weapon_knife_survival_bowie", "weapon_knife_butterfly", "weapon_knife_push", "weapon_knife_cord", "weapon_knife_tactical",
            "weapon_knife_ursus", "weapon_knife_gypsy_jackknife", "weapon_knife_nomad", "weapon_knife_stiletto", "weapon_knife_widowmaker",
            "weapon_knife_skeleton", "weapon_knife_kukri"
        ]
        
        self.grenade_names_cn = [
            "所有道具", "闪光弹", "烟雾弹", "高爆手雷", "燃烧弹/燃烧瓶", "诱饵弹"
        ]
        self.grenade_names_en = [
            "all_grenades", "weapon_flashbang", "weapon_smokegrenade", "weapon_hegrenade", "weapon_molotov", "weapon_decoy"
        ]
        
        # 创建中英文映射字典
        self.weapon_cn_to_en = dict(zip(weapon_names_cn, weapon_names_en))
        self.weapon_en_to_cn = dict(zip(weapon_names_en, weapon_names_cn))
        self.weapon_cn_to_en.update(dict(zip(self.grenade_names_cn, self.grenade_names_en)))
        self.weapon_en_to_cn.update(dict(zip(self.grenade_names_en, self.grenade_names_cn)))
        
        # 保留原有的列表以供切换
        self.weapon_names_cn_list = weapon_names_cn
        
        self.weapon_name_input.addItems(weapon_names_cn)
        
        # 添加搜索/自动补全功能
        self.completer = QCompleter(weapon_names_cn, self)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.weapon_name_input.setCompleter(self.completer)
        
        self.weapon_name_label = BodyLabel("武器名称:")
        form_layout.addRow(self.weapon_name_label, self.weapon_name_input)
        
        # 连杀配置选项 (仅在击杀事件时显示)
        self.advanced_checkbox = CheckBox("启用连杀音效配置（可添加至 50 杀）")
        self.advanced_checkbox.stateChanged.connect(self._on_advanced_changed)
        self.advanced_checkbox.hide()
        form_layout.addRow(self.advanced_checkbox)
        
        # 基础音效配置容器
        self.basic_container = QWidget()
        basic_layout = QFormLayout(self.basic_container)
        basic_layout.setContentsMargins(0, 0, 0, 0)
        
        # 音效文件选择
        sound_layout = QHBoxLayout()
        self.sound_path_input = LineEdit()
        self.sound_path_input.setPlaceholderText("选择音效文件")
        self.sound_path_input.setReadOnly(True)
        self.browse_sound_btn = PushButton("浏览")
        self.browse_sound_btn.clicked.connect(self._browse_sound_file)
        sound_layout.addWidget(self.sound_path_input)
        sound_layout.addWidget(self.browse_sound_btn)
        self.builtin_sound_btn = PushButton('选择软件已有', self)
        self.builtin_sound_btn.clicked.connect(lambda: self._choose_builtin_sound())
        sound_layout.addWidget(self.builtin_sound_btn)
        basic_layout.addRow(BodyLabel("音效文件:"), sound_layout)
        
        # 音量控制
        volume_layout = QHBoxLayout()
        self.volume_slider = Slider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(50)
        self.volume_slider.setFixedWidth(200)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        self.volume_label = BodyLabel("50%")
        self.volume_label.setFixedWidth(40)
        volume_layout.addWidget(self.volume_slider)
        volume_layout.addWidget(self.volume_label)
        volume_layout.addStretch()
        basic_layout.addRow(BodyLabel("音量:"), volume_layout)
        
        form_layout.addRow(self.basic_container)

        self.result_container = QWidget()
        results = QVBoxLayout(self.result_container)
        results.setContentsMargins(0, 0, 0, 0)
        results.setSpacing(14)
        self.kill_clip = ResultClip('击杀', self._preview_result, self.result_container)
        self.miss_clip = ResultClip('未击杀（包括命中但未击杀）', self._preview_result, self.result_container)
        results.addWidget(self.kill_clip)
        results.addWidget(self.miss_clip)
        hint = CaptionLabel('0 秒表示播放完整音效。可只设置一项。\n'
                            'AWP 击杀时同时播放全局连杀音效。连续击杀不会重播正在播放的 AWP 专属音效。\n'
                            '开火后约 0.45 秒内未收到击杀记录，就播放未击杀音效。')
        hint.setWordWrap(True)
        results.addWidget(hint)
        form_layout.addRow(self.result_container)
        
        # 连杀配置容器
        self.advanced_container = QWidget()
        self.advanced_layout = QFormLayout(self.advanced_container)
        self.advanced_layout.setContentsMargins(0, 0, 0, 0)
        master_row = QHBoxLayout()
        self.master_slider = Slider(Qt.Horizontal)
        self.master_slider.setRange(0, 100)
        self.master_slider.setValue(100)
        self.master_slider.setToolTip('按比例调整全部连杀音效，保留每一杀的音量设置')
        master_label = BodyLabel('100%')
        master_label.setFixedWidth(40)
        self.master_slider.valueChanged.connect(lambda value: master_label.setText(f'{value}%'))
        master_row.addWidget(self.master_slider, 1)
        master_row.addWidget(master_label)
        self.advanced_layout.addRow(BodyLabel('总音量:'), master_row)
        self.advanced_inputs = []
        for i in range(1, 6):
            self._append_sound_row()
        self.add_kill_slot_btn = PushButton('添加下一杀配置', self)
        self.add_kill_slot_btn.clicked.connect(self._add_sound_slot)
        self.advanced_layout.addRow(self.add_kill_slot_btn)
            
        self.advanced_container.hide()
        form_layout.addRow(self.advanced_container)
        
        self.viewLayout.addLayout(form_layout)
        self.viewLayout.addSpacing(20)
        
        # 移除QDialogButtonBox，因为MessageBoxBase已经有了
        # 验证按钮事件
        self.yesButton.clicked.disconnect()  # disconnect default
        self.yesButton.clicked.connect(self._validate_and_accept)
        
        # 初始化状态
        self.event_type_combo.setCurrentIndex(1)  # 默认选择"全局击杀"
        self._on_event_type_changed(1)
        
    def _preview_result(self, clip):
        if not os.path.isfile(clip.path):
            MessageBox('无法试听', '音效文件不存在，请重新选择。', self).exec()
            return
        self.preview_player.play_sound(clip.path, clip.volume.value(), channel='preview',
                                       duration=clip.duration.value())

    def _append_sound_row(self):
        index = len(self.advanced_inputs)
        row = QWidget(self.advanced_container)
        layout = QHBoxLayout(row); layout.setContentsMargins(0, 0, 0, 0)
        path_input = LineEdit(row); path_input.setReadOnly(True)
        path_input.setPlaceholderText(f'选择 {index+1} 杀音效')
        browse = PushButton('浏览', row)
        browse.clicked.connect(lambda checked=False, idx=index: self._browse_advanced_sound(idx))
        builtin = PushButton('选择软件已有', row)
        builtin.clicked.connect(lambda checked=False, idx=index: self._choose_builtin_sound(idx))
        volume = Slider(Qt.Horizontal, row); volume.setRange(0, 100); volume.setValue(50); volume.setFixedWidth(100)
        label = BodyLabel('50%', row); label.setFixedWidth(35)
        volume.valueChanged.connect(lambda value, target=label: target.setText(f'{value}%'))
        layout.addWidget(path_input, 1)
        for widget in (browse, builtin, volume, label): layout.addWidget(widget)
        if hasattr(self, 'add_kill_slot_btn'):
            self.advanced_layout.insertRow(self.advanced_layout.rowCount()-1, BodyLabel(f'{index+1} 杀:', row), row)
        else:
            self.advanced_layout.addRow(BodyLabel(f'{index+1} 杀:', row), row)
        self.advanced_inputs.append({'path_input': path_input, 'vol_slider': volume, 'path': ''})

    def _add_sound_slot(self):
        if len(self.advanced_inputs) < 50:
            self._append_sound_row()
        self.add_kill_slot_btn.setEnabled(len(self.advanced_inputs) < 50)

    def _on_advanced_changed(self, state):
        # 修正: qfluentwidgets.CheckBox 的 stateChanged 发出的 state 可能是 2 (Qt.CheckState.Checked) 或布尔值
        # 考虑到兼容性，我们可以直接检查 isChecked() 状态
        is_checked = self.advanced_checkbox.isChecked()
        if is_checked:
            self.basic_container.hide()
            self.advanced_container.show()
        else:
            self.basic_container.show()
            self.advanced_container.hide()
            
    def _browse_advanced_sound(self, idx):
        path, _ = QFileDialog.getOpenFileName(self, f"选择 {idx+1}杀 音效文件", "", "音效文件 (*.mp3 *.wav)")
        if path:
            self.advanced_inputs[idx]["path"] = path
            self.advanced_inputs[idx]["path_input"].setText(os.path.basename(path))
            self.advanced_inputs[idx]["path_input"].setToolTip(path)
            
    def _on_event_type_changed(self, index):
        # 当事件类型改变时调用
        # 防止选择分类标题
        if index in [0, 2]:  # 分类标题索引
            # 如果选择了分类标题，跳转到下一个有效选项
            if index == 0:  # 全局音效分类
                # 阻止信号触发，避免递归调用
                self.event_type_combo.blockSignals(True)
                self.event_type_combo.setCurrentIndex(1)  # 跳转到"全局击杀"
                self.event_type_combo.blockSignals(False)
                # 手动调用更新逻辑
                index = 1
            elif index == 2:  # 其他音效分类
                # 阻止信号触发，避免递归调用
                self.event_type_combo.blockSignals(True)
                self.event_type_combo.setCurrentIndex(3)  # 跳转到"切换到"
                self.event_type_combo.blockSignals(False)
                # 手动调用更新逻辑
                index = 3
        


        # 根据事件类型更新UI状态
        self._update_ui_state_for_event_type(index)
    
    def _update_ui_state_for_event_type(self, index):
        # 根据事件类型索引更新UI控件状态
        # 只有击杀类事件显示连杀配置选项
        if REALTIME_EVENT_MAPPING.get(index) in ('kill','weapon_kill','headshot'):
            self.advanced_checkbox.show()
        else:
            self.advanced_checkbox.hide()
            self.advanced_checkbox.setChecked(False)
            
        event = REALTIME_EVENT_MAPPING.get(index)
        self.result_container.setVisible(event == 'awp_result')
        self.basic_container.setVisible(event != 'awp_result' and not self.advanced_checkbox.isChecked())
        if event in FIXED_EVENT_TARGETS:
            self.weapon_name_input.setCurrentText("全局事件")
            self.weapon_name_label.hide()
            self.weapon_name_input.hide()
            self.browse_sound_btn.setEnabled(True)
            self.sound_path_input.setEnabled(True)
        elif index == 6: # 道具投出
            self.weapon_name_label.setText("道具名称:")
            self.weapon_name_label.show()
            self.weapon_name_input.show()
            self.weapon_name_input.setEnabled(True)
            
            # 切换为道具列表
            current_text = self.weapon_name_input.currentText()
            self.weapon_name_input.clear()
            self.weapon_name_input.addItems(self.grenade_names_cn)
            if current_text in self.grenade_names_cn:
                self.weapon_name_input.setCurrentText(current_text)
            
            from PySide6.QtCore import QStringListModel
            model = QStringListModel(self.grenade_names_cn)
            self.completer.setModel(model)
        else:  # 其他事件：使用武器击杀、切换到、换弹
            self.weapon_name_label.setText("武器名称:")
            self.weapon_name_label.show()
            self.weapon_name_input.show()
            self.weapon_name_input.setEnabled(True)
            
            # 切换为武器列表
            current_text = self.weapon_name_input.currentText()
            self.weapon_name_input.clear()
            self.weapon_name_input.addItems(self.weapon_names_cn_list)
            if current_text in self.weapon_names_cn_list:
                self.weapon_name_input.setCurrentText(current_text)
            elif current_text == "全局事件" or current_text in self.grenade_names_cn:
                self.weapon_name_input.setCurrentText("")
                
            from PySide6.QtCore import QStringListModel
            model = QStringListModel(self.weapon_names_cn_list)
            self.completer.setModel(model)
    
    def _on_volume_changed(self, value):
        # 当音量滑块值改变时更新显示
        self.volume_label.setText(f"{value}%")
        self.volume_slider.setToolTip(f"音量: {value}%")
    

    
    def _browse_sound_file(self):
        # 浏览音效文件
        path, _ = QFileDialog.getOpenFileName(self, "选择音效文件", "", "音效文件 (*.mp3 *.wav)")
        if path:
            self.sound_path = path
            self.sound_path_input.setText(os.path.basename(path))
            self.sound_path_input.setToolTip(path)

    def _choose_builtin_sound(self, index=None):
        dialog = BuiltinMediaDialog('audio', self)
        if dialog.exec():
            path = dialog.selected_path
            if index is None:
                self.sound_path = path
                self.sound_path_input.setText(os.path.basename(path))
                self.sound_path_input.setToolTip(path)
            else:
                self.advanced_inputs[index]['path'] = path
                self.advanced_inputs[index]['path_input'].setText(os.path.basename(path))
                self.advanced_inputs[index]['path_input'].setToolTip(path)
        dialog.deleteLater()
    
    def _validate_and_accept(self):
        # 验证输入并接受对话框
        if REALTIME_EVENT_MAPPING.get(self.event_type_combo.currentIndex()) == 'awp_result':
            paths = [clip.path for clip in (self.kill_clip, self.miss_clip) if clip.path]
            if not paths or not all(os.path.isfile(path) for path in paths):
                MessageBox('请检查音效', '至少选择一项音效，并确保所选文件存在。', self).exec()
                return
            self.accept()
            return
        # 验证武器名称
        weapon_name = self.weapon_name_input.currentText().strip()
        if not weapon_name:
            MessageBox("错误", "请输入武器名称", self).exec()
            return
        
        is_advanced = self.advanced_checkbox.isChecked()
        
        if is_advanced:
            # 验证连杀音效文件（至少选择一个）
            has_any_sound = False
            for idx, item in enumerate(self.advanced_inputs):
                if item["path"]:
                    has_any_sound = True
                    if not os.path.exists(item["path"]):
                        MessageBox("错误", f"{idx+1}杀音效文件不存在", self).exec()
                        return
            if not has_any_sound:
                MessageBox("错误", "请至少为连杀配置选择一个音效文件", self).exec()
                return
        else:
            # 验证基础音效文件
            if not self.sound_path:
                MessageBox("错误", "请选择音效文件", self).exec()
                return
            
            if not os.path.exists(self.sound_path):
                MessageBox("错误", "音效文件不存在", self).exec()
                return
        
        self.accept()
    
    def get_config(self):
        # 获取配置信息
        weapon_name_cn = self.weapon_name_input.currentText().strip()
        # 将中文武器名称转换为英文（用于配置保存）
        weapon_name = self.weapon_cn_to_en.get(weapon_name_cn, weapon_name_cn)
        event_index = self.event_type_combo.currentIndex()
        
        # 使用索引映射，与components.py保持一致
        event_mapping = REALTIME_EVENT_MAPPING
        event_type = event_mapping.get(event_index, "active")
        
        # 为全局事件设置正确的武器名称
        weapon_name = FIXED_EVENT_TARGETS.get(event_type, weapon_name)
        
        # 为事件生成名称
        if event_index == 1:
            name = "全局击杀音效"
        elif event_type=='headshot':
            name='爆头击杀音效'
        elif event_type == 'player_death':
            name = '玩家死亡音效'
        elif event_type == 'awp_result':
            name = 'AWP 开火判定'
        else:
            name = f"{weapon_name}_{event_type}"
        
        config = {
            "name": name,
            "weapon": weapon_name,
            "event": event_type,
            "volume": self.volume_slider.value(),
            "enabled": True,
            "sound": self.sound_path,
            "is_advanced": self.advanced_checkbox.isChecked()
        }
        
        if event_type == 'awp_result':
            config.update(self.kill_clip.save(''))
            config.update(self.miss_clip.save('miss_'))
        if config["is_advanced"]:
            config["master_volume"] = self.master_slider.value()
            sounds_1_5 = []
            for item in self.advanced_inputs:
                sounds_1_5.append({
                    "path": item["path"],
                    "volume": item["vol_slider"].value()
                })
            config["sounds_1_5"] = sounds_1_5
        
        return config
    
    def set_config(self, config):
        if config.get('event') in RETIRED_REALTIME_EVENTS:
            raise ValueError('该实时音效事件已移除')
        # 设置配置信息
        event_type = config.get("event", "active")
        event_index_mapping = {event: index for index, event in REALTIME_EVENT_MAPPING.items()}
        event_index = event_index_mapping.get(event_type, 3)
        self.event_type_combo.setCurrentIndex(event_index)
        if event_type == 'awp_result':
            self.kill_clip.load(config, '')
            self.miss_clip.load(config, 'miss_')
            self._update_ui_state_for_event_type(event_index)
            return
        
        # 设置音量
        volume = config.get("volume", 100)
        self.volume_slider.setValue(volume)
        
        # 设置音效文件路径
        sound_path = config.get("sound", "")
        if sound_path:
            self.sound_path = sound_path
            self.sound_path_input.setText(os.path.basename(sound_path))
        
        # 更新UI状态
        self._update_ui_state_for_event_type(event_index)
        # 先按事件切换武器/道具列表，再恢复选择，避免编辑时变成“所有道具”。
        weapon_name = config.get("weapon", "")
        if weapon_name:
            weapon_name_cn = self.weapon_en_to_cn.get(weapon_name, weapon_name)
            index = self.weapon_name_input.findText(weapon_name_cn)
            if index >= 0:
                self.weapon_name_input.setCurrentIndex(index)
            else:
                self.weapon_name_input.setCurrentText(weapon_name_cn)
        
        # 设置连杀配置
        is_advanced = config.get("is_advanced", False)
        self.master_slider.setValue(kill_master_volume(config))
        self.advanced_checkbox.setChecked(is_advanced)
        if is_advanced:
            sounds_1_5 = config.get("sounds_1_5", [])
            while len(self.advanced_inputs) < min(50, len(sounds_1_5)):
                self._append_sound_row()
            self.add_kill_slot_btn.setEnabled(len(self.advanced_inputs) < 50)
            for idx, sound_cfg in enumerate(sounds_1_5):
                if idx < len(self.advanced_inputs):
                    path = sound_cfg.get("path", "")
                    vol = sound_cfg.get("volume", 50)
                    self.advanced_inputs[idx]["path"] = path
                    if path:
                        self.advanced_inputs[idx]["path_input"].setText(os.path.basename(path))
                    self.advanced_inputs[idx]["vol_slider"].setValue(vol)
            
            # 手动触发UI切换，因为setChecked在未改变状态时可能不触发信号
            self.basic_container.hide()
            self.advanced_container.show()
        else:
            self.basic_container.show()
            self.advanced_container.hide()
