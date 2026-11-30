"""Optional KillConfirm 5.0 control client; GSI remains a single native feed.

No HTTP listener, GSI forwarding, preview/test POST, or control-token storage.
The external service receives events from its own existing CS2 configuration.
"""
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit

import requests
from PySide6.QtCore import QObject, Signal

from .diagnostic_bundle import error_details
from .flash_diagnostics import record

CONFIG_KEY = 'killconfirm_binding'
PROTOCOL = 'killconfirm-v5'
REQUIRED_DATA = ('provider', 'map', 'round', 'bomb', 'player_id', 'player_state',
                 'player_weapons', 'player_match_stats')


class BindingError(ValueError):
    pass


def is_bound(config_manager):
    value = config_manager.get(CONFIG_KEY, {}) if config_manager else {}
    return (isinstance(value, dict) and value.get('enabled') is True
            and value.get('protocol') == PROTOCOL)


def owns_kills(config_manager):
    bridge = getattr(config_manager, 'killconfirm_bridge', None)
    return is_bound(config_manager) and (bridge is None or bridge.external_active is not False)


def reserved_port(config_manager):
    value = config_manager.get(CONFIG_KEY, {}) if is_bound(config_manager) else {}
    port = value.get('port')
    return port if type(port) is int and 1024 <= port <= 65535 else None


def discover_state_dirs():
    packages = Path(os.environ.get('LOCALAPPDATA', '')) / 'Packages'
    return sorted(path for path in packages.glob('KillConfirmGameBar.Overlay_*/LocalState')
                  if (path / 'service-auth-token.txt').is_file())


def state_port(state_dir, default=10087):
    try:
        value = int((Path(state_dir) / 'widget_port.txt').read_text(encoding='utf-8').strip())
        return value if 1024 <= value <= 65535 else default
    except (OSError, ValueError):
        return default


def _port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise BindingError('端口必须为 1024～65535 的整数。')
    return port


def _parse_cfg(text):
    # Valve KeyValues, including comments and escaped quotes. Never count a URI
    # in a comment as a second GSI destination.
    tokens = re.findall(r'//[^\r\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s{}"]+', text)
    tokens = [token for token in tokens if not token.startswith('//')]
    index = 0

    def value(token):
        return re.sub(r'\\(["\\])', r'\1', token[1:-1]) if token.startswith('"') else token

    def mapping(nested=False):
        nonlocal index
        result = {}
        while index < len(tokens):
            key = tokens[index]
            index += 1
            if key == '}':
                if not nested:
                    raise ValueError('Unexpected closing brace')
                return result
            if key == '{' or index == len(tokens):
                raise ValueError('Missing key/value')
            key = value(key).lower()
            token = tokens[index]
            index += 1
            if key in result or token == '}':
                raise ValueError('Duplicate key or missing value')
            result[key] = mapping(True) if token == '{' else value(token)
        if nested:
            raise ValueError('Unclosed block')
        return result

    result = mapping()
    if len(result) != 1 or not isinstance(next(iter(result.values())), dict):
        raise ValueError('Expected one GSI configuration')
    return next(iter(result.values()))


