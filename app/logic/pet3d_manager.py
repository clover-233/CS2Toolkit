"""Runtime manager for the 3D desktop pet.

Owns the offscreen renderer, the frame timer, the hotkey poller and the two
overlay windows, and decides which animation is showing.  Inputs are:

* an idle animation that loops whenever nothing else is happening;
* key bindings (press/release, optional looping) that override the idle pose;
* GSI events (kill, death, flashed, low health, round start) that play once.

An action marked "not interruptible" keeps the pet on screen until it finishes.
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap

from app.logic.hotkey_manager import HotkeyPoller
from app.logic.target_media_controller import game_in_foreground
from app.logic.flash_diagnostics import record
from app.logic.pet3d import keys as pet_keys
from app.logic.pet3d import models_store
from app.logic.pet3d.renderer import Pet3DRenderer, RendererError
from app.ui.pet3d_overlay import Pet3DCaptureWindow, Pet3DOverlay

CONFIG_KEY = 'pet3d'

DEFAULT_CONFIG = {
    'enabled': False,
    'model': '',
    'idle_animation': '',
    'zoom': 1.0,
    'vertical_offset': 0.0,
    'fps': 30,
    'size': 260,
    'offset_x': 50,
    'offset_y': 50,
    'display_mode': 'game',
    'show_globally': False,
    'preview_loop': False,
    'outline_mode': 2,     # 0 = 无, 1 = 轮廓模式, 2 = 线条模式
    'outline_width': 100.0,  # 线条粗细百分比 10-300
    'transition_ms': 220,  # 动作切换的交叉淡化时长（毫秒，0 = 立即切换）
    'supersample': 2.0,    # 超采样倍数，靠降采样消除锯齿
    'bindings': [],
    'events': [],
}

# Upper bound for the offscreen buffer: bigger adds cost without visible gain.
_MAX_RENDER_SIZE = 1024
_MAX_DISPLAY_SIZE = 1200


def _clamp_float(value, low, high, fallback):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    return float(min(max(number, low), high))

EVENT_ANIMATION_KEYS = ('kill', 'death', 'flashed', 'low_health', 'round_start', 'normal')


class Pet3DManager(QObject):
    """Glue between configuration, GSI updates and the rendered pet window."""

    statusMessage = Signal(str, bool)   # (message, is_error)

    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager

        self.renderer = Pet3DRenderer()
        self.overlay = Pet3DOverlay()
        self.capture_window = Pet3DCaptureWindow()

        self._config = dict(DEFAULT_CONFIG)
        self._model_file = ''
        self._render_size = 0
        self._display_size = 0
        self._display_physical = 0
        self._device_ratio = 1.0
        self._active_override = None      # (animation, loop, interruptible, source)
        self._active_key = ''
        # 仍按住的按键，按按下顺序排列；松开时用它决定回落到哪个动作
        self._held_keys = []
        self._previewing = False
        self._editing = False
        self._last_tick = 0.0
        self._gsi_state = None
        self._foreground_active = False

        self.hotkeys = HotkeyPoller(parent=self)
        self.hotkeys.pressed.connect(self._on_key_pressed)
        self.hotkeys.released.connect(self._on_key_released)

        self._frame_timer = QTimer(self)
        self._frame_timer.setTimerType(_precise())
        self._frame_timer.timeout.connect(self._on_frame)

        # Keep only this inexpensive check alive while the game is in background.
        self._foreground_timer = QTimer(self)
        self._foreground_timer.setInterval(500)
        self._foreground_timer.timeout.connect(self._on_foreground_check)

        self._reload_config()
        # 启用状态以本对象为准：设置控件持有的是加载时快照，若每次都跟着配置走，
        # 控件写回旧快照就会让桌宠凭空消失。
        self._enabled = bool(self._config.get('enabled'))

    # ------------------------------------------------------------------ config
    def _reload_config(self):
        stored = self.config_manager.get(CONFIG_KEY, {})
        config = dict(DEFAULT_CONFIG)
        if isinstance(stored, dict):
            config.update(stored)
        self._config = config

    def refresh_config(self):
        """Re-apply configuration after the settings page changed something."""
        self._reload_config()

        size = int(self._config.get('size') or 260)
        self.overlay.set_size(size)
        self.overlay.set_position(int(self._config.get('offset_x') or 0),
                                  int(self._config.get('offset_y') or 0))
        self.capture_window.set_size(size)

        fps = max(15, min(60, int(self._config.get('fps') or 30)))
        self._frame_timer.setInterval(max(16, int(1000 / fps)))

        monitor = self._enabled and self._game_mode() and not self._previewing and not self._editing
        self._foreground_active = self._check_game_foreground() if monitor else True
        if monitor:
            self._foreground_timer.start()
        else:
            self._foreground_timer.stop()

        self._apply_hotkey_bindings()

        if not self._runtime_allowed():
            self._stop_rendering()
            return

        if not self._ensure_model_loaded():
            return

        self._apply_display_mode()
        self._apply_camera()
        self._apply_playback()
        if self._previewing and self._active_override is not None:
            action = self._active_override
            loop = bool(self._config.get('preview_loop'))
            # Changing this option must not rewind an in-progress preview.
            self.renderer.set_animation(action[0], loop=loop)
            self._active_override = (action[0], loop, True, 'preview')
        self._apply_idle_animation()

        if not self._frame_timer.isActive():
            self._last_tick = time.monotonic()
            self._frame_timer.start()

    def _store_config(self, config: dict):
        """Persist without dropping keys this object does not own.

        ``_config`` is only the flat working set; the stored dict also holds the
        profile list, so writing it wholesale would erase every other profile.
        """
        try:
            stored = self.config_manager.get(CONFIG_KEY, {})
        except Exception:
            stored = {}
        merged = dict(stored) if isinstance(stored, dict) else {}
        merged.update(config or {})
        try:
            self.config_manager.set(CONFIG_KEY, merged)
        except Exception:
            pass

    def set_enabled(self, enabled: bool):
        self._enabled = bool(enabled)
        if not self._enabled:
            # Explicit shutdown cancels an outstanding settings-page preview.
            self._previewing = False
            self._editing = False
            self.overlay.set_edit_mode(False)
        config = dict(self._config)
        config['enabled'] = bool(enabled)
        self._config = config
        self._store_config(config)
        self.refresh_config()

    def apply_external_config(self):
        """配置被整体替换后调用（启动、导入配置）：此时以配置里的启用状态为准。"""
        self._reload_config()
        self._enabled = bool(self._config.get('enabled'))
        if not self._enabled:
            self._previewing = False
            self._editing = False
            self.overlay.set_edit_mode(False)
        self.refresh_config()

    def set_edit_mode(self, enabled: bool):
        enabled = bool(enabled)
        if self._editing and not enabled:
            self.save_position()
        self._editing = enabled
        self.overlay.set_edit_mode(enabled)
        self.refresh_config()
        record('pet3d_edit_mode', enabled=enabled, model=self._config.get('model', ''))
        if self._runtime_allowed() and self.renderer.scene is not None:
            self._render_once()

    def save_position(self):
        config = dict(self._config)
        config['offset_x'] = int(self.overlay.offset_x)
        config['offset_y'] = int(self.overlay.offset_y)
        self._config = config
        self._store_config(config)

    # ------------------------------------------------------------------ model
    def _resolve_model_path(self) -> str:
        name = (self._config.get('model') or '').strip()
        path = models_store.model_path(name)
        if path:
            return path
        # Fall back to the first available model so the pet still shows up.
        available = models_store.list_models()
        if not available:
            return ''
        self._config['model'] = available[0]
        return models_store.model_path(available[0])

    def _ensure_model_loaded(self) -> bool:
        path = self._resolve_model_path()
        if not path:
            self.statusMessage.emit('未找到可用的 .glb 模型，请先导入模型', True)
            self._stop_rendering()
            return False

        # Supersample: render larger than the window and let Qt downsample with a
        # smooth filter. This is what removes the staircase edges; the reference
        # tool uses the same 2x approach. The buffer is sized in *physical* pixels
        # so a 125%/150% display scale does not soften the pet.
        display_size = max(64, min(int(self._config.get('size') or 260), _MAX_DISPLAY_SIZE))
        scale = _clamp_float(self._config.get('supersample'), 1.0, 3.0, 2.0)
        ratio = float(self.overlay.devicePixelRatioF() or 1.0)
        physical = max(64, int(round(display_size * ratio)))
        internal = int(min(max(physical * scale, 256), _MAX_RENDER_SIZE))
        self._render_size = internal
        self._display_size = display_size
        self._display_physical = physical
        self._device_ratio = ratio

        if path == self._model_file and self.renderer.scene is not None:
            self.renderer.resize(internal, internal)
            self._apply_outline()
            return True

        try:
            self.renderer.load(path, internal, internal)
        except RendererError as exc:
            self._model_file = ''
            self.statusMessage.emit(str(exc), True)
            self._stop_rendering()
            return False

        self._apply_outline()
        self._model_file = path
        self._active_override = None
        self._ensure_idle_animation()
        self.statusMessage.emit('已加载模型：%s' % os.path.basename(path), False)
        return True

    def _apply_outline(self):
        """Push the outline style into the renderer (无 / 轮廓模式 / 线条模式)."""
        try:
            mode = int(self._config.get('outline_mode', 2))
        except (TypeError, ValueError):
            mode = 2
        if mode not in (0, 1, 2):
            mode = 2
        percent = _clamp_float(self._config.get('outline_width'), 10.0, 300.0, 100.0)
        scale = _clamp_float(self._config.get('supersample'), 1.0, 3.0, 2.0)
        try:
            self.renderer.set_outline(mode, percent, scale)
        except Exception:
            pass

    def _ensure_idle_animation(self):
        """Pick an idle animation when the config has none.

        Without this the pet sits in its bind pose, which reads as "the animations
        were not loaded" even though they were parsed fine.
        """
        if (self._config.get('idle_animation') or '').strip():
            return
        names = self.renderer.animation_names
        if not names:
            return

        chosen = ''
        # Prefer a weapon-ready formation idle, then any idle, then the first clip.
        for pattern in ('formation_idle', 'idle'):
            for name in names:
                if pattern in name.lower():
                    chosen = name
                    break
            if chosen:
                break
        if not chosen:
            chosen = names[0]

        config = dict(self._config)
        config['idle_animation'] = chosen
        self._config = config
        self._store_config(config)

    # ------------------------------------------------------------------ display
    def _game_mode(self):
        return ((self._config.get('display_mode') or 'game') != 'capture'
                and not self._config.get('show_globally', False))

    @staticmethod
    def _check_game_foreground():
        try:
            return bool(game_in_foreground())
        except Exception:
            return False

    def _runtime_allowed(self):
        return (self._editing or self._previewing or (self._enabled and
                (not self._game_mode() or self._foreground_active)))

    def _input_allowed(self):
        # Recheck on delivery too: queued input may outlive a focus change.
        return not (self._previewing or self._editing) and self._runtime_allowed() and (
                not self._game_mode() or self._check_game_foreground())

    def _on_foreground_check(self):
        foreground = self._check_game_foreground()
        if foreground != self._foreground_active:
            self.refresh_config()

    def _apply_display_mode(self):
        mode = (self._config.get('display_mode') or 'game')
        if mode == 'capture' and not self._editing:
            self.overlay.hide_pet()
            self.capture_window.show_output_shell()
        else:
            self.capture_window.hide_output_shell()

    def _active_window(self):
        mode = (self._config.get('display_mode') or 'game')
        return self.capture_window if mode == 'capture' and not self._editing else self.overlay

    def _apply_camera(self):
        try:
            self.renderer.set_zoom(float(self._config.get('zoom') or 1.0))
            self.renderer.set_vertical_offset(float(self._config.get('vertical_offset') or 0.0))
        except Exception:
            pass

    def _apply_playback(self):
        """Cross-fade length between animations (毫秒 -> 秒)."""
        milliseconds = _clamp_float(self._config.get('transition_ms'), 0.0, 2000.0, 220.0)
        try:
            self.renderer.set_transition_duration(milliseconds / 1000.0)
        except Exception:
            pass

    def _apply_idle_animation(self):
        if self._active_override is not None:
            return
        name = (self._config.get('idle_animation') or '').strip()
        if not name:
            # 空值按“自动”处理：设置页写回旧快照时会把待机清空，若直接套用，
            # 桌宠就退回没有动作的绑定姿态。这里补选一个待机动作。
            self._ensure_idle_animation()
            name = (self._config.get('idle_animation') or '').strip()
        if name:
            self.renderer.set_animation(name, loop=True)

    def _apply_hotkey_bindings(self):
        bindings = self._config.get('bindings')
        names = []
        if isinstance(bindings, list):
            for binding in bindings:
                if isinstance(binding, dict):
                    key = binding.get('key') or ''
                    if key:
                        names.append(key)
        self.hotkeys.set_keys(names)
        enabled = self._runtime_allowed() and not (self._previewing or self._editing)
        self.hotkeys.set_enabled(enabled and bool(names))

    # ------------------------------------------------------------------ actions
    def _binding_for(self, key: str, trigger: str):
        bindings = self._config.get('bindings')
        if not isinstance(bindings, list):
            return None
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            if binding.get('key') != key:
                continue
            if (binding.get('trigger') or 'press') != trigger:
                continue
            animation = (binding.get('animation') or '').strip()
            if animation:
                return binding
        return None

    def _event_animation(self, event_type: str):
        events = self._config.get('events')
        if not isinstance(events, list):
            return ''
        for event in events:
            if not isinstance(event, dict):
                continue
            if event.get('type') == event_type:
                return (event.get('animation') or '').strip()
        return ''

    def _play(self, animation: str, loop: bool, interruptible: bool, source: str,
              restart: bool = True) -> bool:
        """Play an action.

        ``restart`` controls what happens when ``animation`` is already the
        action on screen: a fresh press should replay it from the start (an action
        interrupting itself), but re-evaluating the held keys — e.g. releasing one
        of two keys bound to the same action — must not, or the clip visibly
        snaps back and twitches.
        """
        if not animation or not self._runtime_allowed():
            return False
        current = self._active_override
        if (current is not None and not current[2]
                and not self.renderer.animation_finished):
            # A non-interruptible action is on screen; let it finish.
            return False

        # 同一个动作再次触发时要能“自己打断自己”：从头重播。
        # 否则 set_animation 发现是同一个动画就什么都不做，非循环动作
        # 既不会重播，播完后也无法再次触发。
        if current is not None and current[0] == animation:
            if restart or self.renderer.animation_finished:
                self.renderer.restart_animation(loop=loop)
            self._active_override = (animation, bool(loop), bool(interruptible), source)
            self._ensure_rendering_active()
            return True

        if not self.renderer.set_animation(animation, loop=loop):
            return False
        self._active_override = (animation, bool(loop), bool(interruptible), source)
        self._ensure_rendering_active()
        return True

    def _return_to_idle(self):
        self._active_override = None
        self._active_key = ''
        self._apply_idle_animation()

    def _ensure_rendering_active(self):
        if not self._runtime_allowed():
            return
        if not self._frame_timer.isActive():
            self._last_tick = time.monotonic()
            self._frame_timer.start()

    # ------------------------------------------------------------------ hotkeys
    def _on_key_pressed(self, key: str):
        if not self._input_allowed():
            return
        binding = self._binding_for(key, 'press')
        if binding is None:
            return
        # 记住按下顺序（后按的优先）。滚轮是脉冲，不算“按住”。
        if not pet_keys.is_wheel(key):
            if key in self._held_keys:
                self._held_keys.remove(key)
            self._held_keys.append(key)
        # 滚轮没有“松开”这个边沿，只能当作一次脉冲：强制单次播放，
        # 否则它会一直循环下去、再也回不到待机。
        loop = False if pet_keys.is_wheel(key) else bool(binding.get('loop', True))
        played = self._play(binding.get('animation') or '',
                   loop=loop,
                   interruptible=bool(binding.get('interruptible', True)),
                   source='key')
        if played:
            self._active_key = key

    def _on_key_released(self, key: str):
        if not self._input_allowed():
            return
        if key in self._held_keys:
            self._held_keys.remove(key)

        binding = self._binding_for(key, 'release')
        if binding is not None:
            played = self._play(binding.get('animation') or '',
                       loop=bool(binding.get('loop', False)),
                       interruptible=bool(binding.get('interruptible', True)),
                       source='key')
            if not played:
                self._resume_or_idle()
            return
        if pet_keys.is_wheel(key):
            # 滚轮没有松开事件，交给动画自己播完回落
            return
        # 松开的可能不是当前动作的那个键，也可能还按着别的键，所以统一重算一次
        self._resume_or_idle()

    def _resume_held_key_action(self) -> bool:
        """切到“仍按住且最后按下”的那个键对应的动作。"""
        while self._held_keys:
            key = self._held_keys[-1]
            binding = self._binding_for(key, 'press')
            animation = (binding.get('animation') or '').strip() if binding else ''
            if animation:
                self._active_key = key
                return bool(self._play(
                    animation,
                    loop=bool(binding.get('loop', True)),
                    interruptible=bool(binding.get('interruptible', True)),
                    source='key',
                    # 这里是“重算仍按住的键”，不是新的按下：不能重播当前动作
                    restart=False))
            # 没有配动作的按键不参与决策
            self._held_keys.pop()
        self._active_key = ''
        return False

    @staticmethod
    def _must_finish_first(override, finished: bool) -> bool:
        """Whether the current action must be allowed to finish.

        ``override`` is ``(animation, loop, interruptible, source)``. A one-shot
        (loop off) action always runs to completion, and so does one marked as
        not interruptible; only looping, interruptible actions are cut short when
        the key is released.
        """
        if override is None or finished:
            return False
        return (not override[1]) or (not override[2])

    def _resume_or_idle(self):
        """回到仍按住的键对应的动作；一个都没按住才回待机。

        这里统一决定“松开按键要不要立刻打断当前动作”：
        - 循环动作：松开即打断，马上回落到仍按住的键（没有就待机）；
        - 一次性动作（未勾选「循环」）：松开不打断，等它播完自己回落；
        - 不可打断的动作：同样等播完。
        """
        override = self._active_override
        if (override is not None and override[1] and not override[2]
                and self._active_key not in self._held_keys):
            # Preserve the pose/time but allow this final cycle to reach its end.
            self.renderer.finish_current_cycle()
            self._active_override = (override[0], False, override[2], override[3])
        if self._must_finish_first(self._active_override,
                                   self.renderer.animation_finished):
            return
        if self._resume_held_key_action():
            return
        self._return_to_idle()

    def _prune_held_keys(self) -> bool:
        """按真实按键状态清掉“漏掉松开事件”的键，返回是否有变化。"""
        if not self._held_keys:
            return False
        stale = [key for key in self._held_keys if not self.hotkeys.is_down(key)]
        if not stale:
            return False
        for key in stale:
            self._held_keys.remove(key)
        return True

    # ------------------------------------------------------------------ preview
    def preview(self, animation: str):
        """Start a fresh settings preview, even for the currently selected clip."""
        if not self._ensure_model_loaded():
            return
        loop = bool(self._config.get('preview_loop'))
        if animation and animation not in self.renderer.animation_names:
            self.statusMessage.emit('当前模型没有这个动作，请重新选择：%s' % animation, True)
            return
        if not self.renderer.set_animation(animation, loop=loop):
            self.statusMessage.emit('当前模型没有这个动作，请重新选择：%s' % animation, True)
            return
        self.renderer.restart_animation(loop=loop)
        self._previewing = True
        self._held_keys.clear()
        self._active_key = ''
        self.hotkeys.set_enabled(False)
        self._foreground_timer.stop()
        self._apply_display_mode()
        self._apply_camera()
        self._apply_playback()
        self._last_tick = time.monotonic()
        if animation:
            self._active_override = (animation, loop, True, 'preview')
        else:
            self._active_override = None
        self._ensure_rendering_active()
        self._render_once()
        record('pet3d_preview_started', animation=animation, loop=loop,
               model=self._config.get('model', ''), size=self._display_size)

    def stop_preview(self):
        if self._previewing:
            record('pet3d_preview_stopped', reason='user_or_model_change')
        self._previewing = False
        self._active_override = None
        self.refresh_config()

    # ------------------------------------------------------------------ GSI
    def process_gsi(self, game_state):
        if not self._enabled or not self._frame_timer.isActive() or self._previewing or self._editing:
            self._gsi_state = None
            return

        game_state = game_state if isinstance(game_state, dict) else {}
        player = game_state.get('player') or {}
        provider = game_state.get('provider') or {}
        state = player.get('state') or {}
        stats = player.get('match_stats') or {}
        # The provider is the local player, while player may be a spectated target.
        player_id = str(player.get('steamid') or '')
        provider_id = str(provider.get('steamid') or '')
        if (not player_id or not provider_id or player_id != provider_id
                or player.get('spectarget') not in (None, '', 0, False)
                or player.get('activity', 'playing') != 'playing'
                or player.get('team') not in ('T', 'CT')
                or not state or not stats):
            self._gsi_state = None
            return

        try:
            kills = max(0, int(stats.get('kills') or 0))
            health = int(state.get('health') or 0)
        except (TypeError, ValueError):
            self._gsi_state = None
            return
        round_info = game_state.get('round') or {}
        map_info = game_state.get('map') or {}
        identity = (provider_id, player_id, map_info.get('name', ''))
        dead = health <= 0
        flashed = bool(state.get('flashed', 0))
        low = (not dead) and 0 < health < self._low_health_threshold()
        phase = round_info.get('phase', '')
        previous = self._gsi_state
        current = {'identity': identity, 'kills': kills, 'dead': dead,
                   'flashed': flashed, 'low_health': low, 'phase': phase}
        # Update every valid snapshot, including rollback; a new session is a
        # baseline, not a burst of historical events.
        self._gsi_state = current
        if (previous is None or previous['identity'] != identity
                or kills < previous['kills']):
            return

        if kills > previous['kills']:
            self._trigger_event('kill')
        if dead and not previous['dead']:
            self._trigger_event('death')
        elif not dead and previous['dead']:
            self._return_to_idle()
        if flashed and not previous['flashed']:
            self._trigger_event('flashed')
        if low and not previous['low_health']:
            self._trigger_event('low_health')
        if phase == 'freezetime' and phase != previous['phase']:
            self._trigger_event('round_start')

    def _low_health_threshold(self) -> int:
        events = self._config.get('events')
        if isinstance(events, list):
            for event in events:
                if isinstance(event, dict) and event.get('type') == 'low_health':
                    try:
                        return int(event.get('threshold') or 30)
                    except (TypeError, ValueError):
                        return 30
        return 30

    def _trigger_event(self, event_type: str):
        if self._previewing or self._editing:
            return
        animation = self._event_animation(event_type)
        if not animation:
            return
        self._play(animation, loop=False, interruptible=True, source='event')

    # ------------------------------------------------------------------ frames
    def _on_frame(self):
        if not self._runtime_allowed() or not self._frame_timer.isActive():
            return
        now = time.monotonic()
        dt = now - self._last_tick if self._last_tick else 0.0
        self._last_tick = now
        # Guard against a stalled timer producing a huge jump.
        dt = min(max(dt, 0.0), 0.25)

        if self.renderer.scene is None:
            return

        self.renderer.advance(dt)

        # 漏掉松开事件时（例如切换窗口），用真实按键状态校正“仍按住”的集合
        if self._prune_held_keys():
            self._resume_or_idle()

        override = self._active_override
        if override is not None and not override[1] and self.renderer.animation_finished:
            if override[3] == 'preview':
                record('pet3d_preview_stopped', reason='completed', animation=override[0])
                self._return_to_idle()
                self._previewing = False
                self.refresh_config()
                if not self._runtime_allowed():
                    return
            else:
                # 一次性动作播完后，触发它的键已经“用掉”了：只要还按着就不该
                # 重播，否则会无限循环；松开后再按才会重新触发。
                if (override[3] == 'key' and self._active_key
                        and self._active_key in self._held_keys):
                    self._held_keys.remove(self._active_key)
                # 回到仍按住的键，一个都没按住才回待机
                self._resume_or_idle()

        self._render_once()

    def _render_once(self):
        if not self._runtime_allowed():
            return
        try:
            image = self.renderer.render_frame()
        except RendererError as exc:
            self.statusMessage.emit(str(exc), True)
            self._stop_rendering()
            return

        # The buffer is supersampled; downscale here with a smooth filter instead
        # of letting the label stretch it (that is what produces jaggies).
        target = self._display_physical or int(self._config.get('size') or 260)
        if target > 0 and (image.width() != target or image.height() != target):
            image = image.scaled(target, target,
                                  Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)

        window = self._active_window()
        pixmap = QPixmap.fromImage(image)
        # Tell Qt these are physical pixels so the widget keeps the logical size
        # while drawing at full display resolution.
        if self._device_ratio and self._device_ratio != 1.0:
            pixmap.setDevicePixelRatio(self._device_ratio)
        window.set_frame(pixmap)
        if isinstance(window, Pet3DOverlay):
            window.ensure_on_top()
        elif not self._enabled and not self._previewing:
            window.hide_pet()

    def _stop_rendering(self):
        self._frame_timer.stop()
        self.overlay.hide_pet()
        if not self._enabled:
            self.capture_window.hide_output_shell()
        self.hotkeys.set_enabled(False)
        # 停止后按键状态不再更新，残留的“按住”记录会误判
        self._held_keys.clear()
        self._active_key = ''
        self._active_override = None
        self._gsi_state = None

    # ------------------------------------------------------------------ teardown
    def shutdown(self):
        try:
            self._frame_timer.stop()
            self._foreground_timer.stop()
        except Exception:
            pass
        try:
            self.hotkeys.set_enabled(False)
        except Exception:
            pass
        for window in (self.overlay, self.capture_window):
            try:
                window.hide()
                window.deleteLater()
            except Exception:
                pass
        try:
            self.renderer.close()
        except Exception:
            pass


def _precise():
    from PySide6.QtCore import Qt
    return Qt.TimerType.PreciseTimer
