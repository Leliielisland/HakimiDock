import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from ctypes import addressof
from ctypes.wintypes import MSG
from pathlib import Path
from unittest.mock import Mock, call, patch

from PySide6.QtCore import (
    QAbstractAnimation, QCoreApplication, QEvent, QMimeData, QPoint, QPointF, QRect, Qt, QUrl,
)
from PySide6.QtGui import QColor, QCursor, QDragEnterEvent, QDropEvent, QEnterEvent, QImage, QKeySequence, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMenu, QPushButton, QSystemTrayIcon

from app_bar import RECENT_FILTER, AppOrganizerBar
from config_manager import DEFAULT_CONFIG, ConfigManager, norm_path, resolve_data_dir
from desktop_scanner import DesktopItem, compute_scan_signature, scan_desktop
from files_bar import FilesOrganizerBar
from fuzzy_search import ranked_matches
from hotkeys import GlobalHotkeyManager, parse_hotkey_string
from main import RESTART_EXIT_CODE, DockController, install_logging, launch_replacement
from scan_worker import DesktopScanQueue
from settings_dialog import PathRecoveryDialog, SettingsDialog
from themes import ThemeRegistry, get_theme
from ui_widgets import MIME_HAKIMI_ITEM, ItemTileWidget, clamp_to_screen, screen_for_rect
from win_utils import (
    acquire_single_instance_mutex,
    fullscreen_app_present,
    get_memory_usage_mb,
    get_window_exstyle,
    open_folder_in_terminal,
    set_autostart,
    shortcut_com_session,
)


_APP = QApplication.instance() or QApplication([])


