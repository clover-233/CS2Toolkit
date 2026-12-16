import json
import os
import shutil
import sys
import zipfile
import uuid
import winreg

IMPORT_SELECTION_DEFAULTS = {
    "bg": True,
    "theme": True,
    "video": True,
    "sound": True,
    "font": True,
    "visual_flash": True,
    "visual_kill": True,
    "visual_death": True,
    "gsi": True,
    "go_pet": True,
    "pet3d": True,
}

VISUAL_SECTIONS = ('visual_flash', 'visual_kill', 'visual_death')


def visual_section(key):
    if key.startswith('flash_'):
        return 'visual_flash'
    if key.startswith('kill_icon'):
        return 'visual_kill'
    if key.startswith(('death_', 'boss_key_')):
        return 'visual_death'
    return None


def profile_selections(selections, *, importing=False):
    """Accept legacy visual toggles as well as independent visual sections."""
    if selections is None:
        return dict(IMPORT_SELECTION_DEFAULTS)
    selected = {key: importing for key in IMPORT_SELECTION_DEFAULTS}
    selected.update({key: bool(value) for key, value in selections.items() if key in selected})
    fallback = bool(selections.get('visual', importing))
    if 'visual' not in selections and any(key in selections for key in VISUAL_SECTIONS):
        fallback = False
    for key in VISUAL_SECTIONS:
        selected[key] = bool(selections.get(key, fallback))
    return selected


