import ctypes
import ctypes.wintypes as wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

SPECIAL_VK = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PGDOWN": 0x22,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "`": 0xC0,
    "~": 0xC0,
}
for _i in range(1, 13):
    SPECIAL_VK[f"F{_i}"] = 0x6F + _i


def parse_hotkey_string(seq_str):
    """Parse 'Ctrl+Alt+D' into (win_modifiers, vk_code). Returns None if empty/invalid."""
    if not isinstance(seq_str, str) or not seq_str or "," in seq_str:
        return None
    parts = [p.strip().upper() for p in seq_str.split("+") if p.strip()]
    if not parts:
        return None

    mods = MOD_NOREPEAT
    key_token = None
    for part in parts:
        if part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "ALT":
            mods |= MOD_ALT
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        elif part in ("WIN", "META", "SUPER"):
            mods |= MOD_WIN
        else:
            if key_token is not None:
                return None
            key_token = part

    if not key_token:
        return None

    if len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        vk = ord(key_token)
    elif key_token in SPECIAL_VK:
        vk = SPECIAL_VK[key_token]
    else:
        return None

    # Require at least one modifier for global hotkey safety
    if (mods & ~MOD_NOREPEAT) == 0:
        return None
    return mods, vk


class _HotkeyNativeFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self._callback = callback

    def nativeEventFilter(self, eventType, message):
        if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    self._callback(int(msg.wParam))
                    return True, 0
            except Exception:
                pass
        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers and dispatches Win32 global hotkeys with zero external deps."""

    triggered = Signal(str)  # action_name

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._id_to_action = {}
        self._next_id = 100
        self._filter = _HotkeyNativeFilter(self._on_wm_hotkey)
        self.app.installNativeEventFilter(self._filter)

    def _on_wm_hotkey(self, hotkey_id):
        action = self._id_to_action.get(hotkey_id)
        if action:
            self.triggered.emit(action)

    def register_from_config(self, hotkeys_dict):
        """Clear previous hotkeys and register all configured shortcuts. Returns list of failed action keys."""
        self.unregister_all()
        failed = []
        user32 = ctypes.windll.user32

        for action, seq_str in (hotkeys_dict or {}).items():
            if not seq_str:
                continue
            parsed = parse_hotkey_string(seq_str)
            if not parsed:
                failed.append((action, seq_str, "格式不支持"))
                continue
            mods, vk = parsed
            hk_id = self._next_id
            self._next_id += 1
            ok = user32.RegisterHotKey(None, hk_id, mods, vk)
            if ok:
                self._id_to_action[hk_id] = action
            else:
                failed.append((action, seq_str, "已被系统或其他软件占用"))
        return failed

    def unregister_all(self):
        user32 = ctypes.windll.user32
        for hk_id in list(self._id_to_action.keys()):
            try:
                user32.UnregisterHotKey(None, hk_id)
            except Exception:
                pass
        self._id_to_action.clear()

    def cleanup(self):
        self.unregister_all()
        try:
            self.app.removeNativeEventFilter(self._filter)
        except Exception:
            pass
