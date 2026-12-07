"""Identify a game launch using window/process metadata, never game memory."""
import ctypes
from ctypes import wintypes
from .game_window import GameWindowTracker


def startup_game_session():
    try:
        tracker=GameWindowTracker()
        hwnd=tracker.find()
        if not hwnd:
            return None
        pid=wintypes.DWORD()
        tracker.user32.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        handle=tracker.kernel32.OpenProcess(0x1000,False,pid.value)
        if not handle:
            return (pid.value,hwnd)
        try:
            times=[wintypes.FILETIME() for _ in range(4)]
            function=tracker.kernel32.GetProcessTimes
            function.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
            function.restype=wintypes.BOOL
            if function(handle,*[ctypes.byref(value) for value in times]):
                created=(times[0].dwHighDateTime<<32)|times[0].dwLowDateTime
                return (pid.value,created)
            return (pid.value,hwnd)
        finally:
            tracker.kernel32.CloseHandle(handle)
    except (OSError,AttributeError):
        return None
