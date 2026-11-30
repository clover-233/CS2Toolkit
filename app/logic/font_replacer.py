# 字体替换功能模块
# 处理字体文件的复制和配置文件的生成

import os
import shutil
import struct
from .font_config import FontConfigManager
from .steam_utils import SteamUtils
from .resource_originals import ResourceOriginals
from pathlib import Path


class FontReplacer:
    # 字体替换器

    def __init__(self, steam_library_path):
        self.steam_library_path = steam_library_path
        self.config_manager = FontConfigManager()

    def validate_paths(self, font_path):
        # 验证路径有效性

        if not os.path.isdir(self.steam_library_path):
            raise ValueError("Steam库路径无效！")

        # 直接构建CS2路径
        cs2_game_path = os.path.join(self.steam_library_path, "steamapps", "common", "Counter-Strike Global Offensive")
        if not os.path.exists(cs2_game_path):
            raise ValueError("CS2安装路径不存在！请检查CS2是否已安装。")

        cs2_game_dir = os.path.join(cs2_game_path, "game")
        if not os.path.exists(cs2_game_dir):
            raise ValueError("CS2游戏文件不完整！")

        if not font_path or not os.path.isfile(font_path):
            raise ValueError("请选择有效的字体文件！")

        if not font_path.lower().endswith(('.ttf', '.otf', '.ttc')):
            raise ValueError("只支持TTF/OTF/TTC格式的字体文件！")

        return True

    def get_fonts_directory(self):
        # 获取fonts目录路径
        cs2_path = os.path.join(self.steam_library_path, "steamapps", "common", "Counter-Strike Global Offensive")
        if not os.path.exists(cs2_path):
            return None
        return os.path.join(cs2_path, "game", "csgo", "panorama", "fonts")

    def get_global_conf_path(self):
        # 获取全局配置文件路径
        cs2_path = os.path.join(self.steam_library_path, "steamapps", "common", "Counter-Strike Global Offensive")
        if not os.path.exists(cs2_path):
            return None
        return os.path.join(cs2_path, "game", "core", "panorama", "fonts", "conf.d", "42-repl-global.conf")

    def clear_fonts_directory(self, fonts_dir):
        # 清空fonts目录
        try:
            if os.path.exists(fonts_dir):
                for filename in os.listdir(fonts_dir):
                    file_path = os.path.join(fonts_dir, filename)
                    if os.path.isfile(file_path):
                        os.remove(file_path)
            else:

                os.makedirs(fonts_dir, exist_ok=True)
        except Exception as e:
            raise Exception(f"清空fonts目录失败: {str(e)}")

    def copy_font_file(self, src_path, dest_dir):
        # 复制字体文件到目标目录
        try:
            filename = self.installed_font_filename(src_path)
            dest_path = os.path.join(dest_dir, filename)
            shutil.copy2(src_path, dest_path)
            return filename
        except Exception as e:
            raise Exception(f"复制字体文件失败: {str(e)}")

    @staticmethod
    def installed_font_filename(font_path):
        filename = os.path.basename(font_path)
        if filename.isascii():
            return filename
        # CS2's bundled Fontconfig/FreeType cannot open UTF-8 filenames on
        # Windows. Keep the source name in the UI, use ASCII only in-game.
        return 'cs2toolkit' + Path(font_path).suffix.lower()

    def create_fonts_conf(self, fonts_dir, font_name, font_filename, ui_scale=1.0):
        # 生成fonts.conf文件
        try:
            conf_content = self.config_manager.generate_fonts_conf(font_name, font_filename, ui_scale)
            conf_path = os.path.join(fonts_dir, "fonts.conf")
            os.makedirs(fonts_dir, exist_ok=True)
            with open(conf_path, 'w', encoding='utf-8') as f:
                f.write(conf_content)
        except Exception as e:
            raise Exception(f"创建fonts.conf文件失败: {str(e)}")

    def update_global_conf(self, conf_path, font_name, ui_scale=1.0):
        # 更新42-repl-global.conf文件
        try:
            conf_content = self.config_manager.generate_global_conf(font_name, ui_scale)
            os.makedirs(os.path.dirname(conf_path), exist_ok=True)
            with open(conf_path, 'w', encoding='utf-8') as f:
                f.write(conf_content)
        except Exception as e:
            raise Exception(f"更新42-repl-global.conf文件失败: {str(e)}")

    def is_font_replacement_intact(self, font_path, ui_scale=1.0):
        if not font_path or not os.path.isfile(font_path):
            return False

        fonts_dir = self.get_fonts_directory()
        global_conf_path = self.get_global_conf_path()
        if not fonts_dir or not global_conf_path:
            return False

        font_filename = self.installed_font_filename(font_path)
        expected_font_path = os.path.join(fonts_dir, font_filename)
        fonts_conf_path = os.path.join(fonts_dir, "fonts.conf")

        try:
            name = self.extract_font_name(font_path)
            return (
                Path(expected_font_path).read_bytes() == Path(font_path).read_bytes()
                and Path(fonts_conf_path).read_text(encoding='utf-8')
                == self.config_manager.generate_fonts_conf(name, font_filename, ui_scale)
                and Path(global_conf_path).read_text(encoding='utf-8')
                == self.config_manager.generate_global_conf(name, ui_scale)
            )
        except (OSError, UnicodeError):
            return False

    def ensure_font_replaced(self, font_path, progress_callback=None, *, ui_scale=1.0):
        if self.is_font_replacement_intact(font_path, ui_scale):
            return {"success": True, "repaired": False}

        result = self.replace_font(font_path, progress_callback, ui_scale=ui_scale)
        if result.get("success"):
            result["repaired"] = True
        return result

    def restore_font(self):
        fonts_dir = self.get_fonts_directory()
        if not fonts_dir:
            return {"success": False, "error": "无法获取字体目录"}
        return ResourceOriginals(Path(fonts_dir).parents[3], 'font').restore()

    def extract_font_name(self, font_path):
        """解析字体文件以提取 Family Name。支持 TTF/OTF/TTC, OTF, TTC。"""
        try:
            with open(font_path, 'rb') as f:
                data = f.read()

            # 确定第一个面偏移量 (处理 TTC)
            tag = struct.unpack('>I', data[:4])[0]
            face_offset = 0
            if tag == 0x74746366:  # 'ttcf'
                num_fonts = struct.unpack('>I', data[8:12])[0]
                if num_fonts == 0:
                    return os.path.splitext(os.path.basename(font_path))[0]
                face_offset = struct.unpack('>I', data[12:16])[0]

            # 查找 'name' 表
            num_tables = struct.unpack('>H', data[face_offset + 4 : face_offset + 6])[0]
            table_dir = face_offset + 12
            name_offset = None
            for i in range(num_tables):
                rec = table_dir + i * 16
                t_tag = data[rec : rec + 4]
                if t_tag == b'name':
                    name_offset = struct.unpack('>I', data[rec + 8 : rec + 12])[0]
                    break

            if name_offset is None:
                return os.path.splitext(os.path.basename(font_path))[0]

            # 解析 'name' 表
            count = struct.unpack('>H', data[name_offset + 2 : name_offset + 4])[0]
            string_off = struct.unpack('>H', data[name_offset + 4 : name_offset + 6])[0]

            font_names = {}
            for i in range(count):
                rec = name_offset + 6 + i * 12
                platform_id = struct.unpack('>H', data[rec : rec + 2])[0]
                name_id = struct.unpack('>H', data[rec + 6 : rec + 8])[0]
                length = struct.unpack('>H', data[rec + 8 : rec + 10])[0]
                offset = struct.unpack('>H', data[rec + 10 : rec + 12])[0]

                if name_id == 1:  # Family Name
                    start = name_offset + string_off + offset
                    name_bytes = data[start : start + length]
                    if platform_id == 3:  # Windows (UTF-16BE)
                        font_names['win'] = name_bytes.decode('utf-16-be', errors='ignore').strip()
                    elif platform_id == 1:  # Mac (MacRoman/ASCII)
                        font_names['mac'] = name_bytes.decode('mac_roman', errors='ignore').strip()

            if 'win' in font_names and font_names['win']:
                return font_names['win']
            if 'mac' in font_names and font_names['mac']:
                return font_names['mac']

        except Exception as e:
            print(f"解析字体名称失败: {e}")

        # 回退到文件名
        return os.path.splitext(os.path.basename(font_path))[0]

    def replace_font(self, font_path, progress_callback=None, *, ui_scale=1.0):
        from . import flash_diagnostics
        from .diagnostic_bundle import error_details
        stage = 'validate_paths'
        flash_diagnostics.record('font_replace_started', extension=Path(font_path).suffix.lower(), ui_scale=ui_scale)
        try:
            self.validate_paths(font_path)
            stage = 'read_font_family'
            font_name = self.extract_font_name(font_path)
            font_filename = self.installed_font_filename(font_path)
            fonts_dir = self.get_fonts_directory()
            global_conf_path = self.get_global_conf_path()
            stage = 'backup_originals'
            originals = ResourceOriginals(Path(fonts_dir).parents[3], 'font')
            paths = [Path(fonts_dir) / font_filename, Path(fonts_dir) / 'fonts.conf', Path(global_conf_path)]
            with originals.replacing(paths):
                # 步骤1: 准备fonts目录
                if progress_callback:
                    progress_callback("准备fonts目录...")
                os.makedirs(fonts_dir, exist_ok=True)

                # 步骤2: 复制字体文件
                if progress_callback:
                    progress_callback("复制字体文件...")
                stage = 'copy_font'
                self.copy_font_file(font_path, fonts_dir)

                # 步骤3: 创建fonts.conf文件
                if progress_callback:
                    progress_callback("创建fonts.conf文件...")
                stage = 'write_fonts_conf'
                self.create_fonts_conf(fonts_dir, font_name, font_filename, ui_scale)

                # 步骤4: 更新42-repl-global.conf文件
                if progress_callback:
                    progress_callback("更新全局配置文件...")
                stage = 'write_global_conf'
                self.update_global_conf(global_conf_path, font_name, ui_scale)

            if progress_callback:
                progress_callback("字体替换完成！")

            flash_diagnostics.record('font_replace_succeeded', extension=Path(font_path).suffix.lower(), ui_scale=ui_scale)
            return {
                "success": True,
                "font_name": font_name,
                "font_filename": font_filename
            }

        except Exception as e:
            flash_diagnostics.record('font_replace_failed', **error_details(e, stage=stage))
            if progress_callback:
                progress_callback("操作失败")
            return {
                "success": False,
                "error": str(e)
            }
