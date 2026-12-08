"""Exercise two Qt screens and per-monitor scaling without physical monitors."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app_bar import AppOrganizerBar
from config_manager import ConfigManager
from files_bar import FilesOrganizerBar
from themes import get_theme
from ui_widgets import screen_for_rect


def main():
    with TemporaryDirectory(prefix="hakimi-dual-dpi-") as directory:
        root = Path(directory)
        primary = {"name": "Primary", "x": 0, "y": 0, "width": 1600, "height": 900, "logicalDpi": 96}
        secondary = {"name": "Secondary", "x": -1920, "y": 90, "width": 1920, "height": 1080, "logicalDpi": 144}
        screens = [dict(screen, logicalBaseDpi=96, dpr=1.0) for screen in (primary, secondary)]
        config_file = root / "screens.json"
        config_file.write_text(json.dumps({"screens": screens}), encoding="utf-8")
        for variable in ("QT_SCALE_FACTOR", "QT_SCREEN_SCALE_FACTORS", "QT_ENABLE_HIGHDPI_SCALING"):
            os.environ.pop(variable, None)
        # The platform argument uses colons as separators, so pass a relative filename on Windows.
        cwd = Path.cwd()
        os.chdir(root)
        try:
            app = QApplication(["dock-dpi-check", "-platform", f"offscreen:configfile={config_file.name}"])
        finally:
            os.chdir(cwd)

        primary, secondary = app.screens()
        assert (primary.devicePixelRatio(), secondary.devicePixelRatio()) == (1.0, 1.5)
        config = ConfigManager(str(root / "config.json"))
        app_bar = AppOrganizerBar(config, get_theme("dark_glass"))
        files_bar = FilesOrganizerBar(config, get_theme("light_glass"))
        try:
            for bar in (app_bar, files_bar):
                config.update_bar_state(bar.bar_key, {"x": 40, "y": 60, "width": 800, "height": 420})
                bar.restore_geometry_from_config()
                bar.show()
            app.processEvents()
            assert app_bar.grab().devicePixelRatio() == 1.0
            companion_geometry = files_bar.geometry()
            bounds = secondary.availableGeometry()

            app_bar.move(bounds.bottomRight() - QPoint(100, 90))
            app_bar.ensure_on_screen(secondary, user_placement=True)
            QTest.qWait(100)  # Let the deferred screenChanged geometry correction finish.
            assert bounds.contains(app_bar.geometry())
            assert screen_for_rect(app_bar.geometry()) == secondary
            assert app_bar.windowHandle().screen() == secondary
            assert app_bar.grab().devicePixelRatio() == 1.5
            assert files_bar.geometry() == companion_geometry
            assert files_bar.grab().devicePixelRatio() == 1.0

            app_bar.move(primary.availableGeometry().topLeft() + QPoint(40, 60))
            app_bar.ensure_on_screen(primary, user_placement=True)
            QTest.qWait(100)
            assert app_bar.windowHandle().screen() == primary
            assert app_bar.grab().devicePixelRatio() == 1.0
            print("Qt dual-screen check passed: 100% to 150% and back, window fitted and companion unchanged.")
        finally:
            app_bar.force_close()
            files_bar.force_close()


if __name__ == "__main__":
    main()
