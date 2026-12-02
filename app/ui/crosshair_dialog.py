"""Crosshair image collections with a single explicit selection, never a playlist."""
import copy
import hashlib
import shutil
import uuid
from pathlib import Path
from PySide6.QtCore import Qt,QSize
from PySide6.QtGui import QIcon,QPixmap
from PySide6.QtWidgets import QHBoxLayout,QFileDialog,QListWidgetItem,QInputDialog,QAbstractItemView
from qfluentwidgets import MessageBoxBase,SubtitleLabel,BodyLabel,PushButton,ComboBox,SpinBox,SwitchButton,InfoBar
from .flash_image_manager import FlashImageList,local_drop_paths
from .dialog_scrolling import fit_dialog_contents
from .custom_crosshair import CrosshairPreview
from ..logic.custom_crosshair import EXTENSIONS,load_crosshair,number

class CrosshairDialog(MessageBoxBase):
    def __init__(self,config_manager,parent):
        super().__init__(parent);self.setAcceptDrops(True);self.manager=config_manager
        self.visual=copy.deepcopy(config_manager.get('visual',{}))
        self.collections=copy.deepcopy(self.visual.get('crosshair_collections',[])) or [
            {'id':uuid.uuid4().hex,'name':'默认集','images':[],'selected':''}]
        self.collection_id=self.visual.get('crosshair_collection_id',self.collections[0]['id'])
        if not any(c['id']==self.collection_id for c in self.collections):self.collection_id=self.collections[0]['id']
        self.preview=CrosshairPreview(parent.window())
        self.destroyed.connect(self.preview.deleteLater)
        self.viewLayout.addWidget(SubtitleLabel('自定义准心 · 图片集与位置',self))
        row=QHBoxLayout();row.addWidget(BodyLabel('当前图片集:',self));self.collection_combo=ComboBox(self)
        row.addWidget(self.collection_combo,1)
        for label,callback in (('新建',self._add_collection),('删除图片集',self._delete_collection)):
            button=PushButton(label,self);button.clicked.connect(callback);row.addWidget(button)
        self.viewLayout.addLayout(row)
        self.images=FlashImageList(self);self.images.setMinimumHeight(150);self.images.setIconSize(QSize(48,48))
        self.images.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.images.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.images.setAcceptDrops(True)
        self.viewLayout.addWidget(self.images)
        row=QHBoxLayout()
        for label,callback in (('添加图片',self._browse),('移除选中',self._remove),('设置分类',self._category)):
            button=PushButton(label,self);button.clicked.connect(callback);row.addWidget(button)
        self.viewLayout.addLayout(row)
        self.path_label=BodyLabel(self);self.path_label.setWordWrap(True);self.viewLayout.addWidget(self.path_label)
        self.controls={}
        for key,label,default,low,high in (
            ('crosshair_size','准心大小:',64,4,512),('crosshair_x','水平位置:',0,-8192,8192),
            ('crosshair_y','垂直位置:',0,-8192,8192),('crosshair_opacity','不透明度:',100,0,100)):
            row=QHBoxLayout();row.addWidget(BodyLabel(label,self));spin=SpinBox(self)
            spin.setRange(low,high);spin.setSuffix(' %' if key=='crosshair_opacity' else ' px')
            spin.setValue(number(self.visual.get(key),default,low,high))
            row.addWidget(spin,1);self.controls[key]=spin;spin.valueChanged.connect(self._preview)
            self.viewLayout.addLayout(row)
        row=QHBoxLayout();row.addWidget(BodyLabel('实时位置预览:',self));self.preview_switch=SwitchButton(self)
        self.preview_switch.setChecked(True);self.preview_switch.checkedChanged.connect(self._preview)
        row.addWidget(self.preview_switch);reset=PushButton('恢复居中',self);reset.clicked.connect(self._center);row.addWidget(reset)
        self.viewLayout.addLayout(row)
        hint=BodyLabel('选中的一张图片作为准心，不自动换图。可拖入图片或文件夹；不透明度 100% 保持原图，0% 完全隐藏。位置相对画面中心，正值向右／下。Qt 显示适用于窗口和全屏窗口化。',self)
        hint.setWordWrap(True);self.viewLayout.addWidget(hint)
        self.images.currentRowChanged.connect(self._selected);self.images.filesDropped.connect(self.add_images)
        self.collection_combo.currentIndexChanged.connect(self._changed_collection)
        self.widget.setMinimumWidth(560);self.contents_scroll=fit_dialog_contents(self)
        self.yesButton.setText('保存');self.cancelButton.setText('取消');self._refresh_collections()

    def collection(self):return next(c for c in self.collections if c['id']==self.collection_id)
    def current_image(self):
        collection=self.collection()
        return next((image for image in collection['images'] if image['id']==collection.get('selected')),None)

    def _refresh_collections(self):
        self.collection_combo.blockSignals(True);self.collection_combo.clear()
        for item in self.collections:self.collection_combo.addItem(item['name'],userData=item['id'])
        self.collection_combo.setCurrentIndex(self.collection_combo.findData(self.collection_id));self.collection_combo.blockSignals(False)
        self._refresh_images()

    def _refresh_images(self):
        collection=self.collection();self.images.blockSignals(True);self.images.clear()
        for image in collection['images']:
            item=QListWidgetItem(f"{image.get('name',Path(image['path']).name)}\n分类：{image.get('category','默认')}")
            item.setData(Qt.UserRole,image['id'])
            pixmap=QPixmap(image['path']);item.setIcon(QIcon(pixmap.scaled(48,48,Qt.KeepAspectRatio,Qt.SmoothTransformation)))
            item.setSizeHint(QSize(0,60));self.images.addItem(item)
        selected=next((i for i,image in enumerate(collection['images']) if image['id']==collection.get('selected')),0)
        self.images.setCurrentRow(selected if collection['images'] else -1);self.images.blockSignals(False)
        self._selected(self.images.currentRow())

    def _selected(self,index):
        images=self.collection()['images'];self.collection()['selected']=images[index]['id'] if 0<=index<len(images) else ''
        image=self.current_image();self.path_label.setText('当前准心：'+(image.get('name',Path(image['path']).name) if image else '未选择'))
        self._preview()

    def _changed_collection(self,index):
        if index>=0:self.collection_id=self.collection_combo.itemData(index);self._refresh_images()

    def _add_collection(self):
        name,ok=QInputDialog.getText(self,'新建准心图片集','名称:')
        if ok and name.strip():
            self.collection_id=uuid.uuid4().hex
            self.collections.append({'id':self.collection_id,'name':name.strip(),'images':[],'selected':''});self._refresh_collections()

    def _delete_collection(self):
        if len(self.collections)>1:
            self.collections.remove(self.collection());self.collection_id=self.collections[0]['id'];self._refresh_collections()

    def _browse(self):
        paths,_=QFileDialog.getOpenFileNames(self,'添加准心图片','','图片 (*.png *.webp *.jpg *.jpeg *.bmp)')
        self.add_images(paths)

    def add_images(self,paths):
        expanded=[]
        for value in paths:
            path=Path(value)
            if path.is_dir():expanded.extend(p for p in sorted(path.iterdir()) if p.is_file() and p.suffix.lower() in EXTENSIONS)
            else:expanded.append(path)
        images=self.collection()['images'];seen={str(Path(image['path']).resolve()) for image in images};failed=0
        for path in expanded[:300]:
            try:
                resolved=str(path.resolve())
                if resolved in seen:continue
                load_crosshair(path);image={'id':uuid.uuid4().hex,'path':resolved,'name':path.name,'category':'默认'}
                images.append(image);seen.add(resolved);self.collection()['selected']=image['id']
            except (OSError,ValueError):failed+=1
        self._refresh_images()
        if failed:InfoBar.warning('部分图片未添加','仅支持可读取且不超过 32 MB 的图片。',parent=self)

    def _remove(self):
        ids={item.data(Qt.UserRole) for item in self.images.selectedItems()}
        self.collection()['images']=[image for image in self.collection()['images'] if image['id'] not in ids]
        self._refresh_images()

    def _category(self):
        ids={item.data(Qt.UserRole) for item in self.images.selectedItems()}
        if not ids:return
        category,ok=QInputDialog.getText(self,'设置分类','分类名称:')
        if ok:
            for image in self.collection()['images']:
                if image['id'] in ids:image['category']=category.strip() or '默认'
            self._refresh_images()

    def settings(self):
        result={key:spin.value() for key,spin in self.controls.items()}
        result['crosshair_path']=(self.current_image() or {}).get('path','')
        return result

    def _center(self):
        self.controls['crosshair_x'].setValue(0);self.controls['crosshair_y'].setValue(0)

    def _preview(self,*args):
        if not hasattr(self,'preview_switch'):return
        if self.preview_switch.isChecked():self.preview.show_state(self.settings())
        else:self.preview.close()

    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls() and local_drop_paths(event):event.acceptProposedAction()
        else:event.ignore()

    def dropEvent(self,event):
        paths=local_drop_paths(event)
        if paths:self.add_images(paths);event.acceptProposedAction()
        else:event.ignore()

    def accept(self):
        managed=Path(self.manager.work_dir)/'crosshair_images';created=[]
        collections=copy.deepcopy(self.collections)
        previous=copy.deepcopy(self.manager.get('visual',{}))
        try:
            for collection in collections:
                for image in collection['images']:
                    path=Path(image['path']);load_crosshair(path)
                    digest=hashlib.sha256(path.read_bytes()).hexdigest();target=managed/(digest+path.suffix.lower())
                    managed.mkdir(parents=True,exist_ok=True)
                    if not target.exists():shutil.copy2(path,target);created.append(target)
                    image['path']=str(target)
            active=next(c for c in collections if c['id']==self.collection_id)
            selected=next((image for image in active['images'] if image['id']==active.get('selected')),None)
            visual=copy.deepcopy(previous);visual.update(self.settings())
            visual.update(crosshair_collections=collections,crosshair_collection_id=self.collection_id,
                          crosshair_path=selected['path'] if selected else '')
            self.manager.set('visual',visual)
        except (OSError,ValueError) as error:
            for target in created:target.unlink(missing_ok=True)
            InfoBar.error('准心保存失败',str(error),parent=self);return
        retained={Path(image['path']).resolve() for collection in collections for image in collection['images']}
        for collection in previous.get('crosshair_collections',[]):
            for image in collection.get('images',[]):
                path=Path(image['path']).resolve()
                if path.parent==managed.resolve() and path not in retained:
                    try:path.unlink(missing_ok=True)
                    except OSError:pass
        self.preview.close();super().accept()

    def hideEvent(self,event):
        self.preview.close();super().hideEvent(event)
