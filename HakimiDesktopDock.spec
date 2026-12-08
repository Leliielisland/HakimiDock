from pathlib import Path

from PyInstaller.utils.hooks.qt import pyside6_library_info


root = Path(SPECPATH)
icon = root / 'assets' / 'hakimi-dock.ico'
portraits = [root / 'assets' / f'gemini-{pose}.png' for pose in ('smile', 'curious')]
plugin_groups = ('platforms', 'imageformats', 'iconengines', 'styles')
qt_plugins = [
    entry for group in plugin_groups for entry in pyside6_library_info.collect_plugins(group)
]

analysis = Analysis(
    [str(root / 'main.py')],
    pathex=[str(root)],
    binaries=qt_plugins,
    datas=[(str(asset), 'assets') for asset in [icon, *portraits]],
    hiddenimports=['pythoncom', 'pywintypes', 'win32com.client', 'win32timezone'],
)
archive = PYZ(analysis.pure)
program = EXE(
    archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name='HakimiDesktopDock',
    icon=str(icon),
    version=str(root / 'version_info.txt'),
    console=False,
    upx=False,
)
distribution = COLLECT(
    program,
    analysis.binaries,
    analysis.datas,
    name='HakimiDesktopDock',
    upx=False,
)
