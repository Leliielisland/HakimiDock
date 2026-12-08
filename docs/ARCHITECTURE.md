# 架构说明

Hakimi Desktop Dock 是单进程 Windows 桌面应用。`main.py` 创建一个 `QApplication` 和一个 `DockController`。Windows 命名互斥体约束实例数，Qt 本地 IPC 让再次启动能唤回已有双栏。

| 模块 | 职责 |
| --- | --- |
| `app_bar.py`、`files_bar.py`、`ui_widgets.py` | 双栏和条目控件、搜索结果、拖拽、屏幕边缘隐藏及路径重绑入口。 |
| `settings_dialog.py`、`themes.py`、`hotkeys.py` | 用户设置、主题校验、Windows 全局快捷键。 |
| `main.py` | 托盘、信号编排、桌面监听和防抖、扫描结果比对、刷新及退出。 |
| `desktop_scanner.py`、`classifier.py`、`scan_worker.py` | 扫描、分类、无效条目保留、候选匹配和单工作线程调度。 |
| `config_manager.py` | Schema 7 的读取、验证、旧配置迁移、备份和持久化。 |
| `win_utils.py` | Windows Shell 路径、快捷方式、图标、任务栏样式、启动及自启动注册表适配。 |

## 扫描和关闭

文件系统监听、定时轮询和手动刷新由控制器归并。工作线程接收脱离主线程配置的快照，在自己的 COM 环境中遍历目录和解析 `.lnk`，返回候选绑定及条目。扫描线程访问 Windows Shell 数据，Qt 控件和图标绘制留在主线程。控制器在主线程提交候选绑定并比对 `compute_scan_signature`，相同签名的后台刷新跳过界面重建。

每次仅运行一项扫描。处理中保留最新待处理请求。退出时停止监听计时、请求工作线程中断并等待其释放 COM，再关闭双栏、托盘和 IPC。

## 数据和显示

`config.json` 的 `user` 区保存用户偏好，按逻辑 ID 保存条目分类、置顶和排序。`device` 区保存双栏布局、场景布局、绝对路径绑定和本机使用记录。导出携带 `user` 区，设备区由目标设备保留。启动读取和导入共用版本迁移与字段校验，写入使用 `.tmp` 替换，并保存最近一个有效版本为 `.bak`。版本迁移和日志位置不依赖进程当前目录。

双栏分别管理逻辑坐标、锁定及隐藏状态，显示器选择通过 `screen_for_rect()`。Qt 6 在 Windows 上默认使用 Per-Monitor V2。收纳栏按 Qt 逻辑坐标定位，并在窗口换屏后重新按目标屏幕的工作区约束几何。

## 打包边界

PyInstaller spec 使用窗口模式和 `onedir`，收集 Windows 平台、图片、图标和样式插件及程序图标。冻结态自启动指向发布目录下的 `.exe`；配置、日志和主题仍由用户数据目录管理。构建脚本会检查生成的 PE 类型和必要资源，并附上校验值及对应源码。