class ConfigManager:
    # 统一的配置管理器。
    # - 管理CS2Toolkit工作目录。
    # - 将所有预设（视频、音效、字体）保存在一个 preconfig.json 文件中。

    REG_PATH = r"Software\Moon4Quartz\CS2Toolkit"

    def __init__(self, directory_name="CS2Toolkit"):
        self.directory_name = directory_name
        self.work_dir = self._resolve_work_dir(directory_name)
        self.presets_file = os.path.join(self.work_dir, "preconfig.json")
        self.thumbnails_dir = os.path.join(self.work_dir, "thumbnails")
        self.configs_dir = os.path.join(self.work_dir, "configs")

        self.config = {
            "video_presets": [],
            "sound_presets": [],
            "font_presets": [],
            "gsi_sound_presets": [],
            "gsi_events": [],
            "gsi_port": 3000,
            "gsi_enabled": True,
            "music_box": {"enabled": False, "volume": 50, "selected_kit": ""},
            "go_pet": {
                "enabled": False,
                "display_mode": "game",
                "size": 200,
                "offset_x": 50,
                "offset_y": 50,
                "events": []
            },
            # 桌宠类型：go = 原版 GO 桌宠，pet3d = 3D 桌宠
            "pet_type": "go",
            "pet3d": {
                "enabled": False,
                "model": "",
                "idle_animation": "",
                "zoom": 1.0,
                "vertical_offset": 0.0,
                "fps": 30,
                "size": 260,
                "offset_x": 50,
                "offset_y": 50,
                "display_mode": "game",
                "show_globally": False,
                "preview_loop": False,
                "outline_mode": 2,
                "outline_width": 100.0,
                "transition_ms": 220,
                "supersample": 2.0,
                "bindings": [],
                "events": []
            },
            "theme": "Auto",               # Auto, Light, Dark
            "close_behavior": "prompt",    # prompt, tray, exit
            "hide_close_prompt": False,
            "auto_start": False,
            "audio_output_device": "",       # 本机 Qt 音频设备 ID；空串跟随系统默认
            "launch_use_vulkan": False
        }

        self._ensure_directories()
        self._migrate_legacy_work_dir()
        self.load_config()

    def _get_custom_path_from_registry(self):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.REG_PATH, 0, winreg.KEY_READ)
            value, _ = winreg.QueryValueEx(key, "DataPath")
            winreg.CloseKey(key)
            if value and os.path.isabs(value):
                return value
        except OSError:
            pass
        return None

    def _set_custom_path_to_registry(self, path):
        try:
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.REG_PATH)
            winreg.SetValueEx(key, "DataPath", 0, winreg.REG_SZ, path)
            winreg.CloseKey(key)
            return True
        except OSError as e:
            print(f"写入注册表失败: {e}")
            return False

    def _resolve_work_dir(self, directory_name):
        # 1. 优先检查注册表中的重定向路径
        reg_path = self._get_custom_path_from_registry()
        if reg_path:
            os.makedirs(reg_path, exist_ok=True)
            return reg_path

        # 2. 兼容旧版本的 txt 重定向文件
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(sys.executable)
            parent_dir = os.path.dirname(exe_dir)
            search_dirs = [exe_dir, parent_dir]
        else:
            exe_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            search_dirs = [exe_dir]

        for d in search_dirs:
            override_file = os.path.join(d, "cs2toolkit_data_path.txt")
            if os.path.isfile(override_file):
                try:
                    with open(override_file, 'r', encoding='utf-8') as f:
                        custom_path = f.read().strip()
                        if custom_path and os.path.isabs(custom_path):
                            # Try to ensure the custom directory exists
                            os.makedirs(custom_path, exist_ok=True)
                            # 顺手将其升级写入注册表
                            self._set_custom_path_to_registry(custom_path)
                            return custom_path
                except Exception as e:
                    print(f"无法读取或创建自定义数据路径: {e}")

        # 3. Default to LOCALAPPDATA
        local_appdata = os.environ.get("LOCALAPPDATA")
        if not local_appdata:
            local_appdata = os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.join(local_appdata, directory_name)

    def change_work_dir(self, new_dir):
        """将当前数据迁移到新目录，并写入重定向文件"""
        if not new_dir or not os.path.isabs(new_dir):
            return False, "新路径必须是有效的绝对路径。"

        target_dir = self._normalize_work_dir_target(new_dir)
        current_dir = os.path.abspath(self.work_dir)

        if target_dir == current_dir:
            return False, "新路径与当前路径相同。"

        if self._is_subpath(target_dir, current_dir):
            return False, "不能将数据目录迁移到当前数据目录的内部，否则会导致递归复制。"

        if self._is_subpath(current_dir, target_dir):
            return False, "不能将数据目录迁移到当前数据目录的上级包含目录中，请选择其他位置。"

        self.save_config()

        # 1. 尝试复制所有文件到新目录
        try:
            os.makedirs(target_dir, exist_ok=True)
            for item in os.listdir(self.work_dir):
                src_path = os.path.join(self.work_dir, item)
                dst_path = os.path.join(target_dir, item)
                if os.path.isdir(src_path):
                    shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
                else:
                    shutil.copy2(src_path, dst_path)
        except OSError as e:
            return False, f"复制数据到新目录失败，可能是空间不足或权限受限: {e}"

        # 2. 写入重定向记录到注册表
        if not self._set_custom_path_to_registry(target_dir):
            return False, "无法写入路径配置到注册表，迁移中止。"

        # 3. 迁移成功，自动删除旧目录
        try:
            shutil.rmtree(self.work_dir)
        except OSError as e:
            print(f"警告：无法完全删除旧数据目录 {self.work_dir}: {e}")

        return True, f"数据目录迁移成功！新目录：{target_dir}\n旧目录已自动清理。为了确保所有组件正常工作，请重新启动本软件。"

    def _normalize_work_dir_target(self, selected_dir):
        selected_dir = os.path.abspath(selected_dir)
        if os.path.basename(selected_dir).lower() == self.directory_name.lower():
            return selected_dir
        return os.path.join(selected_dir, self.directory_name)

    def _is_subpath(self, child_path, parent_path):
        child_path = os.path.normcase(os.path.abspath(child_path))
        parent_path = os.path.normcase(os.path.abspath(parent_path))
        try:
            return os.path.commonpath([child_path, parent_path]) == parent_path and child_path != parent_path
        except ValueError:
            return False

    def _candidate_legacy_work_dirs(self):
        seen = set()
        candidates = []

        def add_candidate(path):
            if not path:
                return
            normalized = os.path.abspath(path)
            if normalized == os.path.abspath(self.work_dir):
                return
            if normalized in seen:
                return
            seen.add(normalized)
            if os.path.isdir(normalized):
                candidates.append(normalized)

        # 把本地 AppData 里的旧目录加进候选，防止用户升级新版本时丢配置
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            add_candidate(os.path.join(local_appdata, self.directory_name))

        cwd = os.path.abspath(os.getcwd())
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(sys.executable)
        else:
            exe_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

        add_candidate(os.path.join(cwd, self.directory_name))
        add_candidate(os.path.join(exe_dir, self.directory_name))

        parent_dirs = {
            os.path.dirname(cwd),
            os.path.dirname(exe_dir),
        }
        for parent_dir in parent_dirs:
            if not parent_dir or not os.path.isdir(parent_dir):
                continue
            try:
                for entry in os.scandir(parent_dir):
                    if not entry.is_dir():
                        continue
                    add_candidate(os.path.join(entry.path, self.directory_name))
            except OSError:
                continue

        return candidates

    def _find_legacy_work_dir(self):
        best_candidate = ""
        best_mtime = -1.0

        for candidate in self._candidate_legacy_work_dirs():
            candidate_preset = os.path.join(candidate, "preconfig.json")
            if not os.path.isfile(candidate_preset):
                continue
            try:
                candidate_mtime = os.path.getmtime(candidate_preset)
            except OSError:
                candidate_mtime = 0.0
            if candidate_mtime > best_mtime:
                best_candidate = candidate
                best_mtime = candidate_mtime

        return best_candidate

    def _migrate_legacy_work_dir(self):
        if os.path.exists(self.presets_file):
            return

        legacy_work_dir = self._find_legacy_work_dir()
        if not legacy_work_dir:
            return

        try:
            for entry in os.scandir(legacy_work_dir):
                src = entry.path
                dst = os.path.join(self.work_dir, entry.name)
                if entry.is_dir():
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                elif not os.path.exists(dst):
                    shutil.copy2(src, dst)
        except OSError as e:
            print(f"迁移旧版配置目录失败: {e}")

    def _ensure_directories(self):
        # 确保工作目录和缩略图目录存在
        os.makedirs(self.work_dir, exist_ok=True)
        os.makedirs(self.thumbnails_dir, exist_ok=True)
        os.makedirs(self.configs_dir, exist_ok=True)

    def load_config(self):
        # 从 preconfig.json 加载配置
        try:
            if os.path.exists(self.presets_file):
                with open(self.presets_file, 'r', encoding='utf-8') as f:
                    loaded_config = json.load(f)
                    loaded_config.pop("analytics", None)
                    # 确保所有键都存在
                    for key in self.config:
                        if key in loaded_config:
                            self.config[key] = loaded_config[key]
                    # 加载新的键（防止后续新增键丢失）
                    for key in loaded_config:
                        if key not in self.config:
                            self.config[key] = loaded_config[key]
        except (FileNotFoundError, json.JSONDecodeError) as e:
            print(f"配置文件加载失败或不存在，将创建新的配置: {e}")
            self.save_config()

    def save_config(self):
        # 将当前配置保存到 preconfig.json
        with open(self.presets_file, 'w', encoding='utf-8') as f:
            json.dump(self.config, f, ensure_ascii=False, indent=4)

    def get(self, key, default=None):
        return self.config.get(key, default)

    def set(self, key, value):
        self.config[key] = value
        self.save_config()
        if key == 'audio_output_device':
            self._notify_audio_output_changed()

    def _notify_audio_output_changed(self):
        notify = getattr(self, '_audio_output_changed', None)
        if notify is not None:
            notify()

    def get_presets(self, preset_type):
        # 获取指定类型的预设. 'video', 'sound', 'font'
        return self.config.get(f"{preset_type}_presets", [])

    def add_preset(self, preset_type, **kwargs):
        # 添加一个预设到指定类型.
        # 例如: add_preset('video', name="MyVideo", video_path="path/to/vid")
        key = f"{preset_type}_presets"
        if key in self.config:
            self.config[key].append(kwargs)
            self.save_config()

    def delete_preset(self, preset_type, index):
        # 删除指定类型的预设
        key = f"{preset_type}_presets"
        if key in self.config and 0 <= index < len(self.config[key]):
            # 如果是视频预设，则额外删除缩略图文件
            if preset_type == 'video':
                preset = self.config[key][index]
                if "thumbnail_path" in preset and os.path.exists(preset["thumbnail_path"]):
                    try:
                        os.remove(preset["thumbnail_path"])
                    except OSError as e:
                        print(f"删除缩略图失败 {preset['thumbnail_path']}: {e}")

            del self.config[key][index]
            self.save_config()

    def get_thumbnail_dir(self):
        # 获取缩略图文件夹路径
        return self.thumbnails_dir

    def reset_all(self):
        # 重置所有配置到默认状态
        self.config = {
            "video_presets": [],
            "sound_presets": [],
            "font_presets": [],
            "gsi_sound_presets": [],
            "gsi_events": [],
            "gsi_port": 3000,
            "gsi_enabled": True,
            "music_box": {"enabled": False, "volume": 50, "selected_kit": ""},
            "go_pet": {
                "enabled": False,
                "display_mode": "game",
                "size": 200,
                "offset_x": 50,
                "offset_y": 50,
                "events": []
            },
            # 桌宠类型：go = 原版 GO 桌宠，pet3d = 3D 桌宠
            "pet_type": "go",
            "pet3d": {
                "enabled": False,
                "model": "",
                "idle_animation": "",
                "zoom": 1.0,
                "vertical_offset": 0.0,
                "fps": 30,
                "size": 260,
                "offset_x": 50,
                "offset_y": 50,
                "display_mode": "game",
                "outline_mode": 2,
                "show_globally": False,
                "preview_loop": False,
                "outline_width": 100.0,
                "transition_ms": 220,
                "supersample": 2.0,
                "bindings": [],
                "events": []
            },
            "theme": "Auto",
            "close_behavior": "prompt",
            "hide_close_prompt": False,
            "auto_start": False,
            "audio_output_device": "",
            "launch_use_vulkan": False
        }
        self.save_config()
        self._notify_audio_output_changed()

        # 清理缩略图
        if os.path.exists(self.thumbnails_dir):
            for file in os.listdir(self.thumbnails_dir):
                try:
                    os.remove(os.path.join(self.thumbnails_dir, file))
                except:
                    pass

    def is_valid_config_zip(self, zip_path):
        try:
            with zipfile.ZipFile(zip_path, 'r') as zipf:
                return ".cs2toolkit_profile" in zipf.namelist()
        except Exception:
            return False

    def get_zip_meta(self, zip_path):
        try:
            with zipfile.ZipFile(zip_path, 'r') as zipf:
                if "meta.json" in zipf.namelist():
                    meta_bytes = zipf.read("meta.json")
                    return json.loads(meta_bytes.decode('utf-8'))
        except Exception:
            pass
        return {"name": os.path.basename(zip_path), "description": "无描述信息"}

    def get_importable_sections(self, zip_path):
        sections = {key: False for key in IMPORT_SELECTION_DEFAULTS}

        try:
            with zipfile.ZipFile(zip_path, 'r') as zipf:
                if "config.json" not in zipf.namelist():
                    return sections
                config_bytes = zipf.read("config.json")
                imported_config = json.loads(config_bytes.decode('utf-8'))
        except Exception:
            return sections

        sections["bg"] = any(
            key in imported_config for key in ["bg_path", "bg_scale", "bg_bright", "bg_blur"]
        )
        sections["theme"] = "theme" in imported_config
        sections["video"] = any(
            key in imported_config for key in ["video_presets", "current_video", "current_video_path"]
        )
        sections["sound"] = any(
            key in imported_config for key in ["sound_presets", "current_sound", "current_sound_path"]
        )
        sections["font"] = any(
            key in imported_config for key in ["font_presets", "current_font", "current_font_path"]
        )
        visual = imported_config.get('visual', {})
        if not isinstance(visual, dict):
            visual = {}
        for key in visual:
            section = visual_section(key)
            if section:
                sections[section] = True
        # Legacy bundles containing only the shared visual controls remain usable.
        if not any(sections[key] for key in VISUAL_SECTIONS) and (visual or 'launch_use_vulkan' in imported_config):
            for key in VISUAL_SECTIONS:
                sections[key] = True
        sections["gsi"] = any(
            key in imported_config for key in ["gsi_events", "gsi_enabled"]
        )
        sections["go_pet"] = "go_pet" in imported_config
        sections['pet3d'] = 'pet3d' in imported_config or 'pet_type' in imported_config
        return sections

    def export_config(self, export_zip_path, name, description="", selections=None):
        import copy
        selections = profile_selections(selections)

        export_data = copy.deepcopy(self.config)
        included_resources = []

        try:
            with zipfile.ZipFile(export_zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                file_map = {} # path -> relative_name

                # 剔除纯本地偏好设置（保留 theme，剔除 auto_start 和 close_behavior 等）
                local_keys = ['auto_start', 'audio_output_device', 'close_behavior', 'hide_close_prompt', 'steam_path', 'gsi_port', 'gsi_sound_presets', 'music_box', 'killconfirm_binding', 'killconfirm_auto_bind', 'current_start_button', 'current_start_button_path']
                for key in local_keys:
                    export_data.pop(key, None)

                def _add_path(abs_path, category):
                    if not abs_path or not os.path.exists(abs_path):
                        return ""
                    if abs_path in file_map:
                        return file_map[abs_path]

                    basename = os.path.basename(abs_path.rstrip("\\/")) or category
                    if os.path.isdir(abs_path):
                        rel_dir = f"resources/{category}/{basename}"
                        wrote_file = False
                        for root, _, files in os.walk(abs_path):
                            for file_name in files:
                                source = os.path.join(root, file_name)
                                relative_sub_path = os.path.relpath(source, abs_path).replace("\\", "/")
                                zipf.write(source, f"{rel_dir}/{relative_sub_path}")
                                wrote_file = True
                        if not wrote_file:
                            zipf.writestr(f"{rel_dir}/.keep", "")
                        file_map[abs_path] = rel_dir
                        return rel_dir

                    rel_name = f"resources/{category}/{basename}"
                    if category == 'gsi':
                        # Two result clips from different folders may share a filename.
                        suffix = 2
                        while rel_name.casefold() in (p.casefold() for p in file_map.values()):
                            rel_name = f"resources/{category}/{suffix}_{basename}"
                            suffix += 1
                    zipf.write(abs_path, rel_name)
                    file_map[abs_path] = rel_name
                    return rel_name

                # 1. video_presets
                if selections.get("video"):
                    included_resources.append("开屏动画预设及配置")
                    for p in export_data.get("video_presets", []):
                        p["video_path"] = _add_path(p.get("video_path"), "video")
                        p["thumbnail_path"] = _add_path(p.get("thumbnail_path"), "thumb")
                    if export_data.get("current_video_path"):
                        export_data["current_video_path"] = _add_path(export_data.get("current_video_path"), "video")
                else:
                    export_data.pop("video_presets", None)
                    export_data.pop("current_video", None)
                    export_data.pop("current_video_path", None)

                # 2. sound_presets
                if selections.get("sound"):
                    included_resources.append("启动音效预设及配置")
                    for p in export_data.get("sound_presets", []):
                        p["sound_path"] = _add_path(p.get("sound_path"), "sound")
                    if export_data.get("current_sound_path"):
                        export_data["current_sound_path"] = _add_path(export_data.get("current_sound_path"), "sound")
                else:
                    export_data.pop("sound_presets", None)
                    export_data.pop("current_sound", None)
                    export_data.pop("current_sound_path", None)

                # 3. font_presets
                if selections.get("font"):
                    included_resources.append("全局字体预设及配置")
                    for p in export_data.get("font_presets", []):
                        p["font_path"] = _add_path(p.get("font_path"), "font")
                    if export_data.get("current_font_path"):
                        export_data["current_font_path"] = _add_path(export_data.get("current_font_path"), "font")
                else:
                    export_data.pop("font_presets", None)
                    export_data.pop("current_font", None)
                    export_data.pop("current_font_path", None)

                # 4. gsi_events
                if selections.get("gsi"):
                    included_resources.append("游戏内实时音效配置")
                    for e in export_data.get("gsi_events", []):
                        e["sound"] = _add_path(e.get("sound"), "gsi")
                        if e.get("miss_sound"):
                            e["miss_sound"] = _add_path(e["miss_sound"], "gsi")
                        if "sounds_1_5" in e:
                            for s in e["sounds_1_5"]:
                                s["path"] = _add_path(s.get("path"), "gsi")
                else:
                    export_data.pop("gsi_events", None)
                    export_data.pop("gsi_enabled", None)

                # 5. Independently selected visual settings and their resources.
                all_visual = all(selections[key] for key in VISUAL_SECTIONS)
                visual = export_data.get('visual', {})
                visual = {key: value for key, value in visual.items()
                          if selections.get(visual_section(key), all_visual)}
                for section, label in (('visual_flash', '闪光替换配置'),
                                       ('visual_kill', '击杀图标配置'),
                                       ('visual_death', '死亡效果与切屏配置')):
                    if selections[section]:
                        included_resources.append(label)
                for key, category in (('flash_path', 'flash'), ('death_media_path', 'death'),
                                      ('kill_icon_path', 'kill_icon')):
                    if key in visual:
                        visual[key] = _add_path(visual.get(key), category)
                for icon in visual.get('kill_icons_1_5', []):
                    icon['path'] = _add_path(icon.get('path'), 'kill_icon')
                for preset in visual.get('flash_presets', []):
                    for image in preset.get('images', []):
                        image['path'] = _add_path(image.get('path'), 'flash')
                if any(selections[key] for key in VISUAL_SECTIONS):
                    export_data['visual'] = visual
                else:
                    export_data.pop('visual', None)
                if not all_visual:
                    export_data.pop('launch_use_vulkan', None)

                if not selections.get('font'):
                    export_data.pop('font_ui_scale', None)

                # 6. go_pet
                if selections.get("go_pet"):
                    included_resources.append("GO桌宠配置与资源")
                    go_pet = dict(export_data.get("go_pet", {}))
                    go_pet.pop("offset_x", None)
                    go_pet.pop("offset_y", None)
                    events = go_pet.get("events", [])
                    if isinstance(events, list):
                        for event in events:
                            if not isinstance(event, dict):
                                continue
                            event["image"] = _add_path(event.get("image"), "go_pet/image")
                            event["sound"] = _add_path(event.get("sound"), "go_pet/sound")
                    export_data["go_pet"] = go_pet
                else:
                    export_data.pop("go_pet", None)

                # 6.1 pet3d / 3D 桌宠
                if selections.get("pet3d"):
                    included_resources.append("3D桌宠配置（模型通过桌宠页配置档单独导出）")
                    pet3d = dict(export_data.get("pet3d", {}))
                    # 位置依赖屏幕分辨率，不随配置包迁移
                    pet3d.pop("offset_x", None)
                    pet3d.pop("offset_y", None)
                    for profile in pet3d.get('profiles', []):
                        if isinstance(profile, dict):
                            profile.pop('offset_x', None)
                            profile.pop('offset_y', None)
                    export_data["pet3d"] = pet3d
                else:
                    export_data.pop("pet3d", None)
                    export_data.pop("pet_type", None)

                # 7. bg_path
                if selections.get("bg"):
                    if export_data.get("bg_path"):
                        included_resources.append("自定义软件背景")
                        export_data["bg_path"] = _add_path(export_data.get("bg_path"), "bg")
                else:
                    export_data.pop("bg_path", None)

                # 8. theme
                if selections.get("theme"):
                    included_resources.append("应用主题")
                else:
                    export_data.pop("theme", None)

                # 9. current selected items validation
                current_video = export_data.get("current_video")
                if current_video and not export_data.get("current_video_path"):
                    for p in export_data.get("video_presets", []):
                        if p.get("name") == current_video:
                            export_data["current_video_path"] = p.get("video_path")
                            break
                    else:
                        export_data["current_video"] = ""

                current_sound = export_data.get("current_sound")
                if current_sound and not export_data.get("current_sound_path"):
                    for p in export_data.get("sound_presets", []):
                        if p.get("name") == current_sound:
                            export_data["current_sound_path"] = p.get("sound_path")
                            break
                    else:
                        export_data["current_sound"] = ""

                current_font = export_data.get("current_font")
                if current_font and not export_data.get("current_font_path"):
                    for p in export_data.get("font_presets", []):
                        if p.get("name") == current_font:
                            export_data["current_font_path"] = p.get("font_path")
                            break
                    else:
                        export_data["current_font"] = ""

                # write config.json
                zipf.writestr("config.json", json.dumps(export_data, ensure_ascii=False, indent=4))

                # write meta.json
                meta = {
                    "name": name,
                    "description": description,
                    "included_resources": included_resources
                }
                zipf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=4))
                zipf.writestr(".cs2toolkit_profile", "CS2Toolkit Configuration Profile")

            return True, "导出成功"
        except Exception as e:
            return False, f"导出失败: {str(e)}"

    def import_config(self, import_zip_path, selections=None):
        extract_dir = os.path.join(self.work_dir, "imported", uuid.uuid4().hex[:8])
        os.makedirs(extract_dir, exist_ok=True)
        selected = profile_selections(selections, importing=True)

        try:
            with zipfile.ZipFile(import_zip_path, 'r') as zipf:
                zipf.extractall(extract_dir)

            config_file = os.path.join(extract_dir, "config.json")
            if not os.path.exists(config_file):
                return False, "压缩包内没有 config.json，格式不正确。"

            with open(config_file, 'r', encoding='utf-8') as f:
                imported_config = json.load(f)

            def _resolve_path(rel_path):
                if not rel_path: return ""
                rel_path = rel_path.replace("/", os.sep)
                abs_path = os.path.join(extract_dir, rel_path)
                return abs_path if os.path.exists(abs_path) else ""

            # 1. video_presets
            for p in imported_config.get("video_presets", []):
                p["video_path"] = _resolve_path(p.get("video_path"))
                p["thumbnail_path"] = _resolve_path(p.get("thumbnail_path"))
            if imported_config.get("current_video_path"):
                imported_config["current_video_path"] = _resolve_path(imported_config.get("current_video_path"))

            # 2. sound_presets
            for p in imported_config.get("sound_presets", []):
                p["sound_path"] = _resolve_path(p.get("sound_path"))
            if imported_config.get("current_sound_path"):
                imported_config["current_sound_path"] = _resolve_path(imported_config.get("current_sound_path"))

            # 3. font_presets
            for p in imported_config.get("font_presets", []):
                p["font_path"] = _resolve_path(p.get("font_path"))
            if imported_config.get("current_font_path"):
                imported_config["current_font_path"] = _resolve_path(imported_config.get("current_font_path"))

            # 4. gsi_events
            for e in imported_config.get("gsi_events", []):
                e["sound"] = _resolve_path(e.get("sound"))
                if e.get("miss_sound"):
                    e["miss_sound"] = _resolve_path(e["miss_sound"])
                if "sounds_1_5" in e:
                    for s in e["sounds_1_5"]:
                        s["path"] = _resolve_path(s.get("path"))

            # 5. visual
            visual = imported_config.get("visual", {})
            if "flash_path" in visual:
                visual["flash_path"] = _resolve_path(visual.get("flash_path"))
            for preset in visual.get('flash_presets', []):
                for image in preset.get('images', []):
                    image['path'] = _resolve_path(image.get('path'))
            if "death_media_path" in visual:
                visual["death_media_path"] = _resolve_path(visual.get("death_media_path"))
            if "kill_icon_path" in visual:
                visual["kill_icon_path"] = _resolve_path(visual.get("kill_icon_path"))
            if "kill_icons_1_5" in visual:
                for k in visual["kill_icons_1_5"]:
                    k["path"] = _resolve_path(k.get("path"))
            imported_config["visual"] = visual

            # 6. go_pet
            go_pet_defaults = {
                "enabled": False,
                "display_mode": "game",
                "size": 200,
                "offset_x": 50,
                "offset_y": 50,
                "events": []
            }
            go_pet = imported_config.get("go_pet")
            if isinstance(go_pet, dict):
                normalized_go_pet = dict(go_pet_defaults)
                go_pet.pop("streamer_mode", None)
                normalized_go_pet.update(go_pet)
                events = go_pet.get("events", [])
                if isinstance(events, list):
                    for event in events:
                        if not isinstance(event, dict):
                            continue
                        event["image"] = _resolve_path(event.get("image"))
                        event["sound"] = _resolve_path(event.get("sound"))
                    normalized_go_pet["events"] = events
                imported_config["go_pet"] = normalized_go_pet
            else:
                imported_config["go_pet"] = dict(go_pet_defaults)

            pet3d_defaults = {
                'enabled': False, 'model': '', 'idle_animation': '',
                'zoom': 1.0, 'vertical_offset': 0.0, 'fps': 30, 'size': 260,
                'offset_x': 50, 'offset_y': 50, 'display_mode': 'game',
                'show_globally': False, 'preview_loop': False,
                'outline_mode': 2, 'outline_width': 100.0,
                'transition_ms': 220, 'supersample': 2.0,
                'bindings': [], 'events': [],
            }
            pet3d = imported_config.get('pet3d')
            if isinstance(pet3d, dict):
                pet3d_defaults.update(pet3d)
                for key in ('bindings', 'events'):
                    if not isinstance(pet3d_defaults.get(key), list):
                        pet3d_defaults[key] = []
            imported_config['pet3d'] = pet3d_defaults
            if imported_config.get('pet_type') not in ('go', 'pet3d'):
                imported_config['pet_type'] = 'go'

            # 7. bg_path
            if imported_config.get("bg_path"):
                imported_config["bg_path"] = _resolve_path(imported_config.get("bg_path"))

            # 过滤掉不应被覆盖的纯本地设置
            local_keys_to_protect = ['auto_start', 'audio_output_device', 'close_behavior', 'hide_close_prompt', 'steam_path', 'gsi_port', 'gsi_sound_presets', 'music_box', 'killconfirm_binding', 'killconfirm_auto_bind', 'current_start_button', 'current_start_button_path']
            for key in local_keys_to_protect:
                imported_config.pop(key, None)

            keys_by_selection = {
                "bg": ["bg_path", "bg_scale", "bg_bright", "bg_blur"],
                "theme": ["theme"],
                "video": ["video_presets", "current_video", "current_video_path"],
                "sound": ["sound_presets", "current_sound", "current_sound_path"],
                "font": ["font_presets", "current_font", "current_font_path", "font_ui_scale"],
                "gsi": ["gsi_events", "gsi_enabled"],
                "go_pet": ["go_pet"],
                "pet3d": ["pet3d", "pet_type"],
            }

            keys_to_apply = []
            for section, keys in keys_by_selection.items():
                if selected.get(section):
                    keys_to_apply.extend(keys)

            if any(selected[key] for key in VISUAL_SECTIONS):
                all_visual = all(selected[key] for key in VISUAL_SECTIONS)
                current_visual = dict(self.config.get('visual', {}))
                incoming_visual = imported_config.get('visual', {})
                if selected['visual_kill'] and 'kill_icon_bottom' in incoming_visual:
                    from .kill_icon_config import kill_icon_offsets
                    offset_x, offset_y = kill_icon_offsets(incoming_visual)
                    incoming_visual['kill_icon_offset_x'] = offset_x
                    incoming_visual['kill_icon_offset_y'] = offset_y
                if selected['visual_flash'] and 'flash_path' in incoming_visual and 'flash_preset_id' not in incoming_visual:
                    current_visual.pop('flash_preset_id', None)
                current_visual.update({key: value for key, value in imported_config.get('visual', {}).items()
                                       if selected.get(visual_section(key), all_visual)})
                self.config['visual'] = current_visual
                if all_visual and 'launch_use_vulkan' in imported_config:
                    self.config['launch_use_vulkan'] = imported_config['launch_use_vulkan']

            for key in keys_to_apply:
                if key in imported_config:
                    self.config[key] = imported_config[key]

            self.save_config()
            return True, "导入成功"
        except Exception as e:
            return False, f"导入失败: {str(e)}"
