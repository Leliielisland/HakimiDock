import hashlib
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from app_bar import AppOrganizerBar
from config_manager import BAR_KEYS, DEFAULT_HOTKEYS, ConfigManager, default_data_dir, resolve_data_dir
from desktop_scanner import compute_scan_signature
from files_bar import FilesOrganizerBar
from hotkeys import GlobalHotkeyManager
from scan_worker import DesktopScanQueue
from settings_dialog import PathRecoveryDialog, SettingsDialog
from win_utils import (
    ForegroundWindowHook,
    acquire_single_instance_mutex,
    foreground_window_maximized,
    fullscreen_app_present,
    get_desktop_dirs,
    is_autostart_enabled,
    release_single_instance_mutex,
    set_autostart,
    toggle_desktop_icons,
)

SERVER_NAME = "HakimiDesktopDock_SingleInstance_v1"
MUTEX_NAME = "Local\\HakimiDesktopDock_Mutex_v1"
RESTART_EXIT_CODE = 73
_LOG = logging.getLogger("hakimi_dock")


def instance_scope():
    if not os.environ.get("HAKIMI_DOCK_DATA_DIR"):
        return ""
    profile = os.path.normcase(os.path.realpath(resolve_data_dir()))
    if profile == os.path.normcase(os.path.realpath(default_data_dir())):
        return ""
    return "_" + hashlib.sha256(os.fsencode(profile)).hexdigest()[:24]


def install_logging(data_dir):
    path = os.path.join(data_dir, "logs", "app.log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    _LOG.setLevel(logging.INFO)
    _LOG.addHandler(handler)

    def _hook(exc_type, exc_value, exc_tb):
        _LOG.error("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook
    return handler


def create_tray_icon():
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "hakimi-dock.ico")
    if os.path.isfile(icon_path):
        icon = QIcon(icon_path)
        if not icon.isNull():
            return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, 64, 64)
    grad.setColorAt(0.0, QColor("#0EA5E9"))
    grad.setColorAt(1.0, QColor("#14B8A6"))
    p.setBrush(grad)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 15, 15)

    p.setBrush(QColor("#FFFFFF"))
    p.drawRoundedRect(15, 15, 14, 14, 4, 4)
    p.drawRoundedRect(35, 15, 14, 14, 4, 4)
    p.drawRoundedRect(15, 35, 14, 14, 4, 4)

    p.setBrush(QColor("#FBBF24"))
    p.drawRoundedRect(35, 35, 14, 14, 4, 4)
    p.end()
    return QIcon(pm)


