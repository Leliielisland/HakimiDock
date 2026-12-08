# Hakimi Desktop Dock · 哈基米桌面收纳栏

[中文版](#中文) · [English](#english) · [技术架构 / Architecture](docs/ARCHITECTURE.md)

![深色应用栏和浅色文件栏，标题旁有 Gemini 角色头像](docs/dock-preview.png)

界面预览使用演示文件。角色、图标与预览图采用独立的授权审查。 [素材来源与授权状态](ASSETS_LICENSE.md)

## 中文

Hakimi Desktop Dock 是 Windows x64 桌面整理工具。应用与文件分别显示在两个浮动收纳栏，通过同一个系统托盘入口管理。桌面扫描、配置与日志均在本机完成。

- 应用分类、模糊搜索、最近使用、置顶，以及文件夹和文件筛选。
- 支持拖入项目、组内排序和跨栏移动。移除收纳栏条目不会删除源文件。
- 双栏可独立拖动、缩放、锁定、折叠或靠边隐藏。支持工作空间、快捷键和自定义主题。
- 其他应用进入独占全屏或无边框全屏时，双栏会暂时隐藏，屏幕边缘也不会唤醒。退出全屏后恢复原来的显示状态。如需在普通最大化时也隐藏双栏，可在「设置 → 外观与布局」开启「前台窗口最大化时隐藏双栏」。
- 可导入导出便携设置，并为失效路径重新绑定。本机布局及绝对路径保留在本机配置中。
- 首次启动使用「哈基米星空 · 蓝紫星光」和内置角色头像。可在设置中自定义、隐藏或恢复头像，也可选择静态、灵动或关闭装饰。

### 安装与卸载

1. 正式版本获准发布后，在 [Releases](https://github.com/Leliielisland/HakimiDock/releases) 下载 Windows x64 ZIP 和同名 SHA256 校验文件。发布前可按下方步骤从源码运行。
2. 完整解压到可写目录，运行 `HakimiDesktopDock.exe`，并将 `_internal` 目录留在同级。便携包自带 Python 和 Qt。
3. 卸载时，先关闭设置里的开机启动，再从托盘退出并删除解压目录。若要清除个人设置和日志，请先备份，再删除 `%LOCALAPPDATA%\HakimiDesktopDock`，或你通过 `HAKIMI_DOCK_DATA_DIR` 指定的目录。

### 技术架构

Python 与 PySide6 / Qt 6 提供界面。`main.py` 控制托盘、快捷键及窗口生命周期，`app_bar.py` 和 `files_bar.py` 负责收纳界面。`scan_worker.py` 在后台协调 `desktop_scanner.py`，通过 pywin32 解析 Windows 快捷方式。`config_manager.py` 管理分域配置、迁移和备份。Windows 发行包由 PyInstaller 构建。[架构详情](docs/ARCHITECTURE.md)

### AI 协作

Gemini 参与创意与角色设计方向，Codex 协助工程实现、回归验证和打包，ChatGPT 协助需求梳理、代码审查与设计反馈。头像生成记录与公开授权状态另行列明。 [素材来源与授权状态](ASSETS_LICENSE.md)

## English

Hakimi Desktop Dock organizes a Windows x64 desktop into separate floating bars for apps and for files and folders. A single tray icon controls both bars. Desktop scanning, preferences, and logs are handled locally.

- Group and pin apps, use fuzzy search and recent history, and filter files and folders.
- Drag items into a bar, reorder within a group, and move entries between bars. Removing an entry preserves the original file.
- Move, resize, lock, collapse, or auto-hide each bar independently. Workspaces, shortcuts, and custom themes are configurable.
- Both bars temporarily hide during exclusive or borderless fullscreen. The edge stays inactive until fullscreen ends, when the bars return to their previous state. Enable the maximized-window option in Appearance and Layout to hide both bars when the foreground window is maximized.
- Export portable preferences and rebind missing paths. Window layout and absolute bindings stay in the local profile.
- First launch uses the Hakimi Starry theme and bundled mascot portraits. Settings let you choose a local portrait, hide it, or restore the originals. Decoration can be static, animated, or disabled.

### Install and uninstall

1. After the approval and release, download the Windows x64 ZIP and matching SHA256 file from [Releases](https://github.com/Leliielisland/HakimiDock/releases). Before release, you can run the project from source using the instructions below.
2. Extract the whole ZIP to a writable location. Run `HakimiDesktopDock.exe` with `_internal` beside it. The portable package includes Python and Qt.
3. To uninstall, disable launch at sign-in, quit from the tray, and remove the extracted directory. Back up the profile before removing preferences or logs from `%LOCALAPPDATA%\HakimiDesktopDock` or the location configured through `HAKIMI_DOCK_DATA_DIR`.

### Architecture and AI collaboration

The Python/PySide6 / Qt 6 UI uses a tray controller, two bar widgets, a background scanner that resolves Windows shortcuts through pywin32, and a local configuration manager. PyInstaller builds the Windows package. Gemini contributed to the creative concept and character direction. Codex assisted implementation, regression testing, and packaging. ChatGPT assisted requirements, code review, and design feedback. The maintainer makes the final release decisions. [Architecture](docs/ARCHITECTURE.md)

The mascot portraits, icon, and preview have a separate rights review from the application code. [Artwork provenance and redistribution](ASSETS_LICENSE.md)

## 校验与开发 / Verification and development

在下载 ZIP 和校验文件的目录运行以下 PowerShell 命令。Run these PowerShell commands from the folder containing both downloads.

```powershell
$zip = '.\HakimiDesktopDock-v0.1.0-win64.zip'
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw).Trim() -split '\s+', 2)[0]
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
if ($actual -ne $expected) { throw 'SHA256 mismatch' }
Write-Output 'SHA256 OK'
```

从仓库根目录开发时，请使用 Windows x64 CPython 3.12。For development from the repository root, use CPython 3.12 on Windows x64.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe main.py
.\.venv\Scripts\python.exe -m unittest discover -v
.\.venv\Scripts\python.exe -m scripts.smoke_multiscreen
.\build_win64.ps1 -Python .\.venv\Scripts\python.exe
.\.venv\Scripts\python.exe scripts\smoke_package.py dist
```

双击 `启动收纳栏.bat` 时，脚本依次使用 `HAKIMI_DOCK_PYTHONW`、项目的 `.venv\Scripts\pythonw.exe` 和 `PATH` 中的解释器。The launcher checks those same locations in that order.

构建从干净的已提交源码生成 ZIP、SHA256 和包内对应应用源码。CI 上传构建工件，维护者审核后手动发布。The build uses a clean committed checkout and produces a ZIP, SHA256 checksum, and an embedded corresponding application source bundle. CI uploads build artifacts for maintainer review.

[贡献指南 / Contributing](CONTRIBUTING.md) · [安全报告 / Security](SECURITY.md) · [变更记录 / Changelog](CHANGELOG.md) · [GPL-3.0-only](LICENSE) · [第三方声明 / Third-party notices](THIRD_PARTY_NOTICES.md)
