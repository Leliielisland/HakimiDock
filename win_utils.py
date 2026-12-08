import ctypes
import ctypes.wintypes as wintypes
import os
import shutil
import subprocess
import sys
import threading
import winreg
from collections import OrderedDict
from contextlib import contextmanager

from PySide6.QtCore import QFileInfo, QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFileIconProvider

try:
    import pythoncom
    import win32com.client
    HAS_WIN32COM = True
except Exception:
    HAS_WIN32COM = False

try:
    import win32api
    import win32con
    import win32gui
    import win32process
    HAS_WIN32GUI = True
except Exception:
    HAS_WIN32GUI = False


_ICON_PROVIDER = None
_ICON_CACHE = OrderedDict()
_ICON_CACHE_MAX = 512
_LNK_CACHE = OrderedDict()
_LNK_CACHE_MAX = 512
_LNK_CACHE_LOCK = threading.Lock()
_SHORTCUT_COM = threading.local()
_DESKTOP_SHELL_CLASSES = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")
_DWM_EXTENDED_FRAME_BOUNDS = 9
_DWM_CLOAKED = 14
_EXCLUSIVE_DIRECT3D_FULLSCREEN = 3
_GA_ROOT = 2


def _exclusive_fullscreen_active():
    state = ctypes.c_int()
    result = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return result == 0 and state.value == _EXCLUSIVE_DIRECT3D_FULLSCREEN