def validate_gsi_configs(game_root, port):
    folder = Path(game_root) / 'game/csgo/cfg'
    if not game_root or not folder.is_dir():
        raise BindingError('请先在工具箱主页设置有效的 CS2 安装路径。')
    matches = []
    for path in folder.glob('gamestate_integration_*.cfg'):
        text = ''
        try:
            if path.stat().st_size > 256 * 1024:
                raise ValueError('GSI cfg is too large')
            text = path.read_text(encoding='utf-8-sig')
            cfg = _parse_cfg(text)
        except (OSError, UnicodeError, ValueError) as error:
            # A broken config might still reach the same destination. Fail
            # visibly instead of silently assuming it cannot duplicate events.
            if 'killconfirm' in path.name.lower():
                raise BindingError('KillConfirm 的 GSI 配置无法读取，请在外部工具中重新安装 GSI 配置。') from error
            if re.search(r':\s*' + str(port) + r'\b', text):
                raise BindingError('存在无法解析的同端口 GSI 配置，请先检查游戏 cfg 目录。') from error
            continue
        try:
            uri = urlsplit(cfg.get('uri', ''))
            same_port = uri.port == port and uri.hostname in ('127.0.0.1', 'localhost', '::1')
        except (TypeError, ValueError):
            continue
        if same_port:
            matches.append((cfg, uri))
    if len(matches) != 1:
        if matches:
            raise BindingError('发现多份 GSI 配置指向 KillConfirm，可能重复触发。请在游戏 cfg 目录只保留一份该工具配置。')
        raise BindingError('未找到该端口的 KillConfirm GSI 配置。请先在 KillConfirm 5.0 中安装 GSI 配置，再重启 CS2。')
    cfg, uri = matches[0]
    auth, data = cfg.get('auth'), cfg.get('data')
    if (uri.scheme != 'http' or uri.hostname not in ('127.0.0.1', 'localhost')
            or uri.path not in ('', '/') or uri.query or uri.fragment
            or uri.username or uri.password or not isinstance(auth, dict)
            or auth.get('token') != 'killconfirm' or not isinstance(data, dict)
            or any(data.get(key) != '1' for key in REQUIRED_DATA)):
        raise BindingError('KillConfirm GSI 配置的认证或数据字段不完整，请在外部工具中重新安装配置。')


def probe_binding(port, state_dir, game_root, toolkit_port):
    _port(port)
    if port == toolkit_port:
        raise BindingError('绑定端口与工具箱 GSI 端口相同，请先在 KillConfirm 中更换端口。')
    state = Path(state_dir)
    token_file = state / 'service-auth-token.txt'
    try:
        if token_file.stat().st_size > 1024:
            raise ValueError('Invalid token size')
        token = token_file.read_text(encoding='utf-8').strip()
        if not re.fullmatch(r'[0-9a-fA-F]{32,512}', token):
            raise ValueError('Invalid token format')
    except (OSError, ValueError) as error:
        raise BindingError('未找到有效的本机控制令牌，请启动 KillConfirm 5.0，并选择其 LocalState 目录。') from error
    validate_gsi_configs(game_root, port)
    with requests.Session() as session:
        session.trust_env = False
        session.headers['x-killconfirm-token'] = token

        def get(path):
            try:
                with session.get(f'http://127.0.0.1:{port}{path}', timeout=(.5, 1.5),
                                 allow_redirects=False, stream=True) as response:
                    if response.status_code == 401:
                        raise BindingError('KillConfirm 授权失效，请重新选择当前工具的 LocalState 目录。')
                    if response.status_code != 200:
                        raise BindingError('KillConfirm 接口返回异常，请确认使用 5.0 版本并重新启动该工具。')
                    content = response.raw.read(16385, decode_content=True)
                    if len(content) > 16384:
                        raise BindingError('服务响应超出预期大小，未绑定。')
                    result = json.loads(content)
                    if not isinstance(result, dict):
                        raise ValueError('Expected object')
                    return result
            except (requests.RequestException, OSError, ValueError) as error:
                if isinstance(error, BindingError):
                    raise
                raise BindingError('无法连接 KillConfirm 5.0，请先启动该工具并核对端口。') from error

        health = get('/health')
        if health.get('ok') is not True or health.get('service') != 'kill-confirm-gamebar':
            raise BindingError('该端口不是预期的 KillConfirm 服务，未绑定。')
        if get('/port').get('port') != port:
            raise BindingError('KillConfirm 报告的端口与所选端口不一致，未绑定。')
        gsi = get('/gsi-status')
    return {'protocol': PROTOCOL, 'port': port, 'state_dir': str(state),
            'gsi_posts': gsi.get('posts', 0), 'last_post_age_ms': gsi.get('last_post_age_ms')}