class DockController:
    def __init__(self, app, config_path=None):
        start = time.perf_counter()
        self.app = app
        self.config_manager = ConfigManager(config_path)
        if self.config_manager.is_new:
            screen_rect = app.primaryScreen().availableGeometry()
            self.config_manager.reset_positions(screen_rect)

        self.theme = self.config_manager.theme_registry.get(self.config_manager.get("theme"))
        self._last_signature = None
        self._closing = False
        self._recovery_dialog = None
        self._hotkey_failures = []
        self._scanner = DesktopScanQueue()
        self._scanner.completed.connect(self._on_scan_completed)
        self._scanner.failed.connect(self._on_scan_failed)
        self.app.aboutToQuit.connect(self._scanner.stop)

        self.app_bar = AppOrganizerBar(self.config_manager, self.theme)
        self.files_bar = FilesOrganizerBar(self.config_manager, self.theme)

        self.app_bar.restore_geometry_from_config()
        self.files_bar.restore_geometry_from_config()

        self._connect_signals()
        self._setup_screen_listeners()
        self._setup_watcher()
        self._setup_tray()
        self._setup_hotkeys()
        self._setup_single_instance_server()
        self._setup_fullscreen_visibility()

        self.refresh_all(force=True)
        self.app_bar.show_with_fade()
        self.files_bar.show_with_fade()
        _LOG.info("Dock windows initialized in %.1f ms", (time.perf_counter() - start) * 1000)

        if self.config_manager.recovered_from_backup:
            self.tray.showMessage(
                "哈基米桌面收纳栏",
                "检测到主配置异常，已自动从备份恢复你的分类与布局。",
                QSystemTrayIcon.Information,
                4000,
            )

    def _connect_signals(self):
        self.app_bar.visibility_changed.connect(self._sync_tray_menu_state)
        self.files_bar.visibility_changed.connect(self._sync_tray_menu_state)
        self.app_bar.refresh_requested.connect(lambda: self.refresh_all(force=True))
        self.files_bar.refresh_requested.connect(lambda: self.refresh_all(force=True))
        self.app_bar.theme_changed.connect(self.change_theme)
        self.files_bar.theme_changed.connect(self.change_theme)
        self.app_bar.hakimi_decor_toggled.connect(self.toggle_hakimi_decor)
        self.files_bar.hakimi_decor_toggled.connect(self.toggle_hakimi_decor)
        self.app_bar.settings_requested.connect(self.open_settings)
        self.files_bar.settings_requested.connect(self.open_settings)
        self.app_bar.reset_self_requested.connect(lambda: self.reset_single_bar("app_bar"))
        self.files_bar.reset_self_requested.connect(lambda: self.reset_single_bar("files_bar"))
        self.app_bar.show_files_bar_requested.connect(self.reveal_files_bar)
        self.app_bar.workspace_changed.connect(self.switch_workspace)

    def _setup_hotkeys(self):
        self.hotkeys = GlobalHotkeyManager(self.app, self.app)
        self.hotkeys.triggered.connect(self._on_hotkey_triggered)
        self._reregister_hotkeys()

    def _reregister_hotkeys(self):
        hk_cfg = self.config_manager.get("hotkeys", DEFAULT_HOTKEYS)
        self._hotkey_failures = self.hotkeys.register_from_config(hk_cfg)

    def _on_hotkey_triggered(self, action):
        if action.startswith("toggle_") and not self._fullscreen_allows_interaction():
            return
        if action == "toggle_bars":
            any_hidden = (
                not self.app_bar.isVisible()
                or not self.files_bar.isVisible()
                or self.app_bar._collapsed
                or self.files_bar._collapsed
                or self.app_bar._edge_hidden
                or self.files_bar._edge_hidden
            )
            if any_hidden:
                self.show_both_bars()
            else:
                self.collapse_both_bars()
        elif action == "toggle_app_bar":
            self._toggle_single_bar(self.app_bar)
        elif action == "toggle_files_bar":
            self._toggle_single_bar(self.files_bar)
        elif action.startswith("workspace_"):
            ws_id = action.split("workspace_", 1)[1]
            self.switch_workspace(ws_id, notify=True)

    def _toggle_single_bar(self, bar):
        if not bar.isVisible() or bar._edge_hidden or bar._collapsed:
            self._show_single_bar(bar)
        else:
            bar.set_collapsed(True)

    def _setup_fullscreen_visibility(self):
        self._fullscreen_hidden = False
        self._fullscreen_clear_since = None
        self._fullscreen_timer = QTimer(self.app)
        self._fullscreen_timer.setSingleShot(True)
        self._fullscreen_timer.timeout.connect(self._sync_fullscreen_visibility)
        self._foreground_hook = ForegroundWindowHook(self._queue_fullscreen_sync)
        self.app.aboutToQuit.connect(self._stop_fullscreen_visibility)
        for bar in (self.app_bar, self.files_bar):
            bar.fullscreen_allows_interaction = self._fullscreen_allows_interaction
        self._sync_fullscreen_visibility()

    def _queue_fullscreen_sync(self):
        if not self._closing:
            self._fullscreen_timer.start(0)

    def _fullscreen_allows_interaction(self):
        return not self._fullscreen_hidden and not self._should_hide_bars()

    def _should_hide_bars(self):
        return fullscreen_app_present() or (
            self.config_manager.get("hide_on_maximized") and foreground_window_maximized()
        )

    def _sync_fullscreen_visibility(self):
        if self._closing:
            return
        hidden = self._should_hide_bars()
        if hidden:
            self._fullscreen_clear_since = None
        elif self._fullscreen_hidden:
            now = time.monotonic()
            if self._fullscreen_clear_since is None:
                self._fullscreen_clear_since = now
            # Let the window state settle before restoring either bar.
            hidden = now - self._fullscreen_clear_since < 0.2
        self._fullscreen_hidden = hidden
        for bar in (self.app_bar, self.files_bar):
            bar.set_fullscreen_hidden(hidden)
        # The foreground window can change state without changing its HWND.
        self._fullscreen_timer.start(250)

    def _stop_fullscreen_visibility(self):
        self._fullscreen_timer.stop()
        self._foreground_hook.stop()

    def _setup_screen_listeners(self):
        self._screen_timer = QTimer()
        self._screen_timer.setSingleShot(True)
        self._screen_timer.timeout.connect(self.ensure_all_on_screen)
        self.app.screenAdded.connect(self._on_screens_changed)
        self.app.screenRemoved.connect(self._on_screens_changed)
        self._on_screens_changed()

    def _on_screens_changed(self, _screen=None):
        for scr in self.app.screens():
            for signal in (scr.geometryChanged, scr.availableGeometryChanged, scr.logicalDotsPerInchChanged):
                try:
                    signal.connect(self._on_screen_geometry_changed, Qt.UniqueConnection)
                except TypeError:
                    pass  # Already connected for this screen.
        self._on_screen_geometry_changed()

    def _on_screen_geometry_changed(self, _value=None):
        self._screen_timer.start(0)

    def ensure_all_on_screen(self):
        self.app_bar.ensure_on_screen()
        self.files_bar.ensure_on_screen()

    def _setup_watcher(self):
        self._debounce = QTimer()
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(350)
        self._debounce.timeout.connect(lambda: self.refresh_all(force=False))

        self.watcher = QFileSystemWatcher()
        user_d, pub_d = get_desktop_dirs()
        for d in {user_d, pub_d}:
            if os.path.isdir(d):
                self.watcher.addPath(d)
        self.watcher.directoryChanged.connect(lambda _: self._debounce.start())

        self._poll_timer = QTimer()
        self._poll_timer.setInterval(30000)
        self._poll_timer.timeout.connect(lambda: self.refresh_all(force=False))
        self._poll_timer.start()

    def _setup_tray(self):
        if hasattr(self, "tray") and self.tray is not None:
            return
        self.tray = QSystemTrayIcon(create_tray_icon(), self.app)
        self.tray.setToolTip("哈基米桌面收纳栏（独立双栏 · 后台常驻）")
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self._sync_tray_menu_state)

        self.act_toggle_app = QAction("显示／隐藏应用收纳栏", self.tray_menu)
        self.act_toggle_app.setCheckable(True)
        self.act_toggle_app.triggered.connect(self.toggle_app_bar_visibility)
        self.tray_menu.addAction(self.act_toggle_app)

        self.act_toggle_files = QAction("显示／隐藏文件收纳栏", self.tray_menu)
        self.act_toggle_files.setCheckable(True)
        self.act_toggle_files.triggered.connect(self.toggle_files_bar_visibility)
        self.tray_menu.addAction(self.act_toggle_files)

        self.act_toggle_all = QAction("显示／隐藏全部收纳栏", self.tray_menu)
        self.act_toggle_all.triggered.connect(self.toggle_all_bars_visibility)
        self.tray_menu.addAction(self.act_toggle_all)

        self.tray_menu.addSeparator()

        self.tray_ws_menu = self.tray_menu.addMenu("🌐 切换工作空间预设")
        self._rebuild_tray_workspaces()

        act_refresh = QAction("↻ 刷新桌面", self.tray_menu)
        act_refresh.triggered.connect(lambda: self.refresh_all(force=True))
        self.tray_menu.addAction(act_refresh)

        act_desk_icons = QAction("显示/隐藏系统桌面图标", self.tray_menu)
        act_desk_icons.triggered.connect(lambda: toggle_desktop_icons())
        self.tray_menu.addAction(act_desk_icons)

        act_reset = QAction("📐 重置双栏默认位置", self.tray_menu)
        act_reset.triggered.connect(self.reset_layout)
        self.tray_menu.addAction(act_reset)

        self.tray_menu.addSeparator()

        self.act_settings = QAction("⚙ 打开设置", self.tray_menu)
        self.act_settings.triggered.connect(self.open_settings)
        self.tray_menu.addAction(self.act_settings)

        self.act_autostart = QAction("开机自启动", self.tray_menu)
        self.act_autostart.setCheckable(True)
        self.act_autostart.triggered.connect(self._on_tray_autostart_toggled)
        self.tray_menu.addAction(self.act_autostart)

        self.tray_menu.addSeparator()
        self.act_restart = QAction("重新启动收纳栏", self.tray_menu)
        self.act_restart.triggered.connect(self.restart_app)
        self.tray_menu.addAction(self.act_restart)

        self.act_quit = QAction("退出程序", self.tray_menu)
        self.act_quit.triggered.connect(self.quit_app)
        self.tray_menu.addAction(self.act_quit)

        self._sync_tray_menu_state()
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _sync_tray_menu_state(self):
        if not hasattr(self, "act_toggle_app"):
            return
        app_vis = self.app_bar.is_requested_visible()
        files_vis = self.files_bar.is_requested_visible()

        self.act_toggle_app.setChecked(app_vis)
        self.act_toggle_app.setText("隐藏应用收纳栏" if app_vis else "显示应用收纳栏")

        self.act_toggle_files.setChecked(files_vis)
        self.act_toggle_files.setText("隐藏文件收纳栏" if files_vis else "显示文件收纳栏")

        any_vis = app_vis or files_vis
        self.act_toggle_all.setText("隐藏全部收纳栏" if any_vis else "显示全部收纳栏")

        self.act_autostart.setChecked(is_autostart_enabled())

    def _on_tray_autostart_toggled(self, checked):
        set_autostart(bool(checked), os.path.abspath(__file__))
        self._sync_tray_menu_state()

    def _show_single_bar(self, bar):
        bar.show()
        bar.wake_from_edge()
        bar.set_collapsed(False)
        if bar.isVisible():
            bar.raise_()
            bar.activateWindow()

    def toggle_app_bar_visibility(self):
        if self.app_bar.is_requested_visible():
            self.app_bar.hide()
        else:
            self._show_single_bar(self.app_bar)
        self._sync_tray_menu_state()

    def toggle_files_bar_visibility(self):
        if self.files_bar.is_requested_visible():
            self.files_bar.hide()
        else:
            self._show_single_bar(self.files_bar)
        self._sync_tray_menu_state()

    def toggle_all_bars_visibility(self):
        if self.app_bar.is_requested_visible() or self.files_bar.is_requested_visible():
            self.hide_both_bars()
        else:
            self.show_both_bars()
        self._sync_tray_menu_state()

    def hide_both_bars(self):
        self.app_bar.hide()
        self.files_bar.hide()
        self._sync_tray_menu_state()

    def _rebuild_tray_workspaces(self):
        if not hasattr(self, "tray_ws_menu"):
            return
        self.tray_ws_menu.clear()
        active_id = self.config_manager.get_active_workspace().get("id", "all")
        for ws in self.config_manager.get_workspaces():
            prefix = "✓ " if ws["id"] == active_id else "   "
            act = QAction(f"{prefix}{ws.get('icon', '✨')} {ws['name']}", self.tray_ws_menu)
            wid = ws["id"]
            act.triggered.connect(lambda _=False, w_id=wid: self.switch_workspace(w_id))
            self.tray_ws_menu.addAction(act)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_both_bars()

    def _setup_single_instance_server(self):
        name = SERVER_NAME + instance_scope()
        QLocalServer.removeServer(name)
        self.ipc_server = QLocalServer()
        self.ipc_server.listen(name)
        self.ipc_server.newConnection.connect(self._handle_ipc_connection)

    def _handle_ipc_connection(self):
        sock = self.ipc_server.nextPendingConnection()
        if sock:
            sock.readyRead.connect(lambda: self._on_ipc_data(sock))

    def _on_ipc_data(self, sock):
        data = bytes(sock.readAll()).decode("utf-8", errors="ignore")
        sock.close()
        if "SHOW" in data:
            self.show_both_bars()

    def refresh_all(self, force=False):
        if not self._closing:
            self._scanner.request(self.config_manager.scan_snapshot(), force)

    def _on_scan_completed(self, result, bindings, force, elapsed_ms, recovery_items=()):
        if self._closing:
            return False
        recovery_dialog = getattr(self, "_recovery_dialog", None)
        try:
            self.config_manager.apply_scan_bindings(bindings)
        except OSError:
            _LOG.exception("Cannot persist recovered item bindings")
            if recovery_dialog is not None:
                recovery_dialog.scan_failed()
            return False
        if recovery_dialog is not None:
            recovery_dialog.set_results(recovery_items)
        apps, folders, files = result
        sig = compute_scan_signature(apps, folders, files, self.config_manager)
        if not force and sig == self._last_signature:
            return False
        self._last_signature = sig
        self.app_bar.set_apps(apps)
        self.files_bar.set_items(folders, files)
        _LOG.debug("Desktop scan took %.1f ms for %d items", elapsed_ms, len(apps) + len(folders) + len(files))
        return True

    def _on_scan_failed(self, error):
        _LOG.error("Desktop scan failed; it can be retried on the next refresh\n%s", error)
        recovery_dialog = getattr(self, "_recovery_dialog", None)
        if recovery_dialog is not None:
            recovery_dialog.scan_failed()

    def change_theme(self, theme_id):
        self.theme = self.config_manager.theme_registry.get(theme_id)
        self.config_manager.set("theme", self.theme["id"])
        self.app_bar.apply_theme(self.theme)
        self.files_bar.apply_theme(self.theme)

    def toggle_hakimi_decor(self, enabled):
        mode = "minimal" if enabled else "off"
        self.config_manager.set("gemini_decor_mode", mode)
        for bar in (self.app_bar, self.files_bar):
            bar.surface.decoration.set_mode(mode)

    def switch_workspace(self, ws_id, notify=False):
        ws = self.config_manager.set_active_workspace(ws_id, persist=False)
        if not ws:
            return
        if not self.apply_scene_layout(ws_id):
            self.config_manager.save()
        self.app_bar.set_workspace_updated()
        self.files_bar.apply_workspace_filter(ws.get("files_filter", "all"))
        self._rebuild_tray_workspaces()
        if notify and hasattr(self, "tray"):
            self.tray.showMessage(
                "切换工作空间",
                f"已切换至：{ws.get('icon', '✨')} {ws['name']}",
                QSystemTrayIcon.Information,
                1800,
            )

    def save_scene_layout(self, workspace_id):
        """Explicitly capture each bar's current layout for a workspace."""
        return self.config_manager.set_scene_layout(
            workspace_id, {key: getattr(self, key).layout_state() for key in BAR_KEYS},
        )

    def apply_scene_layout(self, workspace_id):
        """Restore the bars present in an opt-in scene when its workspace is selected."""
        layout = self.config_manager.get_scene_layout(workspace_id)
        if not layout:
            return False
        for key, state in layout.items():
            self.config_manager.update_bar_state(key, state, persist=False)
        self.config_manager.save()
        for key in layout:
            bar = getattr(self, key)
            bar.restore_geometry_from_config()
            bar._update_pin_button_ui()
        return True

    def show_both_bars(self):
        self.app_bar.show()
        self.files_bar.show()
        self.app_bar.wake_from_edge()
        self.files_bar.wake_from_edge()
        self.app_bar.set_collapsed(False)
        self.files_bar.set_collapsed(False)
        if self.app_bar.isVisible():
            self.app_bar.raise_()
        if self.files_bar.isVisible():
            self.files_bar.raise_()
        if self.app_bar.isVisible():
            self.app_bar.activateWindow()
        self._sync_tray_menu_state()

    def reveal_files_bar(self):
        self._show_single_bar(self.files_bar)

    def collapse_both_bars(self):
        self.app_bar.set_collapsed(True)
        self.files_bar.set_collapsed(True)

    def reset_single_bar(self, bar_key):
        screen_rect = self.app.primaryScreen().availableGeometry()
        self.config_manager.reset_single_bar_position(bar_key, screen_rect)
        target_bar = self.app_bar if bar_key == "app_bar" else self.files_bar
        target_bar.restore_geometry_from_config()
        target_bar.show()

    def reset_layout(self):
        screen_rect = self.app.primaryScreen().availableGeometry()
        self.config_manager.reset_positions(screen_rect)
        self.app_bar.restore_geometry_from_config()
        self.files_bar.restore_geometry_from_config()
        self.app_bar.show()
        self.files_bar.show()

    def open_settings(self):
        if self._recovery_dialog is not None:
            self._recovery_dialog.raise_()
            self._recovery_dialog.activateWindow()
            return
        parent_win = self.app_bar if self.app_bar.isVisible() else None
        dlg = SettingsDialog(
            self.config_manager,
            os.path.abspath(__file__),
            hotkey_failures=self._hotkey_failures,
            parent=parent_win,
        )
        dlg.settings_applied.connect(self._on_settings_applied)
        dlg.config_reloaded.connect(self._on_config_reloaded)
        dlg.reset_layout_requested.connect(self.reset_layout)
        dlg.unhide_all_requested.connect(lambda: self.refresh_all(force=True))
        dlg.workspace_selected.connect(self.switch_workspace)
        dlg.exec()
        if dlg.recovery_requested and not self._closing:
            self.open_path_recovery(parent_win, dlg.styleSheet())
        self._sync_tray_menu_state()

    def open_path_recovery(self, parent, stylesheet):
        dialog = PathRecoveryDialog(self.config_manager, parent)
        dialog.setStyleSheet(stylesheet)
        dialog.refresh_requested.connect(self.refresh_all)
        self._recovery_dialog = dialog
        try:
            self.refresh_all()
            dialog.exec()
        finally:
            self._recovery_dialog = None

    def _on_settings_applied(self):
        self.theme = self.config_manager.theme_registry.get(self.config_manager.get("theme"))
        self.app_bar._apply_window_flags()
        self.files_bar._apply_window_flags()
        if self.app_bar.is_pinned_visible():
            self.app_bar.wake_from_edge()
        if self.files_bar.is_pinned_visible():
            self.files_bar.wake_from_edge()
        self.app_bar.apply_theme(self.theme)
        self.files_bar.apply_theme(self.theme)
        self.app_bar.update_workspace_button()
        self._rebuild_tray_workspaces()
        self._reregister_hotkeys()
        self.refresh_all(force=True)

    def _on_config_reloaded(self):
        self.app_bar.restore_geometry_from_config()
        self.files_bar.restore_geometry_from_config()
        self._on_settings_applied()
        self.app_bar.set_workspace_updated()

    def quit_app(self):
        self._shutdown(restart=False)

    def restart_app(self):
        self._shutdown(restart=True)

    def _shutdown(self, restart):
        if self._closing:
            return
        self._closing = True
        try:
            self.app_bar.save_geometry_to_config()
            self.files_bar.save_geometry_to_config()
        except OSError:
            _LOG.exception("Could not save the dock layouts")
            if restart:
                self._closing = False
                QMessageBox.warning(None, "无法重新启动", "无法保存双栏布局。请检查配置目录后重试。")
                return

        if hasattr(self, "_screen_timer"):
            self._screen_timer.stop()
        if hasattr(self, "_poll_timer"):
            self._poll_timer.stop()
        if hasattr(self, "_debounce"):
            self._debounce.stop()
        if hasattr(self, "_foreground_hook"):
            self._stop_fullscreen_visibility()
        self._scanner.stop()
        if hasattr(self, "hotkeys"):
            self.hotkeys.cleanup()
        self.app_bar.force_close()
        self.files_bar.force_close()
        if hasattr(self, "ipc_server") and self.ipc_server is not None:
            self.ipc_server.close()
        if hasattr(self, "tray") and self.tray is not None:
            self.tray.hide()
            self.tray.deleteLater()
        release_single_instance_mutex(getattr(self.app, "_mutex_handle", None))
        self.app._mutex_handle = None
        if restart:
            self.app.exit(RESTART_EXIT_CODE)
        else:
            self.app.quit()