class TestDesktopDockStage1(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "config.json")
        self.cfg = ConfigManager(self.cfg_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_p0_config_backup_and_corrupt_recovery(self):
        self.cfg.add_category("研究工具")
        self.cfg.save()
        self.assertTrue(os.path.exists(self.cfg_path + ".bak"))

        # Corrupt main config.json
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{corrupted json!!!")

        with self.assertLogs("hakimi_dock.config", level="WARNING"):
            recovered = ConfigManager(self.cfg_path)
        self.assertTrue(recovered.recovered_from_backup)
        names = [c["name"] for c in recovered.get_categories()]
        self.assertIn("研究工具", names)

    def test_p0_config_sanitization_bounds(self):
        self.cfg.set("opacity", 0.1, persist=False)
        self.cfg.set("icon_size", 500, persist=False)
        self.cfg.set("item_spacing", -3, persist=True)
        reloaded = ConfigManager(self.cfg_path)
        self.assertGreaterEqual(reloaded.get("opacity"), 0.45)
        self.assertLessEqual(reloaded.get("icon_size"), 72)
        self.assertGreaterEqual(reloaded.get("item_spacing"), 2)

    def test_p0_safe_remove_never_deletes_original_file(self):
        ext_file = os.path.join(self.tmpdir.name, "keep_me.txt")
        with open(ext_file, "w", encoding="utf-8") as f:
            f.write("important data")

        self.assertTrue(self.cfg.add_custom_item(ext_file, bar="files"))
        apps, folders, files = scan_desktop(self.cfg)
        self.assertTrue(any(f.path == ext_file for f in files))

        # Remove from dock -> file on disk MUST remain intact
        self.cfg.remove_item_from_dock(ext_file)
        self.assertTrue(os.path.exists(ext_file))
        apps2, folders2, files2 = scan_desktop(self.cfg)
        self.assertFalse(any(f.path == ext_file for f in files2))

    def test_p0_single_instance_mutex(self):
        name = f"Local\\HakimiTestMutex_{os.getpid()}"
        h1, exists1 = acquire_single_instance_mutex(name)
        self.assertIsNotNone(h1)
        self.assertFalse(exists1)
        h2, exists2 = acquire_single_instance_mutex(name)
        self.assertTrue(exists2)

    def test_p0_scan_signature_and_multi_monitor_clamp(self):
        apps, folders, files = scan_desktop(self.cfg)
        sig1 = compute_scan_signature(apps, folders, files, self.cfg)
        sig2 = compute_scan_signature(apps, folders, files, self.cfg)
        self.assertEqual(sig1, sig2)

        bar = AppOrganizerBar(self.cfg, get_theme("dark_glass"))
        bar.setGeometry(QRect(99999, 99999, 900, 600))
        bar.ensure_on_screen()
        avail = _APP.primaryScreen().availableGeometry()
        self.assertTrue(avail.contains(bar.geometry().center()))
        bar.close()

    def test_p1_drag_add_cross_bar_move_and_reorder(self):
        ext_app = os.path.join(self.tmpdir.name, "custom_tool.bat")
        ext_a = os.path.join(self.tmpdir.name, "alpha_doc.txt")
        ext_b = os.path.join(self.tmpdir.name, "zeta_doc.txt")
        for p in (ext_app, ext_a, ext_b):
            with open(p, "w", encoding="utf-8") as f:
                f.write("echo ok")

        self.cfg.add_custom_item(ext_app, bar="apps", category_id="dev_ai")
        self.cfg.add_custom_item(ext_a, bar="files")
        self.cfg.add_custom_item(ext_b, bar="files")

        apps, folders, files = scan_desktop(self.cfg)
        self.assertTrue(any(a.path == ext_app and a.category_id == "dev_ai" for a in apps))
        self.assertTrue(any(f.path == ext_a for f in files))

        # Cross-bar move ext_app -> files
        self.cfg.set_bar_override(ext_app, "files")
        apps2, folders2, files2 = scan_desktop(self.cfg)
        self.assertFalse(any(a.path == ext_app for a in apps2))
        self.assertTrue(any(f.path == ext_app for f in files2))

        # Reorder ext_b before ext_a
        self.cfg.reorder_item("__files__", ext_b, ext_a, [ext_a, ext_b])
        _, _, files3 = scan_desktop(self.cfg)
        file_paths = [f.path for f in files3]
        self.assertLess(file_paths.index(ext_b), file_paths.index(ext_a))

    def test_qt_drop_events_add_move_and_reorder_items(self):
        theme = get_theme("dark_glass")
        apps = AppOrganizerBar(self.cfg, theme)
        files = FilesOrganizerBar(self.cfg, theme)
        for bar in (apps, files):
            self.addCleanup(bar.force_close)
            bar.resize(840, 460)
            bar.show()
        _APP.processEvents()

        def drop(widget, mime, action):
            point = QPointF(widget.rect().center())
            enter = QDragEnterEvent(point, action, mime, Qt.LeftButton, Qt.NoModifier)
            QApplication.sendEvent(widget, enter)
            self.assertTrue(enter.isAccepted())
            event = QDropEvent(point, action, mime, Qt.LeftButton, Qt.NoModifier)
            QApplication.sendEvent(widget, event)
            self.assertTrue(event.isAccepted())

        def local_files(*paths):
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
            return mime

        def item_data(item, bar, group):
            mime = QMimeData()
            payload = {"path": item.reference, "bar": bar, "group": group}
            mime.setData(MIME_HAKIMI_ITEM, json.dumps(payload).encode("utf-8"))
            return mime

        root = Path(self.tmpdir.name)
        tool = root / "工具.cmd"
        first = root / "01 文档.txt"
        second = root / "02 文档.txt"
        for path in (tool, first, second):
            path.touch()

        drop(apps, local_files(tool), Qt.CopyAction)
        drop(files, local_files(first, second), Qt.CopyAction)
        entries, _, _ = scan_desktop(self.cfg)
        tool_item = next(item for item in entries if item.path == str(tool))
        drop(files, item_data(tool_item, "app_bar", tool_item.category_id), Qt.MoveAction)

        entries, _, file_items = scan_desktop(self.cfg)
        self.assertNotIn(str(tool), [item.path for item in entries])
        self.assertIn(str(tool), [item.path for item in file_items])
        first_item = next(item for item in file_items if item.path == str(first))
        second_item = next(item for item in file_items if item.path == str(second))

        files.set_items([], [first_item, second_item])
        _APP.processEvents()
        tile = next(tile for tile in files.findChildren(ItemTileWidget) if tile.item.path == str(first))
        drop(tile, item_data(second_item, "files_bar", tile.group_key), Qt.MoveAction)
        _, _, reordered = scan_desktop(self.cfg)
        paths = [item.path for item in reordered]
        self.assertLess(paths.index(str(second)), paths.index(str(first)))

    def test_p1_autohide_pin_and_settings_dialog(self):
        theme = get_theme("dark_glass")
        app_bar = AppOrganizerBar(self.cfg, theme)
        files_bar = FilesOrganizerBar(self.cfg, theme)
        apps, folders, files = scan_desktop(self.cfg)
        app_bar.resize(980, 640)
        files_bar.resize(740, 640)
        app_bar.set_apps(apps)
        files_bar.set_items(folders, files)
        app_bar.show()
        files_bar.show()

        app_bar.set_pinned_visible(False)
        self.assertFalse(app_bar.is_pinned_visible())
        self.assertTrue(app_bar.is_auto_hide_enabled())
        with patch.object(QCursor, "pos", return_value=QPoint(-100000, -100000)):
            app_bar._perform_edge_hide()
        self.assertTrue(app_bar._edge_hidden)
        app_bar.wake_from_edge()
        self.assertFalse(app_bar._edge_hidden)

        dlg = SettingsDialog(self.cfg, os.path.abspath("main.py"), parent=app_bar)
        dlg.opacity_slider.setValue(82)
        dlg.icon_slider.setValue(48)
        dlg.spacing_slider.setValue(10)
        dlg.chk_app_autohide.setChecked(True)
        dlg.chk_files_autohide.setChecked(False)
        self.assertEqual(dlg.opacity_slider.value(), 82)
        self.assertTrue(dlg.chk_app_autohide.isChecked())
        self.assertFalse(dlg.chk_files_autohide.isChecked())
        dlg.close()

        app_bar.close()
        files_bar.close()

    def test_attached_top_frame_renders_flush_when_pinned_and_hidden(self):
        self.cfg.set("window_level", "top")
        bounds = _APP.primaryScreen().availableGeometry()
        bar = AppOrganizerBar(self.cfg, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)
        self.cfg.update_bar_state("app_bar", {
            "x": bounds.left() + 40, "y": bounds.top(), "width": 650, "height": 360,
        })
        bar.restore_geometry_from_config()
        bar.show()
        _APP.processEvents()

        def opaque_top_edge():
            image = bar.grab().toImage()
            margin = round(bar.SHADOW_MARGIN * image.devicePixelRatio())
            # Sample near the left corner as well as the middle to catch a rounded gap.
            return min(image.pixelColor(x, 0).alpha() for x in (margin + 3, image.width() // 2))

        self.assertEqual(bar.geometry().top(), bounds.top())
        self.assertEqual(bar.surface.geometry().top(), 0)
        self.assertGreater(opaque_top_edge(), 120)

        bar.set_pinned_visible(False)
        with patch.object(QCursor, "pos", return_value=QPoint(-100000, -100000)):
            bar._perform_edge_hide()
        self.assertEqual(bar._edge_side, "top")
        self.assertEqual(bar.mask().boundingRect(), QRect(0, 0, bar.width(), bar.EDGE_PEEK))
        self.assertEqual(bar.geometry().top(), bounds.top())
        self.assertGreater(opaque_top_edge(), 120)

        bar.wake_from_edge()
        self.assertTrue(bar.mask().isEmpty())
        QTest.qWait(250)
        bar.move(bounds.left() + 40, bounds.top() + 60)
        bar.ensure_on_screen(_APP.primaryScreen(), user_placement=True)
        _APP.processEvents()
        self.assertEqual(bar.surface.geometry().top(), bar.SHADOW_MARGIN)
        self.assertLess(opaque_top_edge(), 80)

    def test_gemini_modes_and_motion(self):
        self.assertEqual(self.cfg.get("gemini_decor_mode"), "minimal")
        self.cfg.set("gemini_decor_mode", "dynamic")
        bar = AppOrganizerBar(ConfigManager(self.cfg_path), get_theme("light_glass"))
        bar.show()
        decor = bar.surface.decoration
        with patch("gemini_decor.motion_enabled", return_value=True):
            decor.pulse()
            self.assertEqual(decor.animation.state(), QAbstractAnimation.State.Running)
            QTest.qWait(340)
            self.assertEqual(decor.animation.state(), QAbstractAnimation.State.Stopped)
            bar.set_collapsed(True)
            QTest.qWait(300)
            self.assertEqual(decor.level, 0.)
            bar.set_collapsed(False)
            # Resizing under the pointer may also trigger the hover feedback.
            QTest.qWait(700)
            self.assertEqual(decor.level, 1.)
        with patch("gemini_decor.motion_enabled", return_value=False):
            decor.pulse()
            self.assertEqual(decor.animation.state(), QAbstractAnimation.State.Stopped)
        for mode in ("minimal", "off"):
            decor.set_mode(mode)
            decor.pulse()
            self.assertEqual(decor.animation.state(), QAbstractAnimation.State.Stopped)
        bar.close()

    def test_gemini_legacy_settings_and_feedback(self):
        for old, expected in ((True, "minimal"), (False, "off")):
            Path(self.cfg_path).write_text(json.dumps({"hakimi_decor": old}), encoding="utf8")
            self.assertEqual(ConfigManager(self.cfg_path).get("gemini_decor_mode"), expected)
        dialog = SettingsDialog(self.cfg, "main.py")
        with patch("gemini_decor.QToolTip.showText") as bubble:
            for _ in range(4):
                dialog.avatar.click()
            bubble.assert_not_called()
            dialog.avatar.click()
            bubble.assert_called_once()
        bar = AppOrganizerBar(self.cfg, get_theme("dark_glass"))
        path = Path(self.tmpdir.name) / "sample.exe"
        with patch.object(bar.surface.decoration, "pulse") as pulse:
            bar._on_external_urls_dropped([str(path)])
            pulse.assert_not_called()
            path.touch()
            bar._on_external_urls_dropped([str(path)])
            pulse.assert_called_once()
        bar.close()
        dialog.close()

    def test_p2_themes_starry_and_hakimi_decor(self):
        apps, folders, files = scan_desktop(self.cfg)
        self.cfg.set("gemini_decor_mode", "minimal")
        for tid in ("dark_glass", "light_glass", "hakimi_starry"):
            theme = get_theme(tid)
            app_bar = AppOrganizerBar(self.cfg, theme)
            files_bar = FilesOrganizerBar(self.cfg, theme)
            app_bar.resize(980, 640)
            files_bar.resize(740, 640)
            app_bar.set_apps(apps)
            files_bar.set_items(folders, files)
            app_bar.show()
            files_bar.show()
            _APP.processEvents()
            self.assertFalse(app_bar.grab().isNull())
            self.assertFalse(files_bar.grab().isNull())
            app_bar.close()
            files_bar.close()
        # Backward alias check
        self.assertEqual(get_theme("aurora_mint")["id"], "hakimi_starry")

    def test_p3_workspaces_export_import_and_backups(self):
        ws = self.cfg.set_active_workspace("dev")
        self.assertEqual(ws["id"], "dev")
        custom_ws = self.cfg.add_workspace("研究冲刺", "🚀", ["dev_ai"], "folders")
        self.assertIn(custom_ws["id"], [w["id"] for w in self.cfg.get_workspaces()])

        snap = self.cfg.create_backup_snapshot("unit")
        self.assertTrue(os.path.exists(snap))
        self.assertGreaterEqual(len(self.cfg.list_backups()), 1)

        export_path = os.path.join(self.tmpdir.name, "exported.json")
        self.cfg.export_config(export_path)
        self.assertTrue(os.path.exists(export_path))

        # Modify then import back
        self.cfg.set("theme", "light_glass")
        self.cfg.delete_workspace(custom_ws["id"])
        self.cfg.import_config(export_path)
        self.assertIn(custom_ws["id"], [w["id"] for w in self.cfg.get_workspaces()])

    def test_p3_global_hotkey_parser_and_manager(self):
        parsed = parse_hotkey_string("Ctrl+Alt+D")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[1], ord("D"))
        self.assertIsNone(parse_hotkey_string("D"))  # requires modifier
        self.assertIsNone(parse_hotkey_string(""))

        mgr = GlobalHotkeyManager(_APP)
        failed = mgr.register_from_config({"test_hk": "Ctrl+Alt+Shift+F9"})
        self.assertEqual(failed, [])
        mgr.cleanup()

    def test_taskbar_hidden_toolwindow_and_tray_sync(self):
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000

        # Write the legacy payload directly so loading exercises migration.
        Path(self.cfg_path).write_text('{"schema_version": 4, "show_in_taskbar": true}', encoding="utf-8")
        migrated = ConfigManager(self.cfg_path)
        self.assertFalse(migrated.get("show_in_taskbar"))
        self.assertEqual(migrated.get("schema_version"), DEFAULT_CONFIG["schema_version"])

        theme = get_theme("dark_glass")
        app_bar = AppOrganizerBar(migrated, theme)
        files_bar = FilesOrganizerBar(migrated, theme)
        app_bar.show()
        files_bar.show()
        _APP.processEvents()

        for bar in (app_bar, files_bar):
            self.assertTrue(bool(bar.windowFlags() & Qt.Tool))
            self.assertGreater(bar.windowHandle().format().alphaBufferSize(), 0)
            ex = get_window_exstyle(int(bar.winId()))
            self.assertTrue(bool(ex & WS_EX_TOOLWINDOW))
            self.assertFalse(bool(ex & WS_EX_APPWINDOW))

        # Calling close() without force_close() should only hide, not close permanently
        app_bar.close()
        self.assertFalse(app_bar.isVisible())
        app_bar.show()
        self.assertTrue(app_bar.isVisible())

        app_bar.force_close()
        files_bar.force_close()

    def test_tray_controller_visibility_sync_and_clean_exit(self):
        fullscreen = patch("main.fullscreen_app_present", return_value=False)
        fullscreen.start()
        self.addCleanup(fullscreen.stop)
        orig_quit = _APP.quit
        quit_called = []
        _APP.quit = lambda: quit_called.append(True)
        try:
            with patch("main.SERVER_NAME", f"HakimiDesktopDockTest_{os.getpid()}"):
                ctrl = DockController(_APP, config_path=self.cfg_path)
            _APP.processEvents()

            self.assertIsNotNone(ctrl.tray)
            self.assertTrue(ctrl.tray.isVisible())
            self.assertIn(ctrl.act_restart, ctrl.tray_menu.actions())
            self.assertTrue(ctrl.act_toggle_app.isChecked())
            self.assertTrue(ctrl.act_toggle_files.isChecked())
            self.assertEqual(ctrl.act_toggle_all.text(), "隐藏全部收纳栏")

            ctrl.app_bar.close()
            self.assertFalse(ctrl.act_toggle_app.isChecked())
            self.assertTrue(ctrl.act_toggle_files.isChecked())
            ctrl.app_bar.show()
            self.assertTrue(ctrl.act_toggle_app.isChecked())

            # Hide both via tray toggle
            ctrl.act_toggle_all.trigger()
            self.assertFalse(ctrl.app_bar.isVisible())
            self.assertFalse(ctrl.files_bar.isVisible())
            self.assertTrue(ctrl.tray.isVisible())
            self.assertFalse(ctrl.act_toggle_app.isChecked())
            self.assertFalse(ctrl.act_toggle_files.isChecked())
            self.assertEqual(ctrl.act_toggle_all.text(), "显示全部收纳栏")

            # Restore app_bar only via tray toggle
            ctrl.act_toggle_app.trigger()
            self.assertTrue(ctrl.app_bar.isVisible())
            self.assertFalse(ctrl.files_bar.isVisible())
            self.assertTrue(ctrl.act_toggle_app.isChecked())
            self.assertEqual(ctrl.act_toggle_all.text(), "隐藏全部收纳栏")

            ctrl.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
            self.assertTrue(ctrl.app_bar.isVisible())
            self.assertTrue(ctrl.files_bar.isVisible())

            # Clean exit through the tray action.
            ctrl.act_quit.trigger()
            self.assertEqual(quit_called, [True])
            self.assertFalse(ctrl.tray.isVisible())
        finally:
            _APP.quit = orig_quit

    def test_fullscreen_hiding_preserves_edge_peek_without_flashing_during_exit(self):
        with patch("main.fullscreen_app_present", return_value=False) as fullscreen, \
                patch("main.ForegroundWindowHook") as hook, \
                patch("main.SERVER_NAME", f"HakimiForegroundTest_{os.getpid()}"), \
                patch.object(_APP, "quit"):
            controller = DockController(_APP, config_path=self.cfg_path)
            try:
                app_bar, files_bar = controller.app_bar, controller.files_bar
                self.assertTrue(app_bar.isVisible())
                self.assertTrue(files_bar.isVisible())
                app_bar.set_pinned_visible(False)
                with patch.object(QCursor, "pos", return_value=QPoint(-100000, -100000)):
                    app_bar._perform_edge_hide()
                self.assertTrue(app_bar._edge_hidden)

                fullscreen.return_value = True
                mouse_activation = MSG()
                mouse_activation.message = 0x0021
                self.assertEqual(app_bar.nativeEvent(b"windows_generic_MSG", addressof(mouse_activation)), (True, 4))
                with patch.object(app_bar.surface.decoration, "pulse") as pulse:
                    app_bar.enterEvent(Mock())
                    pulse.assert_not_called()
                self.assertTrue(app_bar._edge_hidden)

                hook.call_args.args[0]()
                QTest.qWait(30)
                self.assertFalse(app_bar.isVisible())
                self.assertFalse(files_bar.isVisible())
                self.assertTrue(app_bar.is_requested_visible())
                self.assertFalse(app_bar._auto_hide_timer.isActive())
                controller._on_hotkey_triggered("toggle_bars")
                self.assertFalse(app_bar.isVisible())

                controller.act_toggle_files.trigger()
                self.assertFalse(files_bar.is_requested_visible())
                fullscreen.return_value = False
                controller._sync_fullscreen_visibility()
                self.assertFalse(app_bar.isVisible())
                fullscreen.return_value = True
                controller._sync_fullscreen_visibility()
                self.assertIsNone(controller._fullscreen_clear_since)
                self.assertFalse(app_bar.isVisible())

                fullscreen.return_value = False
                controller._sync_fullscreen_visibility()
                controller._fullscreen_clear_since -= 1
                with patch.object(QCursor, "pos", return_value=QPoint(-100000, -100000)):
                    controller._sync_fullscreen_visibility()
                self.assertTrue(app_bar.isVisible())
                self.assertTrue(app_bar._edge_hidden)
                self.assertFalse(files_bar.isVisible())
                app_bar.enterEvent(QEnterEvent(QPointF(4, 4), QPointF(4, 4), QPointF(4, 4)))
                self.assertFalse(app_bar._edge_hidden)
            finally:
                controller.quit_app()
            hook.return_value.stop.assert_called()

    def test_maximized_window_hiding_is_opt_in_and_restores_requested_bars(self):
        with patch("main.fullscreen_app_present", return_value=False), \
                patch("main.foreground_window_maximized", return_value=True) as maximized, \
                patch("main.ForegroundWindowHook"), patch("settings_dialog.set_autostart"), \
                patch("main.SERVER_NAME", f"HakimiMaximizedTest_{os.getpid()}"), \
                patch.object(_APP, "quit"):
            controller = DockController(_APP, config_path=self.cfg_path)
            try:
                app_bar, files_bar = controller.app_bar, controller.files_bar
                self.assertTrue(app_bar.isVisible())
                self.assertTrue(files_bar.isVisible())
                maximized.assert_not_called()

                dialog = SettingsDialog(controller.config_manager, os.path.abspath("main.py"))
                dialog.settings_applied.connect(controller._on_settings_applied)
                self.assertFalse(dialog.chk_hide_on_maximized.isChecked())
                dialog.chk_hide_on_maximized.setChecked(True)
                dialog._save()
                self.assertTrue(ConfigManager(self.cfg_path).get("hide_on_maximized"))

                controller._sync_fullscreen_visibility()
                self.assertFalse(app_bar.isVisible())
                self.assertFalse(files_bar.isVisible())
                self.assertTrue(app_bar.is_requested_visible())
                self.assertTrue(files_bar.is_requested_visible())

                controller.toggle_files_bar_visibility()
                maximized.return_value = False
                controller._sync_fullscreen_visibility()
                controller._fullscreen_clear_since -= 1
                controller._sync_fullscreen_visibility()
                self.assertTrue(app_bar.isVisible())
                self.assertFalse(files_bar.isVisible())

                dialog = SettingsDialog(controller.config_manager, os.path.abspath("main.py"))
                self.assertTrue(dialog.chk_hide_on_maximized.isChecked())
                dialog.chk_hide_on_maximized.setChecked(False)
                dialog._save()
                self.assertFalse(ConfigManager(self.cfg_path).get("hide_on_maximized"))
                maximized.return_value = True
                controller._sync_fullscreen_visibility()
                self.assertTrue(app_bar.isVisible())
            finally:
                controller.quit_app()

    def test_nonactivating_fullscreen_window_on_a_second_monitor(self):
        monitors = [(1, 0, (0, 0, 1200, 800)), (2, 0, (1200, 0, 2400, 800))]
        with patch("win_utils._exclusive_fullscreen_active", return_value=False), \
                patch("win_utils.ctypes.windll.user32.GetShellWindow", return_value=0), \
                patch("win_utils.win32gui.GetForegroundWindow", return_value=11), \
                patch("win_utils.ctypes.windll.user32.GetAncestor", side_effect=lambda hwnd, _: hwnd), \
                patch("win_utils.win32api.EnumDisplayMonitors", return_value=monitors), \
                patch("win_utils.win32gui.WindowFromPoint", side_effect=lambda pos: 20 if pos[0] >= 1200 else 0), \
                patch("win_utils._fullscreen_candidate_bounds") as bounds:
            frames = {11: (40, 60, 480, 360), 20: (1200, 0, 2400, 800)}
            bounds.side_effect = lambda hwnd, *_: frames[hwnd]
            self.assertTrue(fullscreen_app_present())
            frames[20] = (1200, 0, 2400, 760)
            self.assertFalse(fullscreen_app_present())

    def test_fullscreen_detection_excludes_maximized_and_minimized_windows(self):
        with patch("win_utils._exclusive_fullscreen_active", return_value=False) as exclusive, \
                patch("win_utils.ctypes.windll.user32.GetShellWindow", return_value=0), \
                patch("win_utils.win32gui.GetForegroundWindow", return_value=20) as foreground, \
                patch("win_utils.ctypes.windll.user32.GetAncestor", side_effect=lambda hwnd, _: hwnd), \
                patch("win_utils.win32api.EnumDisplayMonitors", return_value=[(1, 0, (0, 0, 1200, 800))]), \
                patch("win_utils.win32gui.WindowFromPoint", return_value=0), \
                patch("win_utils.win32gui.IsWindowVisible", return_value=True), \
                patch("win_utils.win32gui.IsIconic", return_value=False) as minimized, \
                patch("win_utils.win32process.GetWindowThreadProcessId", return_value=(0, -1)), \
                patch("win_utils.win32gui.GetWindowLong", return_value=0x00C00000) as style, \
                patch("win_utils.ctypes.windll.user32.IsZoomed", return_value=True) as maximized, \
                patch("win_utils.ctypes.windll.dwmapi.DwmGetWindowAttribute", return_value=-1), \
                patch("win_utils.win32gui.GetWindowRect", return_value=(0, 0, 1200, 800)) as bounds:
            self.assertFalse(fullscreen_app_present())
            maximized.return_value = False
            style.return_value = 0
            self.assertTrue(fullscreen_app_present())
            bounds.return_value = (80, 80, 600, 480)
            self.assertFalse(fullscreen_app_present())
            bounds.return_value = (0, 0, 1200, 800)
            minimized.return_value = True
            self.assertFalse(fullscreen_app_present())
            foreground.return_value = 0
            self.assertFalse(fullscreen_app_present())
            exclusive.return_value = True
            self.assertTrue(fullscreen_app_present())

    def test_bars_strict_independence(self):
        theme = get_theme("dark_glass")
        app_bar = AppOrganizerBar(self.cfg, theme)
        files_bar = FilesOrganizerBar(self.cfg, theme)
        app_bar.setGeometry(40, 50, 900, 600)
        files_bar.setGeometry(1000, 60, 700, 600)
        app_bar.show()
        files_bar.show()

        orig_files_geo = files_bar.geometry()
        # Moving / locking / collapsing / auto-hiding app_bar must NOT affect files_bar
        app_bar.move(120, 140)
        self.cfg.update_bar_state("app_bar", {"locked": True})
        app_bar.set_pinned_visible(False)
        app_bar.set_collapsed(True)

        self.assertEqual(files_bar.geometry(), orig_files_geo)
        self.assertFalse(files_bar.is_locked())
        self.assertTrue(files_bar.is_pinned_visible())
        self.assertFalse(files_bar._collapsed)

        # Resetting files_bar position must NOT affect app_bar
        app_pos_before = app_bar.pos()
        self.cfg.reset_single_bar_position("files_bar", _APP.primaryScreen().availableGeometry())
        files_bar.restore_geometry_from_config()
        self.assertEqual(app_bar.pos(), app_pos_before)

        app_bar.close()
        files_bar.close()

    def test_p0_scan_and_render_performance(self):
        t0 = time.perf_counter()
        apps, folders, files = scan_desktop(self.cfg)
        t_cold_scan = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        apps2, folders2, files2 = scan_desktop(self.cfg)
        t_warm_scan = (time.perf_counter() - t1) * 1000.0

        t2 = time.perf_counter()
        compute_scan_signature(apps2, folders2, files2, self.cfg)
        t_sig = (time.perf_counter() - t2) * 1000.0

        mem_mb = get_memory_usage_mb()
        print(
            f"\n[PERF] cold_scan={t_cold_scan:.1f}ms, warm_scan={t_warm_scan:.1f}ms, "
            f"sig_diff={t_sig:.2f}ms, working_set={mem_mb:.1f}MB, "
            f"items={len(apps)}apps/{len(folders)}folders/{len(files)}files"
        )
        self.assertLess(t_warm_scan, 250.0)


class TestDesktopDockPhase4(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config_path = str(self.root / "config.json")
        self.config = ConfigManager(self.config_path)
        self.theme = get_theme("dark_glass")

    def make_item(self, name, kind="app", target="", badge=""):
        path = str(self.root / name)
        return DesktopItem(
            path, norm_path(path), name, name, kind, "dev_ai" if kind == "app" else kind,
            badge, "", target, "", 0, 0, False, False,
        )

    def make_bars(self):
        app_bar = AppOrganizerBar(self.config, self.theme)
        files_bar = FilesOrganizerBar(self.config, self.theme)
        self.addCleanup(app_bar.force_close)
        self.addCleanup(files_bar.force_close)
        return app_bar, files_bar

    def test_fuzzy_search_ranks_exact_prefix_substring_initials_and_skips(self):
        items = ["Avocado Slice Cutter", "No match", "My VSC Notes", "Visual Studio Code",
                 "VSCodium", "vsc", "xyz"]
        self.assertEqual(
            ranked_matches(items, " ＶＳＣ ", lambda item: (item,)),
            ["vsc", "VSCodium", "My VSC Notes", "Visual Studio Code", "Avocado Slice Cutter"],
        )
        self.assertEqual(ranked_matches(items, "   ", lambda item: (item,)), items)
        self.assertEqual(ranked_matches(["视觉工作室文档"], "视觉文档", lambda item: (item,)), ["视觉工作室文档"])

    def test_both_bars_search_result_order_and_enter(self):
        app_bar, files_bar = self.make_bars()
        vscode = self.make_item("Visual Studio Code")
        alias = self.make_item("编辑器", target=str(self.root / "Tools" / "VSC.exe"))
        exact = self.make_item("vsc.exe")
        app_bar.set_apps([alias, vscode, exact])
        app_bar.search_input.setText("vsc")
        self.assertEqual(app_bar._filtered_apps, [exact, vscode, alias])
        with patch("app_bar.launch_item", return_value=(True, "")) as launch:
            app_bar.search_input.returnPressed.emit()
        launch.assert_called_once_with(exact.path, as_admin=False)
        self.assertIsNone(self.config.get_recent_usage(exact.path))

        folder = self.make_item("Visual Studio Config", "folder")
        doc = self.make_item("vsc notes.txt", "file")
        badge = self.make_item("说明书", "file", badge="VSC")
        files_bar.set_items([folder], [badge, doc])
        files_bar.search_input.setText("vsc")
        self.assertEqual(files_bar._visible_items, [doc, folder, badge])
        with patch("files_bar.launch_item", return_value=(True, "")) as launch:
            files_bar.search_input.returnPressed.emit()
        launch.assert_called_once_with(doc.path)
        self.assertIsNone(self.config.get_recent_usage(doc.path))
        files_bar._select_filter("folders")
        self.assertEqual(files_bar._visible_items, [folder])

    def test_recent_usage_records_successful_clicks_and_leaves_idle_signature_alone(self):
        app_bar, files_bar = self.make_bars()
        app_a, app_b = self.make_item("Editor A"), self.make_item("Editor B")
        doc = self.make_item("paper.docx", "file")
        apps = [app_a, app_b]
        signature = compute_scan_signature(apps, [], [doc], self.config)
        app_bar.set_apps(apps)
        files_bar.set_items([], [doc])
        app_bar._select_cat_filter(RECENT_FILTER)
        self.assertEqual(app_bar._filtered_apps, [])

        with patch("app_bar.launch_item", return_value=(False, "failed")), patch("app_bar.QMessageBox.warning"):
            app_bar._launch_app(app_a)
        self.assertIsNone(self.config.get_recent_usage(app_a.path))

        times = [1700000000, 1700000001, 1700000002, 1700000003]
        with patch("config_manager.time.time", side_effect=times), \
                patch("app_bar.launch_item", return_value=(True, "")), \
                patch("files_bar.launch_item", return_value=(True, "")):
            tile = app_bar._make_tile(app_a, "single", 42, app_a.category_id, None)
            tile.clicked.emit(app_a)
            tile.double_clicked.emit(app_a)
            app_bar._launch_app(app_b, as_admin=True)
            files_bar._open_item(doc)
        _APP.processEvents()
        self.assertEqual(app_bar._filtered_apps, [app_b, app_a])
        self.assertEqual(compute_scan_signature(apps, [], [doc], self.config), signature)
        reloaded = ConfigManager(self.config_path)
        self.assertEqual(reloaded.get_recent_usage(app_a.path.upper()), {"count": 2, "last_used": times[1]})
        self.assertEqual(reloaded.get_recent_usage(doc.path), {"count": 1, "last_used": times[3]})

        controller = object.__new__(DockController)
        controller.config_manager = self.config
        controller.app_bar = Mock()
        controller.files_bar = Mock()
        controller._closing = False
        controller._last_signature = signature
        self.assertFalse(controller._on_scan_completed((apps, [], [doc]), {}, False, 0.0))
        controller.app_bar.set_apps.assert_not_called()
        controller.files_bar.set_items.assert_not_called()

    def test_tile_click_does_not_start_window_drag(self):
        app_bar, files_bar = self.make_bars()
        app_bar.set_apps([self.make_item("Editor")])
        files_bar.set_items([], [self.make_item("Notes.txt", kind="file")])
        app_bar.show()
        files_bar.show()
        _APP.processEvents()
        for bar in (app_bar, files_bar):
            with self.subTest(bar=bar.bar_key):
                tile = next(tile for tile in bar.findChildren(ItemTileWidget) if tile.isVisible())
                clicked = Mock()
                tile.clicked.connect(clicked)
                pos = tile.rect().center()
                with patch("app_bar.launch_item", return_value=(True, "")), \
                        patch("files_bar.launch_item", return_value=(True, "")):
                    QTest.mousePress(tile, Qt.LeftButton, pos=pos)
                    dragged = bar._dragging
                    original_geometry = bar.geometry()
                    QTest.mouseMove(tile, pos + QPoint(2, 1))
                    QTest.mouseRelease(tile, Qt.LeftButton, pos=pos + QPoint(2, 1))
                self.assertFalse(dragged)
                self.assertEqual(bar.geometry(), original_geometry)
                clicked.assert_called_once_with(tile.item)

    def test_double_click_requires_both_clicks_on_the_same_tile(self):
        left = ItemTileWidget(self.make_item("Left"), self.theme, click_mode="double")
        right = ItemTileWidget(self.make_item("Right"), self.theme, click_mode="double")
        left.show()
        right.show()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        left_launch, right_launch = Mock(), Mock()
        left.double_clicked.connect(left_launch)
        right.double_clicked.connect(right_launch)

        def send(tile, kind, timestamp):
            point = QPointF(tile.rect().center())
            buttons = Qt.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.LeftButton
            event = QMouseEvent(kind, point, point, Qt.LeftButton, buttons, Qt.NoModifier)
            event.setTimestamp(timestamp)
            QApplication.sendEvent(tile, event)

        send(left, QEvent.Type.MouseButtonPress, 1000)
        send(left, QEvent.Type.MouseButtonRelease, 1010)
        send(right, QEvent.Type.MouseButtonDblClick, 1100)
        send(right, QEvent.Type.MouseButtonRelease, 1110)
        right_launch.assert_not_called()

        send(left, QEvent.Type.MouseButtonPress, 2000)
        send(left, QEvent.Type.MouseButtonRelease, 2010)
        send(left, QEvent.Type.MouseButtonDblClick, 2100)
        left_launch.assert_not_called()  # Activation waits for the release.
        send(left, QEvent.Type.MouseButtonRelease, 2110)
        left_launch.assert_called_once_with(left.item)

    def test_win32_double_click_survives_scan_refresh_between_clicks(self):
        import win32con
        import win32gui

        self.config.set("click_mode", "double")
        app_bar, _ = self.make_bars()
        clicked, newcomer = self.make_item("Editor B"), self.make_item("Editor A")
        app_bar.set_apps([clicked])
        app_bar.show()
        _APP.processEvents()
        tile = next(tile for tile in app_bar.findChildren(ItemTileWidget) if tile.isVisible())
        center = tile.mapTo(app_bar, tile.rect().center())
        scale = app_bar.devicePixelRatioF()
        coords = (round(center.y() * scale) << 16) | round(center.x() * scale)
        hwnd = int(app_bar.winId())

        def post(message, buttons):
            win32gui.PostMessage(hwnd, message, buttons, coords)
            QTest.qWait(12)

        with patch("app_bar.launch_item", return_value=(True, "")) as launch:
            post(win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON)
            post(win32con.WM_LBUTTONUP, 0)
            launch.assert_not_called()
            app_bar.set_apps([newcomer, clicked])
            _APP.processEvents()
            post(win32con.WM_LBUTTONDBLCLK, win32con.MK_LBUTTON)
            post(win32con.WM_LBUTTONUP, 0)
        launch.assert_called_once_with(clicked.path, as_admin=False)
        QTest.qWait(150)
        self.assertEqual(app_bar._apps, [newcomer, clicked])

    def test_scan_refresh_preserves_the_pressed_item_until_release(self):
        app_bar, files_bar = self.make_bars()
        original = self.make_item("Original")
        pending = self.make_item("Pending")
        latest = self.make_item("Latest")
        app_bar.set_apps([original])
        app_bar.show()
        _APP.processEvents()
        tile = next(tile for tile in app_bar.findChildren(ItemTileWidget) if tile.isVisible())
        position = tile.rect().center()

        QTest.mousePress(tile, Qt.LeftButton, pos=position)
        with patch.object(QApplication, "mouseButtons", return_value=Qt.LeftButton):
            app_bar.set_apps([pending])
            app_bar.set_apps([latest])
            files_bar.set_items([], [self.make_item("Notes.txt", kind="file")])
            app_bar._apply_pending_item_update()
            self.assertTrue(tile.isVisible())
            self.assertEqual(app_bar._apps, [original])
            self.assertEqual(files_bar._files, [])

        with patch("app_bar.launch_item", return_value=(True, "")) as launch:
            QTest.mouseRelease(tile, Qt.LeftButton, pos=position)
        launch.assert_called_once_with(original.path, as_admin=False)
        with patch.object(QApplication, "mouseButtons", return_value=Qt.NoButton):
            QTest.qWait(150)
        self.assertEqual(app_bar._apps, [latest])
        self.assertEqual([item.name for item in files_bar._files], ["Notes.txt"])

    def test_recent_usage_mouse_click_keeps_tile_alive_until_release_finishes(self):
        app_bar, _ = self.make_bars()
        older, newer = self.make_item("Editor A"), self.make_item("Editor B")
        with patch("config_manager.time.time", side_effect=[1700000000, 1700000001]):
            self.config.record_launch(older.path)
            self.config.record_launch(newer.path)
        app_bar.set_apps([older, newer])
        app_bar._select_cat_filter(RECENT_FILTER)
        app_bar.show()
        _APP.processEvents()
        tile = next(tile for tile in app_bar.findChildren(ItemTileWidget) if tile.item == older)
        self.assertTrue(tile.isVisible())

        # Model a nested event turn processing queued deletions during signal delivery.
        tile.clicked.connect(lambda _: QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete))
        errors = Mock()
        with patch("sys.excepthook", errors), \
                patch("config_manager.time.time", return_value=1700000002), \
                patch("app_bar.launch_item", return_value=(True, "")) as launch:
            QTest.mouseClick(tile, Qt.LeftButton, pos=tile.rect().center())
        errors.assert_not_called()
        launch.assert_called_once_with(older.path, as_admin=False)
        self.assertTrue(tile.isVisible())
        _APP.processEvents()
        self.assertEqual(app_bar._filtered_apps, [older, newer])
        self.assertEqual(ConfigManager(self.config_path).get_recent_usage(older.path),
                         {"count": 2, "last_used": 1700000002})

    def test_theme_registry_validates_fields_and_lists_external_theme_in_settings(self):
        theme_dir = self.root / "themes"
        theme_dir.mkdir()
        valid = theme_dir / "custom.json"
        valid.write_text(json.dumps({
            "id": "custom", "name": "极简", "base": "hakimi_starry", "starry": False,
            "accent_app": "#123456", "bg_top": [1, 2, 3, 4], "shadow_alpha": True,
            "bg_bottom": [999, 2, 3, 4], "pill_bg": "rgba(1, 2, 3, 0.25)",
            "input_bg": "red; border: 1px solid white",
        }, ensure_ascii=False), encoding="utf-8-sig")
        (theme_dir / "broken.json").write_text("{", encoding="utf-8")
        collision = theme_dir / "override.json"
        collision.write_text('{"id": "dark_glass", "accent_app": "#000000"}', encoding="utf-8")
        registry = ThemeRegistry(theme_dir)
        self.assertEqual(set(dict(registry.items())), {"dark_glass", "light_glass", "hakimi_starry", "custom"})
        custom = registry.get("custom")
        base = registry.get("hakimi_starry")
        self.assertFalse(custom["starry"])
        self.assertEqual(custom["bg_top"], (1, 2, 3, 4))
        self.assertEqual(custom["accent_app"], "#123456")
        self.assertEqual(custom["pill_bg"], "rgba(1, 2, 3, 0.25)")
        for key in ("bg_bottom", "shadow_alpha", "input_bg", "menu_bg"):
            self.assertEqual(custom[key], base[key])
        self.assertEqual(registry.get("missing"), get_theme("dark_glass"))
        with self.assertRaises(ValueError):
            registry.load_json(collision)

        config = ConfigManager(self.config_path)
        config.set("theme", "custom")
        dlg = SettingsDialog(config, os.path.abspath("main.py"))
        self.addCleanup(dlg.close)
        self.assertEqual(dlg.theme_combo.currentData(), "custom")

    def test_monitor_selection_overlap_and_nearest_boundary_across_dpi_gap(self):
        left = Mock(geometry=lambda: QRect(-1366, 0, 960, 540))
        right = Mock(geometry=lambda: QRect(0, 0, 1920, 1080))
        with patch.object(QApplication, "screens", return_value=[left, right]):
            self.assertIs(screen_for_rect(QRect(-650, 80, 1050, 340)), right)
            self.assertIs(screen_for_rect(QRect(-550, 80, 350, 250)), left)
            self.assertIs(screen_for_rect(QRect(-100, 400, 1, 1)), right)
        self.assertEqual(clamp_to_screen(QRect(-100, 60, 500, 400), QRect(-300, 80, 220, 200)),
                         QRect(-300, 80, 220, 200))

    def test_cross_monitor_drop_fits_new_work_area_and_keeps_preferred_size(self):
        primary = Mock(geometry=lambda: QRect(0, 0, 800, 900), availableGeometry=lambda: QRect(0, 0, 800, 860))
        secondary = Mock(geometry=lambda: QRect(800, 80, 450, 420),
                         availableGeometry=lambda: QRect(800, 80, 450, 380))
        app_bar, files_bar = self.make_bars()
        self.config.update_bar_state("app_bar", {"x": 30, "y": 40, "width": 640, "height": 520})
        event = Mock(button=lambda: Qt.LeftButton)
        with patch.object(QApplication, "screens", return_value=[primary, secondary]):
            app_bar.restore_geometry_from_config()
            self.assertEqual(app_bar._snap_position(QPoint(808, 110), secondary.availableGeometry()), QPoint(800, 110))
            other_before = files_bar.geometry()
            app_bar._dragging = True
            app_bar._drag_offset = QPoint(29, 20)
            app_bar.move(806, 120)
            with patch.object(QCursor, "pos", return_value=QPoint(835, 140)):
                app_bar.mouseReleaseEvent(event)
            self.assertEqual(app_bar.geometry(), secondary.availableGeometry())
            self.assertEqual(app_bar.surface.attached_edges, {"left", "top", "right", "bottom"})
            self.assertEqual(self.config.get_bar_state("app_bar")["width"], 640)
            self.assertEqual(files_bar.geometry(), other_before)

            app_bar._dragging = True
            app_bar._drag_offset = QPoint(50, 50)
            app_bar.move(30, 40)
            with patch.object(QCursor, "pos", return_value=QPoint(80, 90)):
                app_bar.mouseReleaseEvent(event)
            self.assertEqual(app_bar.geometry(), QRect(30, 40, 640, 520))
            self.assertFalse(app_bar.surface.attached_edges)

            app_bar._dragging = True
            with patch.object(QCursor, "pos", return_value=QPoint(80, 58)):
                app_bar.mouseReleaseEvent(event)
            self.assertEqual(app_bar.geometry(), QRect(30, 0, 640, 520))
            self.assertEqual(app_bar.surface.attached_edges, {"top"})
            self.assertEqual(app_bar.layout().contentsMargins().top(), 0)

    def test_edge_peek_stays_on_secondary_and_relocates_if_disconnected(self):
        primary = Mock(geometry=lambda: QRect(0, 0, 800, 900), availableGeometry=lambda: QRect(0, 0, 800, 860))
        secondary = Mock(geometry=lambda: QRect(800, 90, 900, 760),
                         availableGeometry=lambda: QRect(800, 90, 900, 720))
        screens = [primary, secondary]
        app_bar, files_bar = self.make_bars()
        self.config.update_bar_state("app_bar", {"x": 808, "y": 240, "width": 510, "height": 390})
        with patch.object(QApplication, "screens", return_value=screens), \
                patch.object(QCursor, "pos", return_value=QPoint(200, 200)):
            app_bar.restore_geometry_from_config()
            files_bar.restore_geometry_from_config()
            other_before = files_bar.geometry()
            app_bar.show()
            app_bar.set_pinned_visible(False)
            app_bar._perform_edge_hide()
            self.assertTrue(app_bar._edge_hidden)
            self.assertEqual(app_bar._edge_side, "left")
            self.assertEqual(app_bar.x(), 800)
            self.assertEqual(app_bar.mask().boundingRect(), QRect(0, 0, app_bar.EDGE_PEEK, 390))
            self.assertEqual(app_bar.layout_state()["x"], 808)
            app_bar.wake_from_edge()
            self.assertFalse(app_bar._edge_hidden)
            self.assertTrue(app_bar.mask().isEmpty())
            self.assertEqual(app_bar.geometry(), QRect(808, 240, 510, 390))

            app_bar._perform_edge_hide()
            screens.remove(secondary)
            app_bar.ensure_on_screen()
            self.assertTrue(app_bar._edge_hidden)
            self.assertTrue(primary.availableGeometry().contains(app_bar.geometry()))
            self.assertEqual(app_bar.layout_state()["x"], 808)
            screens.append(secondary)
            app_bar.ensure_on_screen()
            self.assertTrue(app_bar._edge_hidden)
            self.assertEqual(app_bar.x(), 800)
            self.assertEqual(app_bar.mask().boundingRect(), QRect(0, 0, app_bar.EDGE_PEEK, 390))
            app_bar.wake_from_edge()
            self.assertEqual(app_bar.geometry(), QRect(808, 240, 510, 390))
            self.assertEqual(files_bar.geometry(), other_before)

    def test_monitor_reconnect_restores_saved_position_unless_user_repositions(self):
        primary = Mock(geometry=lambda: QRect(0, 0, 800, 900), availableGeometry=lambda: QRect(0, 0, 800, 860))
        secondary = Mock(geometry=lambda: QRect(800, 90, 900, 760),
                         availableGeometry=lambda: QRect(800, 90, 900, 720))
        screens = [primary, secondary]
        app_bounds = QRect(850, 160, 510, 390)
        files_bounds = QRect(1100, 380, 460, 350)
        for key, rect in (("app_bar", app_bounds), ("files_bar", files_bounds)):
            self.config.update_bar_state(key, dict(zip(("x", "y", "width", "height"), rect.getRect())))
        with patch.object(QApplication, "screens", return_value=screens):
            app_bar, files_bar = self.make_bars()
            app_bar.restore_geometry_from_config()
            files_bar.restore_geometry_from_config()
            screens.remove(secondary)
            for bar in (app_bar, files_bar):
                bar.ensure_on_screen()
                self.assertTrue(primary.availableGeometry().contains(bar.geometry()))
                bar.save_geometry_to_config()

            # Simulate restarting while only the primary is connected.
            self.config = ConfigManager(self.config_path)
            app_bar, files_bar = self.make_bars()
            app_bar.restore_geometry_from_config()
            files_bar.restore_geometry_from_config()
            screens.append(secondary)
            app_bar.ensure_on_screen()
            files_bar.ensure_on_screen()
            self.assertEqual(app_bar.geometry(), app_bounds)
            self.assertEqual(files_bar.geometry(), files_bounds)

            screens.remove(secondary)
            app_bar.ensure_on_screen()
            app_bar._dragging = True
            app_bar._drag_offset = QPoint(10, 10)
            app_bar.move(70, 90)
            with patch.object(QCursor, "pos", return_value=QPoint(80, 100)):
                app_bar.mouseReleaseEvent(Mock(button=lambda: Qt.LeftButton))
            screens.append(secondary)
            app_bar.ensure_on_screen()
            self.assertEqual(app_bar.geometry(), QRect(70, 90, 510, 390))
            self.assertEqual(files_bar.geometry(), files_bounds)

    def test_workspace_scene_is_opt_in_and_restores_only_supplied_bar(self):
        app_bar, files_bar = self.make_bars()
        controller = object.__new__(DockController)
        controller.config_manager = self.config
        controller.app_bar, controller.files_bar = app_bar, files_bar
        app_bar.restore_geometry_from_config()
        files_bar.restore_geometry_from_config()
        old_files = files_bar.layout_state()
        old_app = app_bar.layout_state()
        self.assertEqual(self.config.get("scene_layouts"), {})
        controller.switch_workspace("dev")
        self.assertEqual(app_bar.layout_state(), old_app)
        self.assertEqual(files_bar.layout_state(), old_files)

        self.assertTrue(self.config.set_scene_layout("play", {"app_bar": {"locked": True, "width": "bad"}}))
        controller.switch_workspace("play")
        self.assertTrue(app_bar.is_locked())
        self.assertEqual(files_bar.layout_state(), old_files)
        self.assertTrue(controller.save_scene_layout("dev"))
        reloaded = ConfigManager(self.config_path)
        self.assertTrue(reloaded.get_scene_layout("play")["app_bar"]["locked"])
        self.assertNotIn("width", reloaded.get_scene_layout("play")["app_bar"])
        self.assertEqual(reloaded.get_scene_layout("dev")["files_bar"], old_files)


class TestDesktopDockPhase5(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.desktop = self.root / "Desktop"
        self.public = self.root / "Public"
        self.programs = self.root / "Programs"
        for directory in (self.desktop, self.public, self.programs):
            directory.mkdir()
        for target, paths in (
            ("desktop_scanner.get_desktop_dirs", (str(self.desktop), str(self.public))),
            ("config_manager.get_desktop_dirs", (str(self.desktop), str(self.public))),
            ("desktop_scanner.get_start_menu_dirs", (str(self.programs),)),
        ):
            patcher = patch(target, return_value=paths)
            patcher.start()
            self.addCleanup(patcher.stop)

    def config(self, folder):
        return ConfigManager(str(self.root / folder / "config.json"))

    def make_shortcut(self, path, target):
        from win32com.client import Dispatch

        with shortcut_com_session():
            shortcut = Dispatch("WScript.Shell").CreateShortcut(str(path))
            shortcut.TargetPath = str(target)
            shortcut.Save()
            del shortcut

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(predicate(), "Timed out waiting for the Qt main-thread callback")

    def test_import_rejects_unrelated_json_without_changing_preferences(self):
        cfg = self.config("import-validation")
        workspace = cfg.add_workspace("Existing workspace")
        cfg.set_active_workspace(workspace["id"])
        source = self.root / "foreign.json"
        local_file = self.root / "Existing.txt"
        local_file.touch()
        cfg.add_custom_item(str(local_file), "files")
        original = Path(cfg.path).read_bytes()
        dialog = SettingsDialog(cfg, "main.py")
        self.addCleanup(dialog.close)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")), \
                patch("settings_dialog.QMessageBox.warning") as warning:
            for foreign in (
                {"user": {"name": "Other app"}},
                {"categories": [None]},
                {"user": {"categories": [{"id": "books", "name": "Books"}]}},
            ):
                source.write_text(json.dumps(foreign), encoding="utf-8")
                dialog._import_config()
        self.assertEqual(warning.call_count, 3)
        self.assertFalse(dialog.recovery_requested)
        self.assertEqual(cfg.get_active_workspace()["id"], workspace["id"])
        self.assertEqual(len(cfg.get("items")), 1)
        self.assertEqual(Path(cfg.path).read_bytes(), original)
        self.assertEqual(cfg.list_backups(), [])

    def test_custom_avatar_updates_both_bars_and_stays_out_of_portable_export(self):
        cfg = self.config("avatar-preferences")
        avatar_path = self.root / "local-avatar.png"
        color = QColor("#09ac85")
        portrait = QImage(96, 48, QImage.Format_RGB32)
        portrait.fill(color)
        self.assertTrue(portrait.save(str(avatar_path)))

        dialog = SettingsDialog(cfg, "main.py")
        self.addCleanup(dialog.close)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(avatar_path), "")):
            dialog.choose_avatar_btn.click()
        self.assertEqual(cfg.get("avatar_path"), "")
        with patch("settings_dialog.set_autostart"):
            dialog._save()
        cfg = self.config("avatar-preferences")
        self.assertEqual(cfg.get("avatar_path"), str(avatar_path))

        theme = get_theme("dark_glass")
        app_bar, files_bar = AppOrganizerBar(cfg, theme), FilesOrganizerBar(cfg, theme)
        for bar in (app_bar, files_bar):
            self.addCleanup(bar.force_close)
            self.assertEqual(bar.badge_icon._portrait.size(), portrait.size())
            self.assertEqual(bar.badge_icon._portrait.pixelColor(0, 0), color)
            bar.surface.decoration.set_mode("off")
            self.assertTrue(bar.badge_icon._portrait.isNull())
            bar.surface.decoration.set_mode("minimal")
            self.assertEqual(bar.badge_icon._portrait.pixelColor(0, 0), color)

        portable = self.root / "portable.json"
        cfg.export_config(str(portable))
        payload = json.loads(portable.read_text(encoding="utf-8"))
        self.assertNotIn("avatar_path", payload["user"])
        self.assertNotIn("device", payload)
        self.assertNotIn(avatar_path.name, portable.read_text(encoding="utf-8"))
        cfg.import_config(str(portable))
        self.assertEqual(cfg.get("avatar_path"), str(avatar_path))

        hidden = SettingsDialog(cfg, "main.py")
        self.addCleanup(hidden.close)
        hidden.chk_hide_avatar.setChecked(True)
        with patch("settings_dialog.set_autostart"):
            hidden._save()
        self.assertTrue(self.config("avatar-preferences").get("avatar_hidden"))
        cfg.export_config(str(portable))
        cfg.set("avatar_hidden", False)
        cfg.import_config(str(portable))
        self.assertTrue(cfg.get("avatar_hidden"))
        self.assertEqual(cfg.get("avatar_path"), str(avatar_path))
        for bar in (app_bar, files_bar):
            bar.apply_theme(theme)
            self.assertTrue(bar.badge_icon._portrait.isNull())
            self.assertEqual(bar.surface.decoration.mode, "minimal")

        avatar_path.unlink()
        reset = SettingsDialog(cfg, "main.py")
        self.addCleanup(reset.close)
        reset.reset_avatar_btn.click()
        with patch("settings_dialog.set_autostart"):
            reset._save()
        self.assertEqual(self.config("avatar-preferences").get("avatar_path"), "")
        self.assertFalse(cfg.get("avatar_hidden"))
        app_bar.apply_theme(theme)
        self.assertFalse(app_bar.badge_icon._portrait.isNull())
        self.assertNotEqual(app_bar.badge_icon._portrait.size(), portrait.size())

    def test_fresh_profile_uses_starry_theme_and_original_bundled_portraits(self):
        cfg = self.config("first-run-visuals")
        self.assertTrue(cfg.is_new)
        self.assertFalse(Path(cfg.path).exists())
        self.assertFalse(cfg.get("avatar_hidden"))
        self.assertEqual(cfg.get("avatar_path"), "")
        theme = cfg.theme_registry.get(cfg.get("theme"))
        self.assertEqual(theme["id"], "hakimi_starry")
        self.assertTrue(theme["starry"])

        assets = Path(__file__).resolve().parent / "assets"
        for bar_class, name in ((AppOrganizerBar, "smile"), (FilesOrganizerBar, "curious")):
            bar = bar_class(cfg, theme)
            self.addCleanup(bar.force_close)
            bar.show()
            _APP.processEvents()
            expected = QImage(str(assets / f"gemini-{name}.png"))
            self.assertFalse(expected.isNull())
            self.assertEqual(bar.badge_icon._portrait, expected)
            self.assertTrue(bar.badge_icon.isVisible())
            self.assertFalse(bar.badge_icon.grab().isNull())

        cfg.set("theme", "light_glass")
        self.assertEqual(self.config("first-run-visuals").get("theme"), "light_glass")

    def test_recovery_dialog_repairs_an_untracked_desktop_shortcut_once(self):
        cfg = self.config("recover-desktop-shortcut")
        old_target = self.root / "Old.exe"
        shortcut = self.desktop / "Tool.lnk"
        new_target = self.root / "New.exe"
        old_target.touch()
        new_target.touch()
        self.make_shortcut(shortcut, old_target)
        old_target.unlink()
        recovery_items = []
        apps, _, _ = scan_desktop(cfg, recovery_items=recovery_items)
        self.assertEqual(recovery_items, apps)
        broken, = recovery_items
        self.assertTrue(broken.invalid)
        self.assertFalse(broken.item_id)

        dialog = PathRecoveryDialog(cfg)
        self.addCleanup(dialog.close)
        dialog.set_results(recovery_items)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(new_target), "")):
            dialog.browse_btn.click()
        recovery_items = []
        apps, _, _ = scan_desktop(self.config("recover-desktop-shortcut"), recovery_items=recovery_items)
        repaired, = apps
        self.assertEqual(repaired.path, str(new_target))
        self.assertFalse(repaired.invalid)
        self.assertEqual(recovery_items, [])
        self.assertTrue(shortcut.is_file())

    def test_app_tabs_accept_internal_cross_bar_drop(self):
        cfg = self.config("cross-bar-tabs")
        cfg.set("app_view_mode", "tabs")
        (self.desktop / "Tool.exe").touch()
        document = self.desktop / "Readme.txt"
        document.touch()
        apps, _, files = scan_desktop(cfg)
        bar = AppOrganizerBar(cfg, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)
        bar.set_apps(apps)
        card = bar.body_layout.itemAt(0).widget()
        mime = QMimeData()
        mime.setData(MIME_HAKIMI_ITEM, json.dumps({
            "path": files[0].reference, "bar": "files_bar", "group": "__files__",
        }).encode("utf-8"))
        event = QDropEvent(QPointF(5, 5), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        card.dropEvent(event)
        self.assertTrue(event.isAccepted())
        apps, _, files = scan_desktop(cfg)
        self.assertIn(str(document), [item.path for item in apps])
        self.assertEqual(files, [])

    def test_save_recent_workspace_preserves_the_filter_after_reload_and_switch(self):
        cfg = self.config("recent-workspace")
        recent_path = self.desktop / "Alpha.exe"
        recent_path.touch()
        (self.desktop / "Zeta.exe").touch()
        cfg.record_launch(str(recent_path))
        cfg.set("files_filter", "folders")
        bar = AppOrganizerBar(cfg, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)
        bar.set_apps(scan_desktop(cfg)[0])
        bar._select_cat_filter(RECENT_FILTER)
        controller = object.__new__(DockController)
        controller.config_manager, controller.app_bar, controller.files_bar = cfg, bar, Mock()
        controller._rebuild_tray_workspaces = Mock()
        bar.workspace_changed.connect(controller.switch_workspace)
        menu = Mock()
        actions = [Mock() for _ in cfg.get_workspaces()]
        save_action = Mock()
        menu.addAction.side_effect = actions + [save_action]
        menu.exec.return_value = save_action
        with patch("app_bar.QMenu", return_value=menu), \
                patch.object(QInputDialog, "getText", return_value=("My recent workspace", True)):
            bar._open_workspace_menu()
        workspace = cfg.get_active_workspace()
        self.assertEqual(workspace["app_categories"], [])
        self.assertEqual(workspace["files_filter"], "folders")
        self.assertEqual([item.path for item in bar._filtered_apps], [str(recent_path)])
        controller.switch_workspace("all")
        self.assertEqual(len(bar._filtered_apps), 2)
        controller.switch_workspace(workspace["id"])
        reloaded = self.config("recent-workspace")
        reopened = AppOrganizerBar(reloaded, get_theme("dark_glass"))
        self.addCleanup(reopened.force_close)
        reopened.set_apps(scan_desktop(reloaded)[0])
        self.assertEqual([item.path for item in reopened._filtered_apps], [str(recent_path)])

    def test_pinned_section_renders_saved_drag_order(self):
        cfg = self.config("pinned-order")
        for name in ("Alpha.exe", "Zeta.exe"):
            path = self.desktop / name
            path.touch()
            cfg.toggle_pin(str(path), "app")
        bar = AppOrganizerBar(cfg, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)

        def refresh():
            bar.set_apps(scan_desktop(cfg)[0])

        def pinned_tiles():
            card = bar.body_layout.itemAt(0).widget()
            self.assertEqual(card.category_id, "__pinned__")
            return [card.flow.itemAt(i).widget() for i in range(card.flow.count())]

        bar.refresh_requested.connect(refresh)
        refresh()
        alpha, zeta = pinned_tiles()
        alpha.reordered.emit(zeta.item.reference, alpha.item.reference, "__pinned__")
        self.assertEqual([tile.item.name for tile in pinned_tiles()], ["Zeta", "Alpha"])

    def test_multistep_hotkey_is_rejected_without_replacing_saved_binding(self):
        cfg = self.config("hotkey-validation")
        cfg.save()
        old_hotkeys = dict(cfg.get("hotkeys"))
        sequence = QKeySequence("Ctrl+K, Ctrl+C")
        self.assertIsNone(parse_hotkey_string(sequence.toString(QKeySequence.PortableText)))
        dialog = SettingsDialog(cfg, "main.py")
        self.addCleanup(dialog.close)
        dialog.hotkey_edits["toggle_bars"].setKeySequence(sequence)
        with patch("settings_dialog.QMessageBox.warning") as warning, patch("settings_dialog.set_autostart"):
            dialog._save()
        warning.assert_called_once()
        self.assertEqual(cfg.get("hotkeys"), old_hotkeys)
        self.assertEqual(self.config("hotkey-validation").get("hotkeys"), old_hotkeys)

    def test_folder_mtime_change_updates_the_visible_sort_order(self):
        cfg = self.config("folder-sort")
        cfg.set("files_sort", "mtime")
        alpha = self.desktop / "Alpha"
        zeta = self.desktop / "Zeta"
        alpha.mkdir()
        zeta.mkdir()
        os.utime(alpha, (1000000000, 1000000000))
        os.utime(zeta, (1000000100, 1000000100))
        controller = object.__new__(DockController)
        controller.config_manager = cfg
        controller._closing, controller._last_signature = False, None
        controller.app_bar = Mock()
        bar = controller.files_bar = FilesOrganizerBar(cfg, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)
        self.assertTrue(controller._on_scan_completed(scan_desktop(cfg), {}, False, 0))
        self.assertEqual([item.name for item in bar._visible_items], ["Zeta", "Alpha"])
        os.utime(alpha, (1000000200, 1000000200))
        self.assertTrue(controller._on_scan_completed(scan_desktop(cfg), {}, False, 0))
        self.assertEqual([item.name for item in bar._visible_items], ["Alpha", "Zeta"])

    def test_remove_dragged_desktop_file_stays_hidden_after_rescan_and_reload(self):
        for root in (self.desktop, self.public):
            with self.subTest(root=root.name):
                cfg = self.config(root.name + "-preferences")
                path = root / "desktop-note.txt"
                path.write_text("keep this file", encoding="utf-8")
                self.assertTrue(cfg.add_custom_item(str(path), bar="files"))
                item = next(item for item in scan_desktop(cfg)[2] if item.path == str(path))

                cfg.remove_item_from_dock(item.reference)
                self.assertNotIn(str(path), [item.path for item in scan_desktop(cfg)[2]])
                cfg = ConfigManager(cfg.path)
                self.assertNotIn(str(path), [item.path for item in scan_desktop(cfg)[2]])
                self.assertEqual(path.read_text(encoding="utf-8"), "keep this file")

                self.assertTrue(cfg.add_custom_item(str(path), bar="files"))
                matches = [item for item in scan_desktop(cfg)[2] if item.path == str(path)]
                self.assertEqual([match.reference for match in matches], [item.reference])

    def test_localappdata_override_and_legacy_copy_are_isolated(self):
        local = self.root / "LocalAppData"
        legacy = self.root / "source" / "data"
        (legacy / "themes").mkdir(parents=True)
        original = json.dumps({"schema_version": 6, "theme": "copied", "app_bar": {"x": 177}}).encode()
        source = legacy / "config.json"
        source.write_bytes(original)
        (legacy / "themes" / "copied.json").write_text('{"id": "copied"}', encoding="utf-8")
        with patch.dict(os.environ, {"LOCALAPPDATA": str(local), "HAKIMI_DOCK_DATA_DIR": ""}), \
                patch("config_manager.LEGACY_DATA_DIR", str(legacy)):
            self.assertEqual(Path(resolve_data_dir()), local / "HakimiDesktopDock")
            config = ConfigManager()
            self.assertEqual(Path(config.path), local / "HakimiDesktopDock" / "config.json")
            self.assertFalse(config.is_new)
            self.assertEqual(config.get_bar_state("app_bar")["x"], 177)
            self.assertEqual(config.theme_registry.get("copied")["id"], "copied")
            self.assertEqual(Path(config.backup_path).read_bytes(), original)
            self.assertEqual(json.loads(Path(config.path).read_text(encoding="utf-8"))["schema_version"], 7)
            config.set("theme", "light_glass")
            self.assertEqual(ConfigManager().get("theme"), "light_glass")
            with patch.dict(os.environ, {"HAKIMI_DOCK_DATA_DIR": str(self.root / "portable")}):
                other = ConfigManager()
                self.assertEqual(other.get("theme"), "copied")
                self.assertEqual(Path(other.path).parent, self.root / "portable")
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse((legacy / "config.json.tmp").exists())

    def test_portable_export_preserves_preferences_without_device_paths(self):
        source = self.config("device-a")
        target = self.config("device-b")
        original_path = self.root / "old install" / "Writer.exe"
        original_path.parent.mkdir()
        original_path.touch()
        source.add_custom_item(str(original_path), "apps", "creative_office")
        source.toggle_pin(str(original_path))
        source.set("theme", "light_glass")
        source.update_bar_state("app_bar", {"x": -600, "locked": True})
        source.set_scene_layout("dev", {"app_bar": {"x": -600}})
        target.update_bar_state("app_bar", {"x": 170, "collapsed": True})
        target.set_scene_layout("dev", {"app_bar": {"x": 180}})
        portable = self.root / "portable.json"
        source.export_config(str(portable))
        payload = json.loads(portable.read_text(encoding="utf-8"))
        self.assertNotIn("device", payload)
        self.assertNotIn(str(original_path), portable.read_text(encoding="utf-8"))
        item_id, = payload["user"]["items"]
        self.assertTrue(payload["user"]["items"][item_id]["pinned"])

        target.import_config(str(portable))
        reloaded = self.config("device-b")
        self.assertEqual(reloaded.get_bar_state("app_bar")["x"], 170)
        self.assertTrue(reloaded.get_bar_state("app_bar")["collapsed"])
        self.assertEqual(reloaded.get_scene_layout("dev")["app_bar"]["x"], 180)
        self.assertEqual(reloaded.get("theme"), "light_glass")
        self.assertEqual(reloaded.get("bindings"), {})
        apps, _, _ = scan_desktop(reloaded)
        missing, = apps
        self.assertEqual(missing.item_id, item_id)
        self.assertTrue(missing.invalid)
        self.assertTrue(missing.is_pinned)
        self.assertEqual(missing.badge, "路径失效")
        self.assertEqual(missing.category_id, "creative_office")

        local_copy = self.desktop / "Writer.exe"
        local_copy.touch()
        controller = object.__new__(DockController)
        controller.config_manager = reloaded
        controller.app_bar, controller.files_bar = Mock(), Mock()
        controller._closing, controller._last_signature = False, None
        queue = DesktopScanQueue()
        self.addCleanup(queue.stop)
        queue.completed.connect(controller._on_scan_completed)
        queue.request(reloaded.scan_snapshot())
        self.wait_for(lambda: controller.app_bar.set_apps.called)
        recovered, = controller.app_bar.set_apps.call_args.args[0]
        self.assertEqual(recovered.path, str(local_copy))
        self.assertFalse(recovered.invalid)
        self.assertTrue(recovered.is_pinned)
        self.assertEqual(self.config("device-b").get("bindings"), {item_id: str(local_copy)})

    def test_legacy_import_recovers_on_start_menu_and_retains_missing_records(self):
        origin = self.root / "old drive"
        old_app, old_file = origin / "Example Editor.lnk", origin / "Budget.xlsx"
        old_export = self.root / "legacy.json"
        old_export.write_text(json.dumps({
            "hakimi_dock_export": True,
            "config": {"schema_version": 6, "categories": DEFAULT_CONFIG["categories"],
                       "custom_items": [{"path": str(old_file), "bar": "files"}],
                       "pinned": [str(old_app)], "item_overrides": {str(old_app): "dev_ai"}},
        }), encoding="utf-8")
        executable = self.root / "Editor.exe"
        executable.touch()
        link = self.programs / "Example Editor.lnk"
        self.make_shortcut(link, executable)
        config = self.config("imported")
        config.import_config(str(old_export))
        proposals = {}
        apps, _, files = scan_desktop(config, binding_updates=proposals)
        app, = apps
        self.assertEqual((app.path, app.category_id, app.is_pinned),
                         (str(link), "dev_ai", True))
        self.assertTrue(os.path.samefile(app.target_path, executable))
        self.assertEqual(proposals, {apps[0].item_id: str(link)})
        self.assertTrue(files[0].invalid)
        self.assertEqual(files[0].path, str(old_file))
        config.apply_scan_bindings(proposals)
        reloaded = self.config("imported")
        self.assertEqual(reloaded.get("bindings")[apps[0].item_id], str(link))
        self.assertEqual(reloaded.get("items")[files[0].item_id]["name"], "Budget.xlsx")
        executable.unlink()
        broken, = scan_desktop(reloaded)[0]
        self.assertTrue(broken.invalid)
        self.assertEqual(broken.item_id, apps[0].item_id)

    def test_import_opens_recovery_panel_and_rebinds_candidates_and_manual_paths(self):
        retired = self.root / "Old PC"
        auto = retired / "Unique Tool.lnk"
        ambiguous = retired / "Editor.exe"
        missing = retired / "Report.xlsx"
        hidden = retired / "Hidden.txt"
        imported = self.root / "import.json"
        imported.write_text(json.dumps({
            "categories": DEFAULT_CONFIG["categories"],
            "custom_items": [{"path": str(missing), "bar": "files"}],
            "item_overrides": {str(auto): "dev_ai", str(ambiguous): "creative_office"},
            "pinned": [str(ambiguous), str(missing)],
            "hidden": [str(hidden)],
        }), encoding="utf-8")
        target = self.root / "replacement.exe"
        manual = self.root / "Recovered.xlsx"
        target.touch()
        manual.touch()
        unique = self.programs / "Unique Tool.lnk"
        choices = [self.desktop / "Editor.lnk", self.programs / "Editor.lnk"]
        for shortcut in [unique] + choices:
            self.make_shortcut(shortcut, target)

        controller = object.__new__(DockController)
        controller.config_manager = self.config("recovery")
        controller.app_bar, controller.files_bar = Mock(), Mock()
        controller.app_bar.isVisible.return_value = False
        controller._hotkey_failures = []
        controller._last_signature = None
        controller._closing = False
        controller._recovery_dialog = None
        controller._scanner = DesktopScanQueue()
        self.addCleanup(controller._scanner.stop)
        controller._scanner.completed.connect(controller._on_scan_completed)
        controller._reregister_hotkeys = Mock()
        controller._rebuild_tray_workspaces = Mock()
        controller._on_config_reloaded = Mock(wraps=controller._on_config_reloaded)
        controller._sync_tray_menu_state = Mock()

        def import_through_settings(dialog):
            dialog.show()
            dialog.tabs.setCurrentIndex(2)
            button = next(button for button in dialog.findChildren(QPushButton)
                          if "导入配置 (.json)" in button.text())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(imported), "")):
                QTest.mouseClick(button, Qt.LeftButton)
            self.assertTrue(dialog.recovery_requested)
            return dialog.result()

        def review_paths(dialog):
            dialog.show()
            self.wait_for(lambda: dialog.items.count() == 3)
            self.assertEqual([dialog.items.item(i).text() for i in range(3)],
                             ["Editor.exe", "Hidden.txt", "Report.xlsx"])
            self.assertEqual(dialog.old_path.text(), "原路径：" + str(ambiguous))
            self.assertEqual([dialog.candidates.itemData(i) for i in range(dialog.candidates.count())],
                             [str(path) for path in choices])
            dialog.candidates.setCurrentIndex(1)
            QTest.mouseClick(dialog.apply_btn, Qt.LeftButton)
            self.wait_for(lambda: dialog.items.count() == 2)
            dialog.items.setCurrentRow(1)
            self.assertFalse(dialog.apply_btn.isEnabled())
            self.assertTrue(dialog.browse_btn.isEnabled())
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(manual), "")):
                QTest.mouseClick(dialog.browse_btn, Qt.LeftButton)
            self.wait_for(lambda: dialog.items.count() == 1)
            self.assertEqual(dialog.items.item(0).text(), "Hidden.txt")
            dialog.accept()
            return dialog.result()

        with patch.object(SettingsDialog, "exec", new=import_through_settings), \
                patch.object(PathRecoveryDialog, "exec", new=review_paths):
            controller.open_settings()
        controller._on_config_reloaded.assert_called_once()
        reloaded = self.config("recovery")
        self.assertTrue(reloaded.list_backups())
        records = {item["name"]: (key, item) for key, item in reloaded.get("items").items()}
        for old_path, current_path in ((auto, unique), (ambiguous, choices[1]), (missing, manual)):
            self.assertEqual(reloaded.get("bindings")[records[old_path.name][0]], str(current_path))
        self.assertTrue(records[hidden.name][1]["hidden"])
        self.assertEqual(records[ambiguous.name][1]["category"], "creative_office")
        self.assertTrue(records[ambiguous.name][1]["pinned"])
        self.assertTrue(records[missing.name][1]["pinned"])

    def test_ambiguous_matches_offer_manual_context_menu_rebind(self):
        missing_path = self.root / "retired" / "Tool.exe"
        config = self.config("manual")
        config.set_item_category(str(missing_path), "dev_ai")
        config.toggle_pin(str(missing_path))
        local_target = self.root / "replacement.exe"
        local_target.touch()
        self.make_shortcut(self.desktop / "Tool.lnk", local_target)
        self.make_shortcut(self.programs / "Tool.lnk", local_target)
        proposals = {}
        apps, _, _ = scan_desktop(config, binding_updates=proposals)
        self.assertEqual(proposals, {})
        missing, = [item for item in apps if item.invalid]
        bar = AppOrganizerBar(config, get_theme("dark_glass"))
        self.addCleanup(bar.force_close)
        bar.set_apps(apps)
        refreshes = []
        bar.refresh_requested.connect(lambda: refreshes.append(True))

        case = self

        class RebindMenu(QMenu):
            def exec(self, _pos):
                actions = {action.text(): action for action in self.actions()}
                case.assertFalse(actions["🚀 打开应用"].isEnabled())
                return actions["重新绑定路径..."]

        with patch("app_bar.QMenu", RebindMenu), \
                patch.object(QFileDialog, "getOpenFileName", return_value=(str(local_target), "")):
            bar._open_item_context(missing, QPoint())
        self.assertEqual(refreshes, [True])
        reloaded = self.config("manual")
        repaired, = [a for a in scan_desktop(reloaded)[0] if a.item_id == missing.item_id]
        self.assertFalse(repaired.invalid)
        self.assertEqual(repaired.path, str(local_target))
        self.assertEqual(repaired.category_id, "dev_ai")
        self.assertTrue(repaired.is_pinned)
        self.assertFalse(reloaded.bind_item(missing.item_id, str(missing_path)))

    def test_schema_handles_malformed_fields_and_rejects_future_version(self):
        cfg = self.config("malformed")
        path = Path(cfg.path)
        path.write_text(json.dumps({
            "schema_version": 7, "user": {"categories": [None, {"id": []}], "workspaces": [[]],
                                           "hotkeys": {"toggle_bars": []}, "item_orders": {"x": [None]}},
            "device": {"app_bar": {"x": [], "width": "bad", "locked": "false"}},
        }), encoding="utf-8")
        normalized = self.config("malformed")
        self.assertEqual(normalized.get_categories(), DEFAULT_CONFIG["categories"])
        self.assertEqual(normalized.get_bar_state("app_bar"), DEFAULT_CONFIG["app_bar"])
        self.assertEqual(normalized.get("hotkeys"), {})
        future = '{"schema_version": 999, "user": {}, "device": {}}'
        path.write_text(future, encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.config("malformed")
        self.assertEqual(path.read_text(encoding="utf-8"), future)

    def test_async_queue_drops_obsolete_requests_and_stops_cooperatively(self):
        queue = DesktopScanQueue()
        self.addCleanup(queue.stop)
        main_id = threading.get_ident()
        calls, completed = [], []
        started, release = threading.Event(), threading.Event()
        stopping, interrupted = threading.Event(), threading.Event()
        queue.completed.connect(lambda result, proposals, force, ms: completed.append(
            (threading.get_ident(), result, force, ms),
        ))

        def scan(snapshot, *, binding_updates, recovery_items, cancelled):
            calls.append((snapshot, threading.get_ident()))
            if snapshot == "initial":
                started.set()
                release.wait(5)
            if snapshot == "stop":
                stopping.set()
                while not cancelled():
                    time.sleep(0.005)
                interrupted.set()
                return None
            return snapshot

        with patch("scan_worker.scan_desktop", side_effect=scan):
            queue.request("initial", True)
            self.assertTrue(started.wait(5))
            queue.request("obsolete")
            queue.request("latest")
            self.assertEqual([snapshot for snapshot, _ in calls], ["initial"])
            release.set()
            self.wait_for(lambda: len(completed) == 1)
            self.assertEqual([snapshot for snapshot, _ in calls], ["initial", "latest"])
            self.assertTrue(all(thread != main_id for _, thread in calls))
            self.assertEqual(completed[0][:3], (main_id, "latest", True))
            queue.request("stop")
            self.assertTrue(stopping.wait(5))
            queue.stop()
            self.assertTrue(interrupted.is_set())
            QTest.qWait(20)
            self.assertEqual(len(completed), 1)

    def test_worker_recovers_from_error_and_balances_com_on_worker_thread(self):
        from win_utils import pythoncom

        queue = DesktopScanQueue()
        self.addCleanup(queue.stop)
        errors, results, com = [], [], []
        queue.failed.connect(errors.append)
        queue.completed.connect(lambda result, _bindings, _force, _ms: results.append(result))
        main_id = threading.get_ident()
        init, uninit = pythoncom.CoInitialize, pythoncom.CoUninitialize

        def initialize():
            com.append(("init", threading.get_ident()))
            init()

        def uninitialize():
            com.append(("uninit", threading.get_ident()))
            uninit()

        cfg = self.config("worker")
        (self.desktop / "recovered.txt").touch()
        directories = (str(self.desktop), str(self.public))
        with patch.object(pythoncom, "CoInitialize", side_effect=initialize), \
                patch.object(pythoncom, "CoUninitialize", side_effect=uninitialize), \
                patch("desktop_scanner.get_desktop_dirs", side_effect=[OSError("simulated failure"), directories]):
            queue.request(cfg.scan_snapshot())
            self.wait_for(lambda: len(errors) == 1)
            self.assertIn("simulated failure", errors[0])
            queue.request(cfg.scan_snapshot())
            self.wait_for(lambda: len(results) == 1)
        self.assertEqual([name for name, _ in com], ["init", "uninit", "init", "uninit"])
        self.assertTrue(all(thread != main_id for _, thread in com))
        self.assertEqual(com[0][1], com[1][1])
        self.assertEqual(com[2][1], com[3][1])
        self.assertEqual(results[0][2][0].name, "recovered.txt")

    def test_logging_rotates_in_the_data_directory(self):
        logger = logging.getLogger("hakimi_dock")
        previous_hook, previous_level = sys.excepthook, logger.level
        handler = install_logging(str(self.root))
        try:
            handler.maxBytes = 180
            for _ in range(6):
                logger.info("message %s", "a" * 90)
            self.assertTrue((self.root / "logs" / "app.log").exists())
            self.assertTrue((self.root / "logs" / "app.log.1").exists())
            self.assertFalse((self.root / "logs" / "app.log.4").exists())
        finally:
            sys.excepthook = previous_hook
            logger.setLevel(previous_level)
            logger.removeHandler(handler)
            handler.close()


class TestDesktopDockPhase6(unittest.TestCase):
    def test_terminal_fallback_uses_the_folder_as_working_directory(self):
        folder = r"C:\Photos & Documents\Sam's trip"
        with patch("win_utils.shutil.which", return_value=None), patch("win_utils.subprocess.Popen") as spawn:
            open_folder_in_terminal(folder)

        spawn.assert_called_once_with(["powershell.exe", "-NoExit"], cwd=folder)

    def test_autostart_uses_only_the_frozen_executable(self):
        release = os.path.join(tempfile.gettempdir(), "Test Dock", "HakimiDesktopDock.exe")
        script = os.path.join(tempfile.gettempdir(), "unused", "main.py")
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", release), \
                patch("win_utils.winreg.OpenKey"), patch("win_utils.winreg.SetValueEx") as setter:
            self.assertTrue(set_autostart(True, script))
            self.assertEqual(setter.call_args.args[-1], f'"{release}"')

    def test_autostart_source_prefers_adjacent_pythonw(self):
        with tempfile.TemporaryDirectory(prefix="Dock test ") as directory:
            interpreter = Path(directory) / "python.exe"
            windowed = interpreter.with_name("pythonw.exe")
            windowed.touch()
            script = Path(directory) / "main.py"
            with patch.object(sys, "frozen", False, create=True), \
                    patch.object(sys, "executable", str(interpreter)), \
                    patch("win_utils.winreg.OpenKey"), patch("win_utils.winreg.SetValueEx") as setter:
                self.assertTrue(set_autostart(True, str(script)))
                self.assertEqual(setter.call_args.args[-1], f'"{windowed}" "{script}"')
                windowed.unlink()
                self.assertTrue(set_autostart(True, str(script)))
                self.assertEqual(setter.call_args.args[-1], f'"{interpreter}" "{script}"')


class TestDockRestart(unittest.TestCase):
    def setUp(self):
        self.events = Mock()
        self.controller = object.__new__(DockController)
        self.controller._closing = False
        self.controller.app_bar = self.events.app_bar
        self.controller.files_bar = self.events.files_bar
        self.controller._scanner = self.events.scanner
        self.controller.hotkeys = self.events.hotkeys
        self.controller.ipc_server = self.events.ipc
        self.controller.tray = self.events.tray
        self.controller.app = self.events.app
        self.controller.app._mutex_handle = 42

    def test_restart_cleans_up_once_before_leaving_the_event_loop(self):
        with patch("main.release_single_instance_mutex", self.events.release_mutex):
            self.controller.restart_app()
            self.controller.restart_app()
        self.assertEqual(self.events.mock_calls, [
            call.app_bar.save_geometry_to_config(),
            call.files_bar.save_geometry_to_config(),
            call.scanner.stop(),
            call.hotkeys.cleanup(),
            call.app_bar.force_close(),
            call.files_bar.force_close(),
            call.ipc.close(),
            call.tray.hide(),
            call.tray.deleteLater(),
            call.release_mutex(42),
            call.app.exit(RESTART_EXIT_CODE),
        ])
        self.assertIsNone(self.controller.app._mutex_handle)

    def test_save_failure_keeps_dock_running_and_allows_retry(self):
        self.events.app_bar.save_geometry_to_config.side_effect = PermissionError("read only")
        with self.assertLogs("hakimi_dock", level="ERROR"), patch("main.QMessageBox.warning") as warning:
            self.controller.restart_app()
        warning.assert_called_once()
        self.events.scanner.stop.assert_not_called()
        self.events.app.exit.assert_not_called()
        self.assertFalse(self.controller._closing)

    def test_relaunch_arguments_for_source_and_frozen_modes(self):
        arguments = ["-platform", "windows", "two words"]
        for frozen in (False, True):
            with self.subTest(frozen=frozen), patch.object(sys, "frozen", frozen, create=True), \
                    patch.dict(os.environ, {"HAKIMI_DOCK_DATA_DIR": "isolated profile"}, clear=True), \
                    patch("main.subprocess.Popen") as spawn:
                launch_replacement(arguments)
                command = spawn.call_args.args[0]
                expected = [sys.executable]
                if not frozen:
                    expected.append(str(Path(__file__).resolve().with_name("main.py")))
                self.assertEqual(command, expected + arguments)
                environment = dict(HAKIMI_DOCK_DATA_DIR="isolated profile")
                if frozen:
                    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
                self.assertEqual(spawn.call_args.kwargs["env"], environment)


if __name__ == "__main__":
    unittest.main()
