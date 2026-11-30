from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QMenu
from PySide6.QtCore import Qt
from qfluentwidgets import (SubtitleLabel, TitleLabel, BodyLabel, LineEdit, PushButton, 
                           ListWidget, PrimaryPushButton, SimpleCardWidget, Slider, CaptionLabel)
from ..styles import UIStyles


class FontPage(QWidget):
    def __init__(self, parent):
        super().__init__()
        self.parent = parent
        self._setup_ui()
    
    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 10, 20, 20)
        layout.setSpacing(15)

        layout.addWidget(TitleLabel("游戏字体替换"))
        layout.addSpacing(10)

        # 字体文件选择 (Card)
        file_card = SimpleCardWidget(self)
        UIStyles.apply_styles(file_card)
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(20, 20, 20, 20)
        file_layout.setSpacing(10)

        file_layout.addWidget(SubtitleLabel("选择字体文件 (TTF / OTF / TTC)"))
        self.font_entry = LineEdit()
        self.font_entry.setPlaceholderText("选择 TTF、OTF 或 TTC 字体文件")
        self.browse_font_btn = PushButton("选择字体文件")
        font_file_layout = QHBoxLayout()
        font_file_layout.addWidget(self.font_entry)
        font_file_layout.addWidget(self.browse_font_btn)
        file_layout.addLayout(font_file_layout)

        self.font_name_label = BodyLabel("字体名称: 未选择")
        self.font_name_label.setStyleSheet("color: #666666;")
        self.font_filename_label = BodyLabel("文件名: 未选择")
        self.font_filename_label.setStyleSheet("color: #666666;")
        file_layout.addWidget(self.font_name_label)
        file_layout.addWidget(self.font_filename_label)

        scale_row = QHBoxLayout()
        scale_row.addWidget(BodyLabel('字体大小缩放'))
        self.scale_slider = Slider(Qt.Horizontal, self)
        self.scale_slider.setRange(50, 150)
        self.scale_slider.setValue(round(self.parent.config_manager.get('font_ui_scale', 1.0) * 100))
        self.scale_value_label = CaptionLabel(f'{self.scale_slider.value()/100:.2f}×', self)
        self.scale_slider.valueChanged.connect(lambda v: self.scale_value_label.setText(f'{v/100:.2f}×'))
        scale_row.addWidget(self.scale_slider, 1)
        scale_row.addWidget(self.scale_value_label)
        file_layout.addLayout(scale_row)

        self.execute_font_btn = PrimaryPushButton("替换字体")
        file_layout.addWidget(self.execute_font_btn)
        layout.addWidget(file_card)

        # 字体预设 (Card)
        preset_card = SimpleCardWidget(self)
        UIStyles.apply_styles(preset_card)
        preset_layout = QVBoxLayout(preset_card)
        preset_layout.setContentsMargins(20, 20, 20, 20)
        preset_layout.setSpacing(10)

        preset_layout.addWidget(SubtitleLabel("字体预设"))
        self.font_preset_list = ListWidget()
        self.font_preset_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.font_preset_list.customContextMenuRequested.connect(self.show_font_preset_context_menu)
        preset_layout.addWidget(self.font_preset_list)
        
        self.save_font_preset_btn = PushButton("保存当前字体为预设")
        preset_layout.addWidget(self.save_font_preset_btn)
        layout.addWidget(preset_card)

        self._connect_signals()
    
    def _connect_signals(self):
        self.browse_font_btn.clicked.connect(self.parent.browse_font_file)
        self.execute_font_btn.clicked.connect(self.parent.execute_font_replace)
        self.save_font_preset_btn.clicked.connect(self.parent.save_font_preset)
        self.font_preset_list.itemDoubleClicked.connect(self.parent.apply_font_preset_from_item)
    
    def show_font_preset_context_menu(self, pos):
        item = self.font_preset_list.itemAt(pos)
        if not item:
            return
        
        index = self.font_preset_list.row(item)
        preset = self.parent.config_manager.get_presets('font')[index]
        
        menu = QMenu(self)
        open_folder_action = menu.addAction("打开文件位置")
        open_folder_action.triggered.connect(lambda: self.parent.open_preset_folder(preset["font_path"]))
        
        delete_action = menu.addAction("删除预设")
        delete_action.triggered.connect(lambda: self.parent.delete_font_preset_confirm(index))
        
        menu.exec(self.font_preset_list.mapToGlobal(pos))
