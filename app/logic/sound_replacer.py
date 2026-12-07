import os
import shutil
import re
from pathlib import Path
from .resource_originals import ResourceOriginals

class SoundReplacer:
    def __init__(self, steam_path, logger=None):
        self.steam_path = steam_path
        self.logger = logger

    def _log(self, message):
        if self.logger:
            self.logger.info(message)
        else:
            print(message)

    def replace_sound(self, sound_file_path):
        if not self.steam_path:
            return {"success": False, "error": "Steam 路径未提供。"}
        
        try:
            file_name_with_ext = os.path.basename(sound_file_path)
            if (not file_name_with_ext or any(ord(char) < 32 or char == '"'
                                              for char in file_name_with_ext)):
                return {"success": False, "error": "音效文件名包含无效字符，请重命名后再试。"}
            if not os.path.isfile(sound_file_path):
                return {"success": False, "error": "音效文件不存在或不是普通文件。"}
            file_name_no_ext = os.path.splitext(file_name_with_ext)[0]

            originals = ResourceOriginals(self.steam_path, 'sound')
            paths = [Path(self.steam_path) / 'game/csgo/cfg' / name for name in ('op.cfg', 'autoexec.cfg')]
            paths.append(Path(self.steam_path) / 'game/csgo/sounds/customsounds' / file_name_with_ext)
            with originals.replacing(paths):
                # 创建 customsounds 文件夹
                custom_sounds_dir = os.path.join(self.steam_path, "game", "csgo", "sounds", "customsounds")
                os.makedirs(custom_sounds_dir, exist_ok=True)
                self._log(f"已确认文件夹存在：{custom_sounds_dir}")

                # 复制文件
                destination_path = os.path.join(custom_sounds_dir, file_name_with_ext)
                shutil.copy2(sound_file_path, destination_path)
                self._log(f"已将文件 '{file_name_with_ext}' 复制到 '{destination_path}'")

                # 创建 op.cfg
                cfg_dir = os.path.join(self.steam_path, "game", "csgo", "cfg")
                os.makedirs(cfg_dir, exist_ok=True)
                op_cfg_path = os.path.join(cfg_dir, "op.cfg")
                # Source 2 (CS2) 需要带 sounds 前缀，且通常建议带上 .vsnd_c 后缀
                cfg_content = f'sleep 3\nstopsound\nplay "sounds/customsounds/{file_name_with_ext}"\n'
                with open(op_cfg_path, "w", encoding='utf-8') as f:
                    f.write(cfg_content)
                self._log(f"已创建并写入 op.cfg 文件：{op_cfg_path}")

                # 修改 autoexec.cfg
                autoexec_path = os.path.join(cfg_dir, "autoexec.cfg")
                exec_line = "exec op"
            
                lines = []
                if os.path.exists(autoexec_path):
                    with open(autoexec_path, "r", encoding='utf-8') as f:
                        lines = f.readlines()
            
                lines = [line for line in lines if not re.fullmatch(r'\s*exec(?:_async)?\s+"?op(?:\.cfg)?"?\s*;?\s*(?://.*)?', line.strip(), re.I)]
                lines.insert(0, exec_line + "\n")

                with open(autoexec_path, "w", encoding='utf-8') as f:
                    f.writelines(lines)

                self._log(f"已成功将 '{exec_line}' 插入到 '{autoexec_path}' 的第一行。")
            return {"success": True, "sound_name": file_name_no_ext}

        except Exception as e:
            self._log(f"替换音效时发生错误：{e}")
            return {"success": False, "error": str(e)}

    def restore_sound(self):
        if not self.steam_path:
            return {"success": False, "error": "Steam 路径未提供。"}
        return ResourceOriginals(self.steam_path, 'sound').restore()
