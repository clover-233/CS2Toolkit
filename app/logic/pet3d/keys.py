"""Key-name mapping shared by the hotkey manager and the settings UI.

Hotkeys are stored in the config as stable canonical strings ("W", "Space",
"F1", "MouseLeft", ...) so a saved binding keeps working across sessions and
does not depend on Qt's numeric key codes.
"""

from __future__ import annotations

# Canonical name -> Windows virtual-key code (RegisterHotKey / GetAsyncKeyState).
_NAME_TO_VK = {
    'Backspace': 0x08,
    'Tab': 0x09,
    'Enter': 0x0D,
    'Shift': 0x10,
    'Ctrl': 0x11,
    'Alt': 0x12,
    'CapsLock': 0x14,
    'Escape': 0x1B,
    'Space': 0x20,
    'PageUp': 0x21,
    'PageDown': 0x22,
    'End': 0x23,
    'Home': 0x24,
    'Left': 0x25,
    'Up': 0x26,
    'Right': 0x27,
    'Down': 0x28,
    'Insert': 0x2D,
    'Delete': 0x2E,
    'Num0': 0x60, 'Num1': 0x61, 'Num2': 0x62, 'Num3': 0x63, 'Num4': 0x64,
    'Num5': 0x65, 'Num6': 0x66, 'Num7': 0x67, 'Num8': 0x68, 'Num9': 0x69,
    'Multiply': 0x6A, 'Add': 0x6B, 'Subtract': 0x6D, 'Decimal': 0x6E, 'Divide': 0x6F,
    'Semicolon': 0xBA, 'Plus': 0xBB, 'Comma': 0xBC, 'Minus': 0xBD,
    'Period': 0xBE, 'Slash': 0xBF, 'Grave': 0xC0,
    'BracketLeft': 0xDB, 'Backslash': 0xDC, 'BracketRight': 0xDD, 'Quote': 0xDE,
    # Mouse buttons are polled, not registered as Windows hotkeys.
    'MouseLeft': 0x01,
    'MouseRight': 0x02,
    'MouseMiddle': 0x04,
    'Mouse4': 0x05,
    'Mouse5': 0x06,
}

for _code in range(ord('A'), ord('Z') + 1):
    _NAME_TO_VK[chr(_code)] = _code
for _digit in range(0, 10):
    _NAME_TO_VK[str(_digit)] = 0x30 + _digit
for _fn in range(1, 25):
    _NAME_TO_VK['F%d' % _fn] = 0x6F + _fn

MOUSE_NAMES = frozenset({'MouseLeft', 'MouseRight', 'MouseMiddle', 'Mouse4', 'Mouse5'})

# Wheel has no virtual-key code at all: Windows delivers it as a WM_MOUSEWHEEL
# message rather than as a key state, so it is watched with a mouse hook instead
# of GetAsyncKeyState, and it behaves as an impulse (there is no "held" state).
WHEEL_NAMES = frozenset({'WheelUp', 'WheelDown', 'WheelLeft', 'WheelRight'})

# Qt key code -> canonical name (letters/digits/F-keys are handled arithmetically).
_QT_SPECIAL = {
    0x20: 'Space',             # Qt.Key_Space is plain ASCII, not a 0x01xxxxxx value
    0x01000000: 'Escape',      # Qt.Key_Escape
    0x01000001: 'Tab',
    0x01000003: 'Backspace',
    0x01000004: 'Enter',
    0x01000005: 'Enter',       # Return
    0x01000020: 'Shift',
    0x01000021: 'Ctrl',
    0x01000023: 'Alt',
    0x01000024: 'CapsLock',
    0x01000012: 'Left',
    0x01000013: 'Up',
    0x01000014: 'Right',
    0x01000015: 'Down',
    0x01000016: 'PageUp',
    0x01000017: 'PageDown',
    0x01000006: 'Insert',
    0x01000007: 'Delete',
    0x01000010: 'Home',
    0x01000011: 'End',
}

_DISPLAY = {
    'Space': 'Space',
    'Escape': 'Esc',
    'Enter': 'Enter',
    'Tab': 'Tab',
    'Shift': 'Shift',
    'Ctrl': 'Ctrl',
    'Alt': 'Alt',
    'Backspace': 'Backspace',
    'Left': '←',
    'Right': '→',
    'Up': '↑',
    'Down': '↓',
    'PageUp': 'PgUp',
    'PageDown': 'PgDn',
    'Insert': 'Ins',
    'Delete': 'Del',
    'Home': 'Home',
    'End': 'End',
    'CapsLock': 'Caps',
    'Semicolon': ';',
    'Plus': '+',
    'Comma': ',',
    'Minus': '-',
    'Period': '.',
    'Slash': '/',
    'Grave': '`',
    'BracketLeft': '[',
    'Backslash': '\\',
    'BracketRight': ']',
    'Quote': "'",
    'Multiply': 'Num*',
    'Add': 'Num+',
    'Subtract': 'Num-',
    'Decimal': 'Num.',
    'Divide': 'Num/',
    'MouseLeft': '鼠标左键',
    'MouseRight': '鼠标右键',
    'MouseMiddle': '鼠标中键',
    'Mouse4': '鼠标侧键1',
    'Mouse5': '鼠标侧键2',
    'WheelUp': '滚轮向上',
    'WheelDown': '滚轮向下',
    'WheelLeft': '滚轮向左',
    'WheelRight': '滚轮向右',
}


def qt_key_to_name(key: int) -> str:
    """Translate a Qt key code into a canonical hotkey name ('' when unusable)."""
    if not key:
        return ''
    name = _QT_SPECIAL.get(int(key))
    if name:
        return name
    code = int(key)
    if 0x41 <= code <= 0x5A:
        return chr(code)
    if 0x30 <= code <= 0x39:
        return chr(code)
    if 0x01000030 <= code <= 0x0100002F + 24:  # Qt.Key_F1 .. Qt.Key_F24
        return 'F%d' % (code - 0x01000030 + 1)
    if 0x01000042 <= code <= 0x0100004B:        # Qt.Key_0 .. Qt.Key_9 (keypad)
        return 'Num%d' % (code - 0x01000042)
    if 0x3B <= code <= 0x40:                    # ; , - . / `
        return {0x3B: 'Semicolon', 0x3C: 'Comma', 0x3D: 'Minus',
                0x3E: 'Period', 0x3F: 'Slash', 0x40: 'Grave'}.get(code, '')
    if code == 0x5B:
        return 'BracketLeft'
    if code == 0x5C:
        return 'Backslash'
    if code == 0x5D:
        return 'BracketRight'
    if code == 0x27:
        return 'Quote'
    return ''


def name_to_vk(name: str):
    """Virtual-key code for a canonical name, or None when unknown."""
    return _NAME_TO_VK.get(name or '')


def is_mouse(name: str) -> bool:
    return (name or '') in MOUSE_NAMES or (name or '') in WHEEL_NAMES


def is_wheel(name: str) -> bool:
    return (name or '') in WHEEL_NAMES


def display_name(name: str) -> str:
    """Human-facing label for a canonical name."""
    if not name:
        return '未绑定'
    return _DISPLAY.get(name, name)


def is_valid(name: str) -> bool:
    return bool(name) and (name in _NAME_TO_VK or name in WHEEL_NAMES)
