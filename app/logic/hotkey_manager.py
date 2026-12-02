"""Global key/mouse/wheel monitoring for pet animation hotkeys.

Keys and mouse buttons are polled with ``GetAsyncKeyState``: ``RegisterHotKey``
only reports presses, and the pet needs press *and* release edges while the game
has focus, which polling gives regardless of focus.

The wheel cannot be polled — Windows has no virtual-key code for it and delivers
it as ``WM_MOUSEWHEEL`` messages — so it is observed with a low-level mouse hook
instead. A wheel tick is an impulse, not a held state.
"""

from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import QObject, QTimer, Signal

from app.logic.pet3d import keys as pet_keys

_DOWN_MASK = 0x8000

_WH_MOUSE_LL = 14
_WM_MOUSEWHEEL = 0x020A
_WM_MOUSEHWHEEL = 0x020E
_HC_ACTION = 0

_LRESULT = ctypes.c_ssize_t


class _POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ('pt', _POINT),
        ('mouseData', ctypes.c_uint32),
        ('flags', ctypes.c_uint32),
        ('time', ctypes.c_uint32),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)

_user32 = None
_kernel32 = None
if os.name == 'nt':
    try:
        _user32 = ctypes.WinDLL('user32', use_last_error=True)
        _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

        _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        _user32.GetAsyncKeyState.restype = ctypes.c_short

        _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC,
                                              ctypes.c_void_p, ctypes.c_uint32]
        _user32.SetWindowsHookExW.restype = ctypes.c_void_p
        _user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_size_t, ctypes.c_ssize_t]
        _user32.CallNextHookEx.restype = _LRESULT
        _user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        _user32.UnhookWindowsHookEx.restype = ctypes.c_int

        _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        _kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    except (OSError, AttributeError):  # pragma: no cover - non-Windows fallback
        _user32 = None
        _kernel32 = None


def _is_down(vk_code: int) -> bool:
    if _user32 is None:
        return False
    return bool(_user32.GetAsyncKeyState(vk_code) & _DOWN_MASK)


class HotkeyPoller(QObject):
    """Emits press/release edges for keys and mouse buttons, plus wheel ticks."""

    pressed = Signal(str)
    released = Signal(str)

    def __init__(self, interval_ms: int = 16, parent=None):
        super().__init__(parent)
        self._keys = {}
        self._wheels = frozenset()
        self._down = {}
        self._enabled = False
        self._input_generation = 0
        self._wheel_hook = None
        self._wheel_proc = None
        self._timer = QTimer(self)
        self._timer.setTimerType(_precise_timer_type())
        self._timer.setInterval(max(8, int(interval_ms)))
        self._timer.timeout.connect(self._poll)

    # ------------------------------------------------------------------ control
    def set_keys(self, keys):
        """Watch exactly these canonical key names."""
        wanted = {}
        wheels = set()
        for name in keys or ():
            if pet_keys.is_wheel(name):
                wheels.add(name)
                continue
            if not pet_keys.is_valid(name):
                continue
            code = pet_keys.name_to_vk(name)
            if code is None:
                continue
            wanted[name] = int(code)

        wheels = frozenset(wheels)
        if wanted == self._keys and wheels == self._wheels:
            return
        self._keys = wanted
        self._wheels = wheels
        self._input_generation += 1
        # Keys that are no longer watched must not keep a stale "down" state.
        self._down = {name: self._down.get(name, False) for name in wanted}
        # The key set can change while already enabled (e.g. adding a keyboard
        # binding to a wheel-only setup), so the mechanisms have to be reconciled
        # here too — set_enabled() would just early-out in that case.
        self._sync_mechanisms()

    def set_enabled(self, enabled: bool):
        enabled = bool(enabled) and (bool(self._keys) or bool(self._wheels))
        if enabled == self._enabled:
            self._sync_mechanisms()
            return
        self._enabled = enabled
        self._input_generation += 1
        if enabled:
            # Treat whatever is held right now as already down so enabling the
            # pet does not fire a burst of phantom presses.
            self._down = {name: _is_down(code) for name, code in self._keys.items()}
        else:
            self._down = {}
        self._sync_mechanisms()

    def _sync_mechanisms(self):
        """Start/stop polling and install/remove the wheel hook to match state."""
        if not self._enabled:
            self._timer.stop()
            self._remove_wheel_hook()
            return

        if self._keys:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

        if self._wheels:
            self._install_wheel_hook()
        else:
            self._remove_wheel_hook()

    def is_running(self) -> bool:
        return self._enabled

    def is_down(self, name: str) -> bool:
        """Whether a watched key was down at the last poll (wheel is never down)."""
        return bool(self._down.get(name, False))

    # ------------------------------------------------------------------ polling
    def _poll(self):
        if not self._enabled:
            return
        for name, code in self._keys.items():
            down = _is_down(code)
            was_down = self._down.get(name, False)
            if down == was_down:
                continue
            self._down[name] = down
            if down:
                self.pressed.emit(name)
            else:
                self.released.emit(name)

    # ------------------------------------------------------------------ wheel hook
    def _install_wheel_hook(self):
        if _user32 is None or self._wheel_hook or not self._wheels:
            return
        try:
            # The CFUNCTYPE instance must outlive the hook, otherwise the callback
            # is collected and Windows calls into freed memory.
            self._wheel_proc = _HOOKPROC(self._wheel_callback)
            module = _kernel32.GetModuleHandleW(None) if _kernel32 else None
            self._wheel_hook = _user32.SetWindowsHookExW(
                _WH_MOUSE_LL, self._wheel_proc, module, 0)
            if not self._wheel_hook:
                self._wheel_hook = None
                self._wheel_proc = None
        except Exception:
            self._wheel_hook = None
            self._wheel_proc = None

    def _remove_wheel_hook(self):
        if self._wheel_hook and _user32 is not None:
            try:
                _user32.UnhookWindowsHookEx(self._wheel_hook)
            except Exception:
                pass
        self._wheel_hook = None
        self._wheel_proc = None

    def _wheel_callback(self, n_code, w_param, l_param):
        try:
            if (n_code == _HC_ACTION and self._enabled and self._wheels
                    and w_param in (_WM_MOUSEWHEEL, _WM_MOUSEHWHEEL)):
                info = ctypes.cast(ctypes.c_void_p(int(l_param)),
                                   ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                # HIWORD of mouseData is a signed wheel delta.
                delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                if delta:
                    if w_param == _WM_MOUSEWHEEL:
                        name = 'WheelUp' if delta > 0 else 'WheelDown'
                    else:
                        name = 'WheelRight' if delta > 0 else 'WheelLeft'
                    if name in self._wheels:
                        # Never do real work inside the hook: it delays the whole
                        # desktop's input. Hop back onto the event loop instead.
                        generation = self._input_generation
                        QTimer.singleShot(0, lambda key=name, token=generation:
                                          self._emit_queued_wheel(key, token))
        except Exception:
            pass
        # Always chain, or mouse input stops reaching other applications.
        try:
            return _user32.CallNextHookEx(self._wheel_hook, n_code, w_param, l_param)
        except Exception:
            return 0

    def _emit_queued_wheel(self, key, generation):
        # A disable/re-enable or binding change invalidates old queued input.
        if (self._enabled and generation == self._input_generation
                and key in self._wheels):
            self.pressed.emit(key)

    # ------------------------------------------------------------------ teardown
    def close(self):
        self.set_enabled(False)
        self._remove_wheel_hook()


def _precise_timer_type():
    from PySide6.QtCore import Qt
    return Qt.TimerType.PreciseTimer
