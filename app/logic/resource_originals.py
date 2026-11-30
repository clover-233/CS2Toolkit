"""Persistent originals, scoped to one CS2 installation and resource type."""
from contextlib import contextmanager
import json
import os
import shutil
from pathlib import Path
import tempfile
import uuid

from .replacement_backup import ReplacementBackup


class ResourceOriginals:
    def __init__(self, game_root, kind):
        if kind not in ('video', 'start_button', 'font', 'sound'):
            raise ValueError('Unknown resource type')
        self.game = Path(os.path.abspath(game_root))
        self.kind = kind
        self.root = self.game / '.cs2toolkit-resource-backups' / kind
        self.marker = self.root / 'active.json'
        self._check_path(self.marker)

    def _check_path(self, path):
        path = Path(os.path.abspath(path))
        if self.game not in path.parents:
            raise ValueError('Resource path is outside the game installation')
        for part in (path, *path.parents):
            if part.is_symlink() or (part.exists() and getattr(part.lstat(), 'st_file_attributes', 0) & 0x400):
                raise ValueError('Resource paths cannot contain links or junctions')
        return path

    def _target(self, path):
        path = self._check_path(path)
        rel = path.relative_to(self.game).as_posix()
        allowed = False
        if self.kind == 'video':
            allowed = rel in {'game/csgo/panorama/videos/' + name for name in (
                'intro.webm', 'intro720p.webm', 'intro-perfectworld.webm', 'intro-perfectworld720p.webm')}
        elif self.kind == 'start_button':
            allowed = rel == 'game/csgo/panorama/videos/linemap.webm'
        elif self.kind == 'font':
            allowed = (path.parent == self.game / 'game/csgo/panorama/fonts'
                       or rel == 'game/core/panorama/fonts/conf.d/42-repl-global.conf')
        else:
            allowed = (path.parent == self.game / 'game/csgo/sounds/customsounds'
                       or rel in ('game/csgo/cfg/op.cfg', 'game/csgo/cfg/autoexec.cfg'))
        if not allowed:
            raise ValueError('Unexpected resource target in backup')
        return path

    def _validate(self, backup):
        # Validate every record before writing any target. A damaged later file
        # must not leave half of the game restored.
        for entry in backup._entries.values():
            self._target(entry['path'])
            if type(entry.get('existed')) is not bool:
                raise ValueError('Invalid original existence record')
            if not entry['existed'] and (entry.get('backup_path') is not None or entry.get('sha256') is not None):
                raise ValueError('Invalid absent original record')
            if entry.get('existed'):
                source = backup._backup_file_path(entry['backup_path'])
                self._check_path(source)
                if not source.is_file() or backup._sha256(source) != entry.get('sha256'):
                    raise ValueError('原文件备份缺失或校验失败，未执行还原')

    def load(self):
        if not self.marker.exists():
            return None
        document = json.loads(self.marker.read_text(encoding='utf-8'))
        name = document['directory']
        if not isinstance(name, str) or Path(name).name != name or name in ('.', '..'):
            raise ValueError('Invalid original backup directory')
        manifest = self._check_path(self.root / name / 'manifest.json')
        backup = ReplacementBackup.from_manifest(manifest)
        if backup.operation != 'originals' or not backup._entries:
            raise ValueError('Invalid original backup manifest')
        self._validate(backup)
        return backup

    def prepare(self, paths):
        paths = [self._target(path) for path in paths]
        backup = self.load()
        if backup is None:
            backup = ReplacementBackup(self.root, 'originals')
        for path in paths:
            backup.snapshot_file(path)
        # Persist originals before the first game write, including later newly
        # introduced filenames. snapshot_file never overwrites an earlier entry.
        backup.commit()
        temporary = self.root / (uuid.uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps({'directory': backup.operation_dir.name}), encoding='utf-8')
            os.replace(temporary, self.marker)
        finally:
            temporary.unlink(missing_ok=True)
        return backup

    def restore(self):
        try:
            backup = self.load()
            if backup is None:
                return {'success': False, 'missing_backup': True,
                        'error': '未找到替换前的原文件备份；已保留当前文件。旧版丢失的原文件请通过 Steam 验证游戏完整性恢复。'}
            with self._rollback(list(backup._entries)):
                backup.restore()
                self.marker.unlink()
            return {'success': True, 'message': '已从备份恢复替换前的原文件'}
        except Exception as error:
            return {'success': False, 'error': str(error)}

    @contextmanager
    def _rollback(self, paths):
        self.root.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix='transaction-', dir=self.root))
        keep = False
        try:
            rollback = ReplacementBackup(directory, 'rollback')
            for path in paths:
                rollback.snapshot_file(self._target(path))
            rollback.commit()
            try:
                yield
            except Exception:
                try:
                    rollback.restore()
                except Exception as error:
                    keep = True
                    raise RuntimeError(f"恢复失败，事务备份已保留：{rollback.manifest_path}") from error
                raise
        finally:
            if not keep:
                # This is only our freshly created, validated transaction path.
                # Cleanup failure cannot undo a completed restore or retire its
                # active marker and then falsely report that restore failed.
                try:
                    self._check_path(directory)
                    if directory.parent.resolve() != self.root.resolve():
                        raise ValueError('Unexpected transaction directory')
                    shutil.rmtree(directory)
                except OSError:
                    pass

    @contextmanager
    def replacing(self, paths):
        self.prepare(paths)
        with self._rollback(paths):
            yield


def restore_game_resources(game_root, config):
    """Restore active backups and legacy selections; never guess originals."""
    from .steam_utils import SteamUtils
    from .video_replacer import VideoReplacer
    from .font_replacer import FontReplacer
    from .sound_replacer import SoundReplacer
    selected = [kind for kind in ('video', 'start_button', 'font', 'sound')
                if config.get('current_' + kind) or config.get('current_' + kind + '_path')]
    if not game_root or not Path(game_root).is_dir():
        return ['CS2 路径无效，无法还原已替换资源'] if selected else []
    library = SteamUtils.extract_steam_library_from_cs2_path(str(game_root))
    errors = []
    for kind, label in (('video', '开屏动画'), ('start_button', '开始按钮背景'),
                        ('font', '字体'), ('sound', '启动音效')):
        try:
            originals = ResourceOriginals(game_root, kind)
            if kind not in selected and not originals.marker.exists():
                continue
            if kind != 'sound' and not library:
                raise ValueError('无法识别 Steam 库目录')
            replacer = {'video': VideoReplacer, 'start_button': VideoReplacer, 'font': FontReplacer,
                        'sound': SoundReplacer}[kind](str(game_root) if kind == 'sound' else library)
            result = getattr(replacer, 'restore_' + kind)()
            if not result.get('success'):
                errors.append(label + '：' + result.get('error', '恢复失败'))
            else:
                # A later retry must not request a second restore for an already
                # restored resource whose active backup was retired.
                for key in ('current_' + kind, 'current_' + kind + '_path'):
                    if isinstance(config, dict):
                        config.pop(key, None)
                    else:
                        config.set(key, '')
        except Exception as error:
            errors.append(label + '：' + str(error))
    return errors
