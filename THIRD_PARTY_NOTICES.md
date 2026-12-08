# 第三方声明

本项目源码适用 [GNU General Public License v3.0 only](LICENSE)。下表记录 Windows x64 pip 构建所用组件的许可和对应源码来源。第三方组件保留各自的权利声明和许可证。

| 组件 | 许可与对应来源 |
| --- | --- |
| PySide6 Essentials 6.12.1、Shiboken6 6.12.1 | Qt for Python 官方 Windows x64 wheel，提供 LGPL v3、GPL 及商业许可选项。此构建使用开源许可选项。[PySide6 wheel](https://pypi.org/project/PySide6-Essentials/6.12.1/#files) · [Shiboken6 wheel](https://pypi.org/project/shiboken6/6.12.1/#files) · [官方对应源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) · [第三方归属](https://doc.qt.io/qtforpython-6/licenses.html) |
| Qt 6.12.1 | 来自 PySide6 Essentials wheel 的动态库与插件，使用开源 Qt 许可选项，各模块和组件保留各自许可。[官方对应源码](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/) · [Qt 许可说明](https://doc.qt.io/qt-6.12/licensing.html) · [第三方声明](https://doc.qt.io/qt-6.12/licenses-used-in-qt.html) |
| pywin32 311 | PyPI 许可标记为 Python Software Foundation License，项目各组件另附原始许可证文件，均随构建保留。[发行包](https://pypi.org/project/pywin32/311/) · [对应源码](https://github.com/mhammond/pywin32/tree/b311) |
| CPython 3.12 | PSF 许可及随发行版提供的组件声明，构建会复制完整 `LICENSE.txt`。补丁版本及对应 Python 发布页面记录于 `BUILD_VERSIONS.txt`。[许可说明](https://docs.python.org/3.12/license.html) |
| PyInstaller 6.14.2 | GPL v2 及打包分发例外，部分文件使用 Apache 2.0。该例外允许按应用与其依赖的许可分发打包产物。[许可及分发例外](https://pyinstaller.org/en/v6.14.2/license.html) · [对应源码](https://github.com/pyinstaller/pyinstaller/tree/v6.14.2) |

ZIP 内的 `licenses/` 保存许可证和发行包提供的组件清单。该版本的 Windows wheel 随附商业许可文本和 SBOM，包另外附上来自 Qt 6.12.1 官方源码、并与 PySide6 6.12.1 源码一致的 [LGPL v3 正文](licenses/LGPL-3.0-only.txt)。`HakimiDesktopDock-source.zip` 包含对应的应用源码及构建脚本。Qt 运行时以独立 DLL 随包提供，用户可以在解压后的应用目录中替换为兼容的 Qt DLL，以调试或使用其修改版；相关许可详见所附 LGPL v3 文本。

重新分发二进制时请随包保留上述文件，并按各组件的许可确保收件人能取得实际构建版本的完整对应源码。私有 Release 的访问权限也应覆盖相应源码。依赖版本或收集的模块发生变化时，应按 `BUILD_VERSIONS.txt` 和实际产物更新对应来源及声明。

## 图标、插画和字体

| 资源 | 来源和状态 |
| --- | --- |
| 应用 ICO、两张内置角色头像及 README 预览图 | 素材来源、AI 生成记录和确认的分发范围见 [ASSETS_LICENSE.md](ASSETS_LICENSE.md)。 |
| Microsoft YaHei UI、Segoe UI Variable、Segoe UI | 运行时向 Windows 请求的系统字体。仓库及便携包不附字体文件。 |
