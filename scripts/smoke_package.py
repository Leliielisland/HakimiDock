"""Verify and start the Windows portable ZIP using a temporary profile."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile


def verify_package(dist, platform, expected_source_commit=None):
    archive, = dist.glob("HakimiDesktopDock-v*-win64.zip")
    checksum = archive.with_suffix(".zip.sha256").read_text(encoding="ascii").strip()
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if checksum != f"{actual}  {archive.name}":
        raise RuntimeError(f"Checksum mismatch for {archive.name}")

    with tempfile.TemporaryDirectory(prefix="hakimi-package-") as folder:
        root = Path(folder)
        with ZipFile(archive) as bundle:
            bundle.extractall(root)
        app_dir = root / "HakimiDesktopDock"
        executable = app_dir / "HakimiDesktopDock.exe"
        required = (
            executable,
            app_dir / "LICENSE",
            app_dir / "ASSETS_LICENSE.md",
            app_dir / "THIRD_PARTY_NOTICES.md",
            app_dir / "BUILD_VERSIONS.txt",
            app_dir / "HakimiDesktopDock-source.zip",
            app_dir / "_internal/assets/hakimi-dock.ico",
            app_dir / "_internal/assets/gemini-smile.png",
            app_dir / "_internal/assets/gemini-curious.png",
            app_dir / "licenses/CPython-LICENSE.txt",
            app_dir / "licenses/LGPL-3.0-only.txt",
            app_dir / "_internal/PySide6/Qt6Core.dll",
            app_dir / "_internal/PySide6/plugins/platforms/qwindows.dll",
        )
        for file in required:
            if not file.is_file() or not file.stat().st_size:
                raise RuntimeError(f"Missing build file {file.relative_to(app_dir)}")

        with ZipFile(app_dir / "HakimiDesktopDock-source.zip") as source:
            source_commit = source.comment.decode("ascii", errors="replace")
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source_commit):
                raise RuntimeError("The corresponding source ZIP has no valid Git commit ID")
            if expected_source_commit and source_commit != expected_source_commit:
                raise RuntimeError(
                    f"Source ZIP commit {source_commit} does not match build commit {expected_source_commit}"
                )
            for name in ("hakimi-dock.ico", "gemini-smile.png", "gemini-curious.png"):
                bundled = (app_dir / "_internal" / "assets" / name).read_bytes()
                if bundled != source.read(f"HakimiDesktopDock-source/assets/{name}"):
                    raise RuntimeError(f"Bundled artwork does not match the corresponding source: {name}")

        profile = root / "isolated profile"
        log = profile / "logs/app.log"
        windows = Path(os.environ["SystemRoot"])
        env = dict(os.environ, HAKIMI_DOCK_DATA_DIR=str(profile), QT_QPA_PLATFORM=platform)
        for variable in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(variable, None)
        env["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
        with subprocess.Popen([str(executable)], cwd=root, env=env) as process:
            try:
                deadline = time.monotonic() + 15
                while process.poll() is None and not log.is_file() and time.monotonic() < deadline:
                    time.sleep(.1)
                time.sleep(2)
                if process.poll() is not None or not log.is_file():
                    raise RuntimeError("Packaged dock did not reach first-run logging")
                log_text = log.read_text(encoding="utf-8")
                if any(" ERROR " in line or " CRITICAL " in line for line in log_text.splitlines()):
                    raise RuntimeError("Packaged dock logged an application error")
                prefs = json.loads((profile / "config.json").read_text(encoding="utf-8"))
                if (prefs["user"]["theme"] != "hakimi_starry"
                        or prefs["user"]["gemini_decor_mode"] != "minimal"
                        or prefs["user"]["avatar_hidden"]
                        or prefs["device"]["avatar_path"]):
                    raise RuntimeError("Unexpected theme or mascot preferences on first launch")
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
    print(f"Verified checksum, source {source_commit} and isolated {platform} startup: {archive.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("--platform", choices=("windows", "offscreen"), default="offscreen")
    parser.add_argument("--source-commit", help="Expected Git commit used to build the ZIP")
    args = parser.parse_args()
    verify_package(args.dist, args.platform, args.source_commit)