def notify_existing_instance():
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME + instance_scope())
    if sock.waitForConnected(250):
        sock.write(b"SHOW")
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def launch_replacement(arguments):
    command = [sys.executable]
    environment = os.environ.copy()
    if getattr(sys, "frozen", False):
        # Tell the PyInstaller bootloader this process has an independent lifetime.
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        command.append(os.path.abspath(__file__))
    command.extend(arguments)
    subprocess.Popen(command, env=environment, creationflags=subprocess.DETACHED_PROCESS)


def main():
    arguments = sys.argv[1:]
    mutex_handle, already_exists = acquire_single_instance_mutex(MUTEX_NAME + instance_scope())
    if already_exists:
        notify_existing_instance()
        sys.exit(0)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(create_tray_icon())
    app._mutex_handle = mutex_handle

    if notify_existing_instance():
        sys.exit(0)

    install_logging(resolve_data_dir())
    controller = DockController(app)
    app._controller = controller
    exit_code = app.exec()
    if exit_code == RESTART_EXIT_CODE:
        try:
            launch_replacement(arguments)
        except OSError:
            _LOG.exception("Could not launch a replacement dock process")
            QMessageBox.critical(None, "重新启动失败", "无法启动收纳栏。请用原来的启动方式重新打开。")
            sys.exit(1)
        exit_code = 0
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