def _fullscreen_candidate_bounds(hwnd, own_pid, shell_pid):
    if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    if pid == own_pid or (pid == shell_pid and win32gui.GetClassName(hwnd) in _DESKTOP_SHELL_CLASSES):
        return None
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    native_hwnd = wintypes.HWND(hwnd)
    if (style & win32con.WS_CAPTION) == win32con.WS_CAPTION and ctypes.windll.user32.IsZoomed(native_hwnd):
        return None
    get_attribute = ctypes.windll.dwmapi.DwmGetWindowAttribute
    cloaked = wintypes.DWORD()
    if get_attribute(native_hwnd, _DWM_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
        return None
    frame = wintypes.RECT()
    if get_attribute(native_hwnd, _DWM_EXTENDED_FRAME_BOUNDS, ctypes.byref(frame), ctypes.sizeof(frame)) == 0:
        return frame.left, frame.top, frame.right, frame.bottom
    return win32gui.GetWindowRect(hwnd)


def foreground_window_maximized():
    """Check whether a window from another app is maximized in the foreground."""
    if not HAS_WIN32GUI:
        return False
    try:
        hwnd = win32gui.GetForegroundWindow()
        return bool(
            hwnd
            and ctypes.windll.user32.IsZoomed(wintypes.HWND(hwnd))
            and win32gui.IsWindowVisible(hwnd)
            and not win32gui.IsIconic(hwnd)
            and win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid()
            and win32gui.GetClassName(hwnd) not in _DESKTOP_SHELL_CLASSES
        )
    except win32gui.error:
        return False


def fullscreen_app_present():
    """Detect exclusive Direct3D or an app visibly covering an entire monitor."""
    if not HAS_WIN32GUI:
        return False
    if _exclusive_fullscreen_active():
        return True
    try:
        user32 = ctypes.windll.user32
        user32.GetShellWindow.restype = wintypes.HWND
        get_ancestor = user32.GetAncestor
        get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
        get_ancestor.restype = wintypes.HWND
        shell = user32.GetShellWindow()
        shell_pid = win32process.GetWindowThreadProcessId(shell)[1] if shell else None
        monitors = [bounds for _, _, bounds in win32api.EnumDisplayMonitors()]
        windows = [win32gui.GetForegroundWindow()]
        # Include fullscreen windows on secondary monitors that never take focus.
        for left, top, right, bottom in monitors:
            width, height = right - left, bottom - top
            windows.append(win32gui.WindowFromPoint((left + width // 2, top + height // 2)))
            windows.append(win32gui.WindowFromPoint((left + width // 4, top + height // 4)))
            windows.append(win32gui.WindowFromPoint((right - width // 4, bottom - height // 4)))
    except win32gui.error:
        return False

    own_pid = os.getpid()
    checked = {0, None, shell}
    for window in dict.fromkeys(windows):
        if window in checked:
            continue
        try:
            root = get_ancestor(window, _GA_ROOT) or window
            if root in checked:
                continue
            checked.add(root)
            frame = _fullscreen_candidate_bounds(root, own_pid, shell_pid)
        except win32gui.error:
            # An app can exit between enumerating its HWND and reading its bounds.
            continue
        if frame:
            x1, y1, x2, y2 = frame
            if any(x1 <= left and y1 <= top and x2 >= right and y2 >= bottom
                   for left, top, right, bottom in monitors):
                return True
    return False


class ForegroundWindowHook:
    """Deliver Windows foreground notifications on the Qt message-loop thread."""

    def __init__(self, callback):
        procedure = ctypes.WINFUNCTYPE(
            None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
            wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
        )
        self._procedure = procedure(lambda *_: callback())
        user32 = ctypes.windll.user32
        register = user32.SetWinEventHook
        register.argtypes = (
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, procedure,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        )
        register.restype = wintypes.HANDLE
        self._unhook = user32.UnhookWinEvent
        self._unhook.argtypes = (wintypes.HANDLE,)
        self._unhook.restype = wintypes.BOOL
        event_system_foreground = 0x0003
        winevent_outofcontext = 0
        self._handle = register(
            event_system_foreground, event_system_foreground, None, self._procedure,
            0, 0, winevent_outofcontext,
        )

    def stop(self):
        if self._handle:
            self._unhook(self._handle)
            self._handle = None


def clear_icon_cache():
    _ICON_CACHE.clear()


def acquire_single_instance_mutex(name="Local\\HakimiDesktopDock_Mutex_v1"):
    """Acquire a Windows named mutex. Returns (handle, already_exists)."""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name)
        last_err = kernel32.GetLastError()
        # ERROR_ALREADY_EXISTS = 183
        return handle, (last_err == 183)
    except Exception:
        return None, False


def release_single_instance_mutex(handle):
    """Release and close the Windows single-instance mutex handle."""
    if not handle:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def _get_window_long_ptr(hwnd, index):
    user32 = ctypes.windll.user32
    fn = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    fn.argtypes = [wintypes.HWND, ctypes.c_int]
    fn.restype = ctypes.c_ssize_t
    return fn(hwnd, index)


def _set_window_long_ptr(hwnd, index, value):
    user32 = ctypes.windll.user32
    fn = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    fn.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    fn.restype = ctypes.c_ssize_t
    return fn(hwnd, index, value)


def get_window_exstyle(hwnd):
    """Return Win32 GWL_EXSTYLE flags for a window handle."""
    if not hwnd:
        return 0
    try:
        return int(_get_window_long_ptr(wintypes.HWND(int(hwnd)), -20))
    except Exception:
        return 0


def apply_tool_window_exstyle(hwnd):
    """Set WS_EX_TOOLWINDOW and clear WS_EX_APPWINDOW so Windows taskbar hides the window."""
    if not hwnd:
        return False
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_FRAMECHANGED = 0x0020
    try:
        h = wintypes.HWND(int(hwnd))
        ex = _get_window_long_ptr(h, GWL_EXSTYLE)
        new_ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if new_ex != ex:
            _set_window_long_ptr(h, GWL_EXSTYLE, new_ex)
            ctypes.windll.user32.SetWindowPos(
                h,
                0,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        return True
    except Exception:
        return False


def get_memory_usage_mb():
    """Return current process working set memory in MB via Win32 API."""
    try:
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        hproc = k32.GetCurrentProcess()
        fn = getattr(k32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        fn.restype = wintypes.BOOL
        if fn(hproc, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024 * 1024), 2)
    except Exception:
        pass
    return 0.0


def get_desktop_dirs():
    """Return (user_desktop, public_desktop) paths."""
    user_desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    drive = os.environ.get("SystemDrive") or os.path.splitdrive(user_desktop)[0]
    public_profile = os.environ.get("PUBLIC") or os.path.join(drive + os.sep, "Users", "Public")
    public_desktop = os.path.join(public_profile, "Desktop")
    try:
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_DESKTOPDIRECTORY = 0x0010, CSIDL_COMMON_DESKTOPDIRECTORY = 0x0019
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            user_desktop = buf.value
        buf2 = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0019, None, 0, buf2) == 0 and buf2.value:
            public_desktop = buf2.value
    except Exception:
        pass
    return user_desktop, public_desktop


def get_start_menu_dirs():
    """Get the current-user and common Start Menu Programs directories."""
    paths = []
    for csidl, variable in ((0x0002, "APPDATA"), (0x0017, "PROGRAMDATA")):
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
            paths.append(buf.value)
        elif os.environ.get(variable):
            paths.append(os.path.join(os.environ[variable], "Microsoft", "Windows", "Start Menu", "Programs"))
    return tuple(dict.fromkeys(paths))


@contextmanager
def shortcut_com_session():
    """Own a COM apartment and optional WScript.Shell dispatch in this thread."""
    if not HAS_WIN32COM or getattr(_SHORTCUT_COM, "active", False):
        yield
        return
    pythoncom.CoInitialize()
    _SHORTCUT_COM.active = True
    try:
        yield
    finally:
        _SHORTCUT_COM.shell = None
        _SHORTCUT_COM.active = False
        pythoncom.CoUninitialize()


def resolve_shortcut(lnk_path):
    """Return target, arguments and description. Cache values, never COM objects."""
    if not HAS_WIN32COM or not lnk_path.lower().endswith(".lnk"):
        return "", "", ""
    try:
        st = os.stat(lnk_path)
        cache_key = (os.path.normcase(lnk_path), st.st_mtime_ns, st.st_size)
        with _LNK_CACHE_LOCK:
            if cache_key in _LNK_CACHE:
                _LNK_CACHE.move_to_end(cache_key)
                return _LNK_CACHE[cache_key]
        with shortcut_com_session():
            if getattr(_SHORTCUT_COM, "shell", None) is None:
                _SHORTCUT_COM.shell = win32com.client.Dispatch("WScript.Shell")
            shortcut = _SHORTCUT_COM.shell.CreateShortcut(lnk_path)
            try:
                res = (shortcut.TargetPath or "", shortcut.Arguments or "", shortcut.Description or "")
            finally:
                del shortcut
        with _LNK_CACHE_LOCK:
            _LNK_CACHE[cache_key] = res
            if len(_LNK_CACHE) > _LNK_CACHE_MAX:
                _LNK_CACHE.popitem(last=False)
        return res
    except Exception:
        return "", "", ""


def extract_icon_pixmap(path, size=44):
    """Extract a crisp native Windows icon pixmap with bounded LRU caching."""
    global _ICON_PROVIDER
    if _ICON_PROVIDER is None:
        _ICON_PROVIDER = QFileIconProvider()

    try:
        mtime = int(os.path.getmtime(path))
    except Exception:
        mtime = 0
    key = (os.path.normcase(path), size, mtime)
    if key in _ICON_CACHE:
        _ICON_CACHE.move_to_end(key)
        return _ICON_CACHE[key]

    info = QFileInfo(path)
    icon = _ICON_PROVIDER.icon(info)
    pm = icon.pixmap(QSize(size, size))
    if pm.isNull():
        pm = QPixmap(size, size)
        pm.fill()
    _ICON_CACHE[key] = pm
    if len(_ICON_CACHE) > _ICON_CACHE_MAX:
        _ICON_CACHE.popitem(last=False)
    return pm


def launch_item(path, as_admin=False):
    """Launch an application, folder, or file using Windows Shell."""
    if not os.path.exists(path):
        return False, "文件或目标不存在"
    try:
        if as_admin:
            res = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", path, None, os.path.dirname(path) or None, 1
            )
            if int(res) <= 32:
                return False, f"管理员启动被取消或失败 (code {res})"
            return True, ""
        os.startfile(path)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def open_in_explorer(path):
    """Open Explorer selecting the given file or folder."""
    if not os.path.exists(path):
        return
    if os.path.isdir(path):
        subprocess.Popen(["explorer.exe", path])
    else:
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)])


def open_properties(path):
    """Show the native Windows Properties dialog for a file/folder/shortcut."""
    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = 0x0000000C  # SEE_MASK_INVOKEIDLIST
    sei.lpVerb = "properties"
    sei.lpFile = os.path.normpath(path)
    sei.nShow = 1
    ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))


def find_vscode_exe():
    local = os.environ.get("LOCALAPPDATA")
    roots = [os.path.join(local, "Programs") if local else None,
             os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles")]
    candidates = [shutil.which("code")] + [
        os.path.join(root, "Microsoft VS Code", "Code.exe") for root in roots if root
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def open_folder_in_vscode(folder_path):
    exe = find_vscode_exe()
    if not exe:
        return False
    subprocess.Popen([exe, folder_path], creationflags=0x08000000)
    return True


def open_folder_in_terminal(folder_path):
    wt = shutil.which("wt")
    if wt:
        subprocess.Popen([wt, "-d", folder_path])
    else:
        subprocess.Popen(["powershell.exe", "-NoExit"], cwd=folder_path)


def _find_desktop_listview():
    """Find the native Windows Desktop SHELLDLL_DefView / SysListView32 handle."""
    if not HAS_WIN32GUI:
        return None
    progman = win32gui.FindWindow("Progman", None)
    defview = win32gui.FindWindowEx(progman, 0, "SHELLDLL_DefView", None) if progman else 0
    if not defview:
        found = []

        def _enum_cb(hwnd, _):
            dv = win32gui.FindWindowEx(hwnd, 0, "SHELLDLL_DefView", None)
            if dv:
                found.append(dv)
            return True

        win32gui.EnumWindows(_enum_cb, None)
        defview = found[0] if found else 0
    if not defview:
        return None
    return defview


def are_desktop_icons_visible():
    defview = _find_desktop_listview()
    if not defview or not HAS_WIN32GUI:
        return True
    return bool(win32gui.IsWindowVisible(defview))


def set_desktop_icons_visible(visible):
    defview = _find_desktop_listview()
    if not defview or not HAS_WIN32GUI:
        return False
    win32gui.ShowWindow(defview, win32con.SW_SHOW if visible else win32con.SW_HIDE)
    return True


def toggle_desktop_icons():
    cur = are_desktop_icons_visible()
    set_desktop_icons_visible(not cur)
    return not cur


AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "HakimiDesktopDock"


def is_autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, AUTOSTART_NAME)
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart(enabled, script_path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}"'
                else:
                    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                    exe = pythonw if os.path.isfile(pythonw) else sys.executable
                    cmd = f'"{exe}" "{os.path.abspath(script_path)}"'
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.0f} KB"
    if size_bytes < 1024 ** 3:
        return f"{size_bytes / (1024 ** 2):.1f} MB"
    return f"{size_bytes / (1024 ** 3):.2f} GB"
