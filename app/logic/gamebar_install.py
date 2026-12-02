"""Locate the widget installer and isolate system helpers from the frozen runtime."""
from contextlib import contextmanager
import ctypes
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import threading


_external_launch_lock = threading.RLock()


def clean_external_environment(env=None, bundle_dir=None):
    """Build a child-only environment; never alter the toolkit's own environment."""
    environment = dict(os.environ if env is None else env)
    environment = {key: value for key, value in environment.items() if key.upper() != 'PSMODULEPATH'}
    bundle = getattr(sys, '_MEIPASS', None) if bundle_dir is None else bundle_dir
    if bundle:
        root = ntpath.normcase(ntpath.normpath(str(bundle)))
        for key in list(environment):
            if key.upper() != 'PATH':
                continue
            entries = environment.pop(key).split(';')
            clean = []
            for entry in entries:
                normal = ntpath.normcase(ntpath.normpath(entry.strip().strip('"')))
                if entry and normal != root and not normal.startswith(root.rstrip('\\/') + '\\'):
                    clean.append(entry)
            environment['PATH'] = ';'.join(clean)
    return environment


def _get_dll_directory():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    get_directory = kernel.GetDllDirectoryW
    get_directory.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p]
    get_directory.restype = ctypes.c_uint32
    ctypes.set_last_error(0)
    size = get_directory(0, None)
    if not size:
        if ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        return None
    buffer = ctypes.create_unicode_buffer(size + 1)
    ctypes.set_last_error(0)
    if not get_directory(len(buffer), buffer) and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value or None


def _set_dll_directory(directory):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    set_directory = kernel.SetDllDirectoryW
    set_directory.argtypes = [ctypes.c_wchar_p]
    set_directory.restype = ctypes.c_int
    if not set_directory(directory):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def _system_dll_search():
    if sys.platform != 'win32':
        yield
        return
    # PyInstaller's DLL directory is inherited independently of subprocess.env.
    # Keep the global change limited to CreateProcess, then restore even on failure.
    with _external_launch_lock:
        previous = _get_dll_directory()
        _set_dll_directory(None)
        try:
            yield
        finally:
            _set_dll_directory(previous)


def start_external_process(args, *, env=None, bundle_dir=None, **popen_kwargs):
    """Start a system helper with clean module/DLL search paths; return its Popen."""
    environment = clean_external_environment(env, bundle_dir)
    with _system_dll_search():
        return subprocess.Popen(args, env=environment, **popen_kwargs)


def windows_powershell():
    environment = {key.upper(): value for key, value in os.environ.items()}
    root = environment.get('SYSTEMROOT') or environment.get('WINDIR') or r'C:\Windows'
    return Path(root) / 'System32/WindowsPowerShell/v1.0/powershell.exe'


def start_widget_installer(installer=None, *, validate_only=False, no_dialogs=False):
    helper = Path(installer) if installer is not None else bundled_installer()
    if helper is None or not helper.is_file():
        raise FileNotFoundError('配套 Game Bar 安装脚本不存在')
    shell = windows_powershell()
    if not shell.is_file():
        raise FileNotFoundError('系统 Windows PowerShell 5.1 不存在')
    args = [str(shell), '-NoProfile', '-WindowStyle', 'Hidden', '-File', str(helper)]
    if validate_only:
        args.append('-ValidateOnly')
    if no_dialogs:
        args.append('-NoDialogs')
    return start_external_process(
        args, cwd=str(shell.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def bundled_widget():
    base=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[2]))
    path=base/'gamebar_package/CS2Toolkit.GameBar.appx'
    return path if path.is_file() else None


def bundled_installer():
    package = bundled_widget()
    if package is None:
        return None
    helper = package.parent/'Install-Widget.ps1'
    return helper if helper.is_file() else None