def external_port_open(binding):
    ports = {binding.get('port'), state_port(binding.get('state_dir', ''), binding.get('port'))}
    for port in ports:
        if type(port) is int and 1024 <= port <= 65535:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
                connection.settimeout(.3)
                if connection.connect_ex(('127.0.0.1', port)) == 0:
                    return True
    return False


class KillConfirmBridge(QObject):
    status_changed = Signal(str)
    ownership_changed = Signal(bool)
    busy_changed = Signal(bool)
    binding_offered = Signal(str)
    _result = Signal(int, str, object, object)
    _process_state = Signal(bool)

    def __init__(self, config_manager, port_provider=None, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.port_provider = port_provider or (lambda: config_manager.get('gsi_port', 3000))
        self.busy = False
        self.external_active = None
        self.status = '已绑定：由 KillConfirm 接管击杀图标和击杀音效。' if owns_kills(config_manager) else '尚未绑定 KillConfirm。'
        self._generation = 0
        self._closed = False
        self._process_running = None
        self._watch_stop = threading.Event()
        self._watching = False
        self._automatic_job = None
        self._auto_attempts = 0
        self._auto_retry_at = None
        self._result.connect(self._finish)
        self._process_state.connect(self._poll_process_state)

    def start_watching(self):
        if self._watching or self._closed:
            return
        self._watching = True

        def watch():
            from .launch_manager import LaunchManager
            while not self._watch_stop.is_set():
                try:
                    running = LaunchManager._is_process_running('cskillconfirm.exe')
                    self._process_state.emit(running)
                except (OSError, RuntimeError, AttributeError):
                    break
                self._watch_stop.wait(.75)

        threading.Thread(target=watch, name='killconfirm-process-watch', daemon=True).start()

    def _poll_process_state(self, running):
        if self._closed:
            return
        changed = running != self._process_running
        self._process_running = running
        previous_owner = owns_kills(self.config_manager)
        self.external_active = bool(running)
        current_owner = owns_kills(self.config_manager)
        if previous_owner != current_owner:
            self.ownership_changed.emit(current_owner)
        if not running:
            if changed:
                self.cancel()
                if is_bound(self.config_manager):
                    self._set_status('KillConfirm 已退出，已恢复内置配置；未配置时保持 CS2 默认图标和音效。')
            return
        if not changed:
            if (not is_bound(self.config_manager) and not self.busy
                    and self.config_manager.get('killconfirm_auto_bind', False)
                    and self._auto_retry_at is not None and time.monotonic() >= self._auto_retry_at):
                self.try_auto_bind(reset=False)
            return
        if is_bound(self.config_manager):
            binding = self.config_manager.get(CONFIG_KEY, {})
            if binding.get('state_dir') and binding.get('port'):
                self.request('bind', state_port(binding['state_dir'], binding['port']),
                             binding['state_dir'], self.config_manager.get('steam_path', ''))
            return
        if self.config_manager.get('killconfirm_auto_bind', False):
            self.try_auto_bind()
        else:
            self.binding_offered.emit('检测到 KillConfirm 正在运行，是否接管击杀图标和击杀音效？')

    def try_auto_bind(self, reset=True):
        if self.busy or self._closed or is_bound(self.config_manager):
            return
        if reset:
            self._auto_attempts = 0
        self._auto_attempts += 1
        self._auto_retry_at = None
        saved = self.config_manager.get(CONFIG_KEY, {}) or {}
        folders = discover_state_dirs()
        folder = saved.get('state_dir') or (str(folders[0]) if len(folders) == 1 else '')
        if not folder:
            self._schedule_auto_retry('请手动选择 KillConfirm 的本机 LocalState 授权目录完成绑定。')
            return
        self._automatic_job = self._generation + 1
        self.request('bind', state_port(folder, saved.get('port') or 10087), folder,
                     self.config_manager.get('steam_path', ''))

    def _schedule_auto_retry(self, message):
        if self._auto_attempts < 5 and self._process_running is not False:
            self._auto_retry_at = time.monotonic() + 1
            self._set_status('等待 KillConfirm 启动就绪，将短暂重试…')
        else:
            self._auto_retry_at = None
            self._set_status('自动绑定未完成：' + message)
            self.binding_offered.emit(self.status)

    def cancel_auto_binding(self):
        self._auto_retry_at = None
        if self.busy and self._automatic_job == self._generation:
            self.cancel()

    def request(self, action, port=None, state_dir='', game_root=''):
        if self.busy or self._closed:
            return
        if action not in ('bind', 'check', 'unbind'):
            raise ValueError('Unknown KillConfirm operation')
        self._generation += 1
        generation = self._generation
        toolkit_port = self.port_provider()
        old = dict(self.config_manager.get(CONFIG_KEY, {}) or {})
        self.busy = True
        self.busy_changed.emit(True)
        self._set_status('正在后台检查 KillConfirm…')

        def run():
            result, error = None, None
            try:
                if action == 'unbind':
                    if external_port_open(old):
                        raise BindingError('请先完全退出 KillConfirm，再解除绑定，以免内置与外部效果同时触发。')
                    result = {}
                else:
                    result = probe_binding(port, state_dir, game_root, toolkit_port)
            except Exception as caught:
                error = str(caught) if isinstance(caught, BindingError) else '检查失败，请导出日志反馈。'
                record('killconfirm_binding_failed', operation=action, **error_details(caught))
            try:
                self._result.emit(generation, action, result, error)
            except RuntimeError:
                pass  # The window may already have been destroyed on exit.

        threading.Thread(target=run, name='killconfirm-probe', daemon=True).start()

    def _finish(self, generation, action, result, error):
        if self._closed or generation != self._generation:
            return
        self.busy = False
        self.busy_changed.emit(False)
        if self._automatic_job == generation and not self.config_manager.get('killconfirm_auto_bind', False):
            self._set_status('自动绑定已关闭，此次检查结果未应用。')
            return
        if not error and action != 'unbind' and result['port'] == self.port_provider():
            error = '检查期间工具箱 GSI 端口发生变化，端口冲突，未绑定。'
        if error:
            self._set_status(error + ('（原绑定继续保留）' if owns_kills(self.config_manager) else ''))
            if self._automatic_job == generation:
                self._schedule_auto_retry(error)
            return
        if action == 'bind':
            if not self._save_binding({key: result[key] for key in ('protocol', 'port', 'state_dir')} | {'enabled': True}):
                return
            self.external_active = True
            self.ownership_changed.emit(True)
            record('killconfirm_bound', port=result['port'], native_gsi=True)
        elif action == 'unbind':
            if not self._save_binding({}):
                return
            self.ownership_changed.emit(False)
            record('killconfirm_unbound')
            self._set_status('已解除绑定，恢复工具箱原有击杀设置。')
            return
        received = '已收到游戏数据' if result['gsi_posts'] else '等待游戏数据；若刚安装 GSI，请重启 CS2'
        self._set_status(f'连接正常，端口 {result["port"]}；{received}。')

    def _save_binding(self, value):
        previous = self.config_manager.get(CONFIG_KEY)
        try:
            self.config_manager.set(CONFIG_KEY, value)
            return True
        except Exception as error:
            # ConfigManager.set mutates memory before saving; do not grant
            # ownership when persistence failed.
            values = getattr(self.config_manager, 'config', None)
            if isinstance(values, dict):
                if previous is None:
                    values.pop(CONFIG_KEY, None)
                else:
                    values[CONFIG_KEY] = previous
            record('killconfirm_binding_save_failed', **error_details(error))
            self._set_status('绑定信息保存失败，原绑定未改变。请检查数据目录权限或导出日志。')
            return False

    def _set_status(self, text):
        self.status = text
        self.status_changed.emit(text)

    def close(self):
        self._closed = True
        self._watch_stop.set()
        self._generation += 1

    def cancel(self):
        self._auto_retry_at = None
        if not self.busy:
            return
        self._generation += 1
        self.busy = False
        self.busy_changed.emit(False)
        self._set_status('检查已取消；原绑定状态未改变。')
