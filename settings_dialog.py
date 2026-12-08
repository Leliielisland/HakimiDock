import os
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QKeySequenceEdit,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gemini_decor import GeminiAvatar, read_custom_avatar
from config_manager import DEFAULT_HOTKEYS
from hotkeys import parse_hotkey_string
from win_utils import (
    apply_tool_window_exstyle,
    are_desktop_icons_visible,
    is_autostart_enabled,
    set_autostart,
    toggle_desktop_icons,
)

HOTKEY_LABELS = [
    ("toggle_bars", "显示 / 收起双栏"),
    ("toggle_app_bar", "单独切换应用栏"),
    ("toggle_files_bar", "单独切换文件栏"),
    ("workspace_all", "切换：全部模式"),
    ("workspace_dev", "切换：开发模式"),
    ("workspace_study", "切换：学习模式"),
    ("workspace_play", "切换：娱乐模式"),
]


class PathRecoveryDialog(QDialog):
    """Review unresolved records from a completed background scan."""

    refresh_requested = Signal()

    def __init__(self, config_manager, parent=None):
        super().__init__(parent, Qt.Tool | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.config_manager = config_manager
        self.setWindowTitle("失效路径恢复")
        self.resize(620, 390)
        self._items = []
        self._scanning = False

        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        layout.addWidget(self.status)
        self.items = QListWidget(self)
        layout.addWidget(self.items, 1)
        self.old_path = QLabel(self)
        self.old_path.setTextFormat(Qt.PlainText)
        self.old_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.old_path.setWordWrap(True)
        layout.addWidget(self.old_path)

        layout.addWidget(QLabel("本机匹配候选", self))
        self.candidates = QComboBox(self)
        self.candidates.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        layout.addWidget(self.candidates)
        actions = QHBoxLayout()
        self.refresh_btn = QPushButton("重新扫描", self)
        self.apply_btn = QPushButton("绑定所选候选", self)
        self.browse_btn = QPushButton("手动选择路径…", self)
        close_btn = QPushButton("完成", self)
        for button in (self.refresh_btn, self.apply_btn, self.browse_btn, close_btn):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.items.currentRowChanged.connect(self._update_selection)
        self.candidates.currentIndexChanged.connect(self._update_actions)
        self.refresh_btn.clicked.connect(self._request_scan)
        self.apply_btn.clicked.connect(self._bind_candidate)
        self.browse_btn.clicked.connect(self._browse)
        close_btn.clicked.connect(self.accept)
        close_btn.setDefault(True)
        self.start_scan()
        self._update_selection()

    def start_scan(self):
        self._scanning = True
        self.status.setText("正在扫描本机路径…")
        self._update_actions()

    def _request_scan(self):
        self.start_scan()
        self.refresh_requested.emit()

    def set_results(self, items):
        self._scanning = False
        ordered = sorted(items, key=lambda item: (item.name.casefold(), item.reference))
        if self._items != ordered:
            previous = self._selected_item()
            self.items.clear()
            self._items = ordered
            for item in ordered:
                row = QListWidgetItem(item.name)
                row.setToolTip(item.path or item.raw_name)
                self.items.addItem(row)
            index = next((i for i, item in enumerate(ordered)
                          if previous and previous.reference == item.reference), 0)
            self.items.setCurrentRow(index)
            self._update_selection()
        self.status.setText(
            f"还有 {len(ordered)} 项路径需要处理。" if ordered else "未发现需要处理的失效路径。"
        )
        self._update_actions()

    def scan_failed(self):
        self._scanning = False
        self.status.setText("未能完成路径检查，请重新扫描。")
        self._update_actions()

    def _selected_item(self):
        row = self.items.currentRow()
        return self._items[row] if 0 <= row < len(self._items) else None

    def _update_selection(self):
        item = self._selected_item()
        self.old_path.setText("原路径：" + (item.path or "未绑定本机路径") if item else "")
        self.candidates.clear()
        if item and item.match_candidates:
            for path in item.match_candidates:
                self.candidates.addItem(path, path)
                self.candidates.setItemData(self.candidates.count() - 1, path, Qt.ToolTipRole)
        else:
            self.candidates.addItem("未找到匹配候选" if item else "—")
        self._update_actions()

    def _update_actions(self):
        selected = not self._scanning and self._selected_item() is not None
        candidate = self.candidates.currentData()
        self.candidates.setToolTip(candidate or "")
        self.candidates.setEnabled(selected and bool(candidate))
        self.apply_btn.setEnabled(selected and bool(candidate))
        self.browse_btn.setEnabled(selected)
        self.refresh_btn.setEnabled(not self._scanning)

    def _bind_candidate(self):
        self._bind(self._selected_item(), self.candidates.currentData())

    def _browse(self):
        item = self._selected_item()
        if item is None:
            return
        title = "手动选择绑定路径"
        if item.kind == "folder":
            path = QFileDialog.getExistingDirectory(self, title)
        else:
            path, _ = QFileDialog.getOpenFileName(self, title, "", "所有文件 (*.*)")
        if item not in self._items:
            return
        self._bind(item, path)

    def _bind(self, item, path):
        if not item or not path:
            return
        try:
            if self.config_manager.bind_item(item.reference, path, item.kind, replace_invalid=item.invalid):
                self._request_scan()
                return
        except OSError as exc:
            QMessageBox.warning(self, "绑定失败", f"无法保存路径绑定：\n{exc}")
            return
        QMessageBox.warning(self, "绑定失败", "所选路径不可用，或已绑定到另一个条目。")
        self._request_scan()


class SettingsDialog(QDialog):
    """Fluent tabbed settings dialog for Hakimi Desktop Dock."""

    settings_applied = Signal()
    reset_layout_requested = Signal()
    unhide_all_requested = Signal()
    workspace_selected = Signal(str)
    config_reloaded = Signal()

    def __init__(self, config_manager, entry_script_path, hotkey_failures=None, parent=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.entry_script_path = entry_script_path
        self.hotkey_failures = hotkey_failures or []
        self.recovery_requested = False
        self.setWindowTitle("哈基米桌面收纳栏 · 设置")
        self.setWindowFlags((self.windowFlags() & ~Qt.WindowContextHelpButtonHint) | Qt.Tool)
        self.setFixedWidth(500)

        theme = config_manager.theme_registry.get(config_manager.get("theme"))
        self._apply_dialog_style(theme)
        self._build_ui()

    def showEvent(self, event):
        super().showEvent(event)
        apply_tool_window_exstyle(int(self.winId()))

    def _apply_dialog_style(self, theme):
        fg_btn = theme["active_text"]
        self.setStyleSheet(f"""
        QDialog {{
            background-color: {theme['menu_bg']};
            color: {theme['text_primary']};
            font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
            font-size: 13px;
        }}
        QTabWidget::pane {{
            border: 1px solid {theme['input_border']};
            border-radius: 10px;
            background: {theme['input_bg']};
            padding: 8px;
        }}
        QTabBar::tab {{
            background: {theme['pill_bg']};
            color: {theme['text_secondary']};
            padding: 6px 14px;
            margin-right: 4px;
            border-top-left-radius: 8px;
            border-top-right-radius: 8px;
        }}
        QTabBar::tab:selected {{
            background: {theme['accent_app']};
            color: {fg_btn};
            font-weight: 700;
        }}
        QLabel#SectionTitle {{
            font-size: 13px;
            font-weight: 700;
            color: {theme['accent_app']};
            margin-top: 2px;
        }}
        QComboBox, QKeySequenceEdit, QListWidget {{
            background: {theme['input_bg']};
            border: 1px solid {theme['input_border']};
            border-radius: 8px;
            padding: 4px 10px;
            color: {theme['text_primary']};
        }}
        QComboBox QAbstractItemView {{
            background: {theme['menu_bg']};
            color: {theme['text_primary']};
            selection-background-color: {theme['menu_hover']};
        }}
        QCheckBox {{
            spacing: 8px;
            color: {theme['text_primary']};
        }}
        QSlider::groove:horizontal {{
            height: 6px;
            background: {theme['input_bg']};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: {theme['accent_app']};
            width: 14px;
            height: 14px;
            margin: -4px 0;
            border-radius: 7px;
        }}
        QPushButton {{
            background: {theme['pill_bg']};
            border: 1px solid {theme['input_border']};
            border-radius: 8px;
            padding: 6px 12px;
            color: {theme['text_primary']};
        }}
        QPushButton:hover {{
            background: {theme['pill_hover']};
        }}
        QPushButton#PrimaryBtn {{
            background: {theme['accent_app']};
            border: none;
            color: {fg_btn};
            font-weight: 700;
        }}
        """)

    def _make_slider_row(self, parent_widget, label_text, min_val, max_val, cur_val, unit):
        row = QHBoxLayout()
        lbl = QLabel(label_text, parent_widget)
        lbl.setFixedWidth(90)
        slider = QSlider(Qt.Horizontal, parent_widget)
        slider.setRange(min_val, max_val)
        slider.setValue(cur_val)
        val_lbl = QLabel(f"{cur_val}{unit}", parent_widget)
        val_lbl.setFixedWidth(48)
        val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider.valueChanged.connect(lambda v: val_lbl.setText(f"{v}{unit}"))
        row.addWidget(lbl)
        row.addWidget(slider, 1)
        row.addWidget(val_lbl)
        return row, slider

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_appearance_tab(), "外观与布局")
        self.tabs.addTab(self._build_workspace_hotkey_tab(), "工作空间与快捷键")
        self.tabs.addTab(self._build_backup_tab(), "导入导出与备份")
        root.addWidget(self.tabs)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存并应用", self)
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_save)
        root.addLayout(bottom)

    def _build_appearance_tab(self):
        tab = QWidget(self)
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        row_theme = QHBoxLayout()
        row_theme.addWidget(QLabel("主题风格：", tab))
        self.theme_combo = QComboBox(tab)
        for tid, tdata in self.config_manager.theme_registry.items():
            self.theme_combo.addItem(tdata["name"], tid)
        cur_theme = self.config_manager.theme_registry.get(self.config_manager.get("theme"))["id"]
        idx = self.theme_combo.findData(cur_theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        row_theme.addWidget(self.theme_combo, 1)
        lay.addLayout(row_theme)

        row = QHBoxLayout()
        row.addWidget(QLabel("角色装饰", tab))
        self.decor_combo = QComboBox(tab)
        for key, label in (("off", "Off · 关闭"), ("minimal", "Minimal · 静态"),
                           ("dynamic", "Dynamic · 灵动")):
            self.decor_combo.addItem(label, key)
        self.decor_combo.setCurrentIndex(self.decor_combo.findData(self.config_manager.get("gemini_decor_mode")))
        row.addWidget(self.decor_combo, 1)
        self.avatar = GeminiAvatar(tab)
        row.addWidget(self.avatar)
        lay.addLayout(row)

        avatar_row = QHBoxLayout()
        self.chk_hide_avatar = QCheckBox("隐藏头像", tab)
        self.chk_hide_avatar.setChecked(self.config_manager.get("avatar_hidden", False))
        avatar_row.addWidget(self.chk_hide_avatar)
        avatar_row.addStretch(1)
        self._avatar_path = self.config_manager.get("avatar_path", "")
        self.avatar.set_custom_portrait(read_custom_avatar(self._avatar_path))
        self.choose_avatar_btn = QPushButton("选择头像…", tab)
        self.choose_avatar_btn.clicked.connect(self._choose_avatar)
        avatar_row.addWidget(self.choose_avatar_btn)
        self.reset_avatar_btn = QPushButton("恢复默认头像", tab)
        self.reset_avatar_btn.clicked.connect(self._reset_avatar)
        avatar_row.addWidget(self.reset_avatar_btn)
        lay.addLayout(avatar_row)
        self.decor_combo.currentIndexChanged.connect(self._update_avatar_controls)
        self.chk_hide_avatar.toggled.connect(self._update_avatar_controls)
        self._update_avatar_controls()

        cur_op = int(round(self.config_manager.get("opacity", 0.94) * 100))
        r_op, self.opacity_slider = self._make_slider_row(tab, "玻璃透明度：", 45, 100, cur_op, "%")
        lay.addLayout(r_op)

        cur_icon = int(self.config_manager.get("icon_size", 42))
        r_icon, self.icon_slider = self._make_slider_row(tab, "图标大小：", 28, 72, cur_icon, "px")
        lay.addLayout(r_icon)

        cur_sp = int(self.config_manager.get("item_spacing", 6))
        r_sp, self.spacing_slider = self._make_slider_row(tab, "网格间距：", 2, 24, cur_sp, "px")
        lay.addLayout(r_sp)

        row_click = QHBoxLayout()
        row_click.addWidget(QLabel("启动方式：", tab))
        self.click_combo = QComboBox(tab)
        self.click_combo.addItem("单击图标立即打开（推荐）", "single")
        self.click_combo.addItem("双击图标打开", "double")
        idx_c = self.click_combo.findData(self.config_manager.get("click_mode", "single"))
        if idx_c >= 0:
            self.click_combo.setCurrentIndex(idx_c)
        row_click.addWidget(self.click_combo, 1)
        lay.addLayout(row_click)

        row_lvl = QHBoxLayout()
        row_lvl.addWidget(QLabel("窗口层级：", tab))
        self.level_combo = QComboBox(tab)
        self.level_combo.addItem("普通桌面窗口", "normal")
        self.level_combo.addItem("始终置顶显示", "top")
        self.level_combo.addItem("贴在桌面最底层", "bottom")
        idx_l = self.level_combo.findData(self.config_manager.get("window_level", "normal"))
        if idx_l >= 0:
            self.level_combo.setCurrentIndex(idx_l)
        row_lvl.addWidget(self.level_combo, 1)
        lay.addLayout(row_lvl)

        self.chk_hide_on_maximized = QCheckBox("前台窗口最大化时隐藏双栏", tab)
        self.chk_hide_on_maximized.setChecked(self.config_manager.get("hide_on_maximized"))
        lay.addWidget(self.chk_hide_on_maximized)

        app_state = self.config_manager.get_bar_state("app_bar")
        files_state = self.config_manager.get_bar_state("files_bar")

        row_app_ind = QHBoxLayout()
        row_app_ind.addWidget(QLabel("应用收纳栏：", tab))
        self.chk_app_autohide = QCheckBox("靠边自动隐藏", tab)
        self.chk_app_autohide.setChecked(bool(app_state.get("auto_hide", False)))
        self.chk_app_locked = QCheckBox("锁定位置与尺寸", tab)
        self.chk_app_locked.setChecked(bool(app_state.get("locked", False)))
        row_app_ind.addWidget(self.chk_app_autohide)
        row_app_ind.addWidget(self.chk_app_locked)
        row_app_ind.addStretch(1)
        lay.addLayout(row_app_ind)

        row_files_ind = QHBoxLayout()
        row_files_ind.addWidget(QLabel("文件收纳栏：", tab))
        self.chk_files_autohide = QCheckBox("靠边自动隐藏", tab)
        self.chk_files_autohide.setChecked(bool(files_state.get("auto_hide", False)))
        self.chk_files_locked = QCheckBox("锁定位置与尺寸", tab)
        self.chk_files_locked.setChecked(bool(files_state.get("locked", False)))
        row_files_ind.addWidget(self.chk_files_autohide)
        row_files_ind.addWidget(self.chk_files_locked)
        row_files_ind.addStretch(1)
        lay.addLayout(row_files_ind)

        self.chk_autostart = QCheckBox("开机自动启动哈基米桌面收纳栏", tab)
        self.chk_autostart.setChecked(is_autostart_enabled())
        lay.addWidget(self.chk_autostart)
        lay.addStretch(1)
        return tab

    def _build_workspace_hotkey_tab(self):
        tab = QWidget(self)
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        ws_title = QLabel("工作空间预设", tab)
        ws_title.setObjectName("SectionTitle")
        lay.addWidget(ws_title)

        row_ws = QHBoxLayout()
        self.ws_combo = QComboBox(tab)
        self._reload_workspace_combo()
        btn_apply_ws = QPushButton("立即切换", tab)
        btn_apply_ws.clicked.connect(
            lambda: self.workspace_selected.emit(self.ws_combo.currentData())
        )
        btn_new_ws = QPushButton("+ 新建", tab)
        btn_new_ws.clicked.connect(self._create_workspace)
        btn_del_ws = QPushButton("删除", tab)
        btn_del_ws.clicked.connect(self._delete_workspace)
        row_ws.addWidget(self.ws_combo, 1)
        row_ws.addWidget(btn_apply_ws)
        row_ws.addWidget(btn_new_ws)
        row_ws.addWidget(btn_del_ws)
        lay.addLayout(row_ws)

        sep = QFrame(tab)
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: rgba(148, 163, 184, 0.25);")
        lay.addWidget(sep)

        hk_title = QLabel("全局快捷键（点击输入框按下组合键）", tab)
        hk_title.setObjectName("SectionTitle")
        lay.addWidget(hk_title)

        self.hotkey_edits = {}
        cur_hotkeys = self.config_manager.get("hotkeys", DEFAULT_HOTKEYS)
        for key, label in HOTKEY_LABELS:
            row = QHBoxLayout()
            lbl = QLabel(label + "：", tab)
            lbl.setFixedWidth(135)
            edit = QKeySequenceEdit(QKeySequence(cur_hotkeys.get(key, "")), tab)
            btn_clr = QPushButton("清空", tab)
            btn_clr.setFixedWidth(54)
            btn_clr.clicked.connect(lambda _=False, e=edit: e.clear())
            row.addWidget(lbl)
            row.addWidget(edit, 1)
            row.addWidget(btn_clr)
            lay.addLayout(row)
            self.hotkey_edits[key] = edit

        if self.hotkey_failures:
            warn_txt = "、".join(f"{seq}({reason})" for _, seq, reason in self.hotkey_failures)
            warn = QLabel(f"⚠ 部分快捷键注册失败：{warn_txt}", tab)
            warn.setWordWrap(True)
            warn.setStyleSheet("color: #FB7185; font-size: 11px;")
            lay.addWidget(warn)

        row_hk_reset = QHBoxLayout()
        row_hk_reset.addStretch(1)
        btn_hk_default = QPushButton("恢复默认快捷键", tab)
        btn_hk_default.clicked.connect(self._reset_default_hotkeys)
        row_hk_reset.addWidget(btn_hk_default)
        lay.addLayout(row_hk_reset)
        lay.addStretch(1)
        return tab

    def _build_backup_tab(self):
        tab = QWidget(self)
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        io_title = QLabel("配置导入与导出", tab)
        io_title.setObjectName("SectionTitle")
        lay.addWidget(io_title)

        row_io = QHBoxLayout()
        btn_export = QPushButton("📤 导出配置 (.json)...", tab)
        btn_export.clicked.connect(self._export_config)
        btn_import = QPushButton("📥 导入配置 (.json)...", tab)
        btn_import.clicked.connect(self._import_config)
        row_io.addWidget(btn_export)
        row_io.addWidget(btn_import)
        lay.addLayout(row_io)

        btn_recovery = QPushButton("检查失效路径…", tab)
        btn_recovery.clicked.connect(self._open_path_recovery)
        lay.addWidget(btn_recovery)

        bk_title = QLabel("本地配置快照备份", tab)
        bk_title.setObjectName("SectionTitle")
        lay.addWidget(bk_title)

        self.backup_list = QListWidget(tab)
        self.backup_list.setFixedHeight(140)
        self._refresh_backups_list()
        lay.addWidget(self.backup_list)

        row_bk = QHBoxLayout()
        btn_snap = QPushButton("💾 立即备份快照", tab)
        btn_snap.clicked.connect(self._create_snapshot)
        btn_restore = QPushButton("♻ 恢复选中备份", tab)
        btn_restore.clicked.connect(self._restore_snapshot)
        row_bk.addWidget(btn_snap)
        row_bk.addWidget(btn_restore)
        lay.addLayout(row_bk)

        sep = QFrame(tab)
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color: rgba(148, 163, 184, 0.25);")
        lay.addWidget(sep)

        u_lbl = QLabel("桌面管理快捷操作", tab)
        u_lbl.setObjectName("SectionTitle")
        lay.addWidget(u_lbl)

        row_tools = QHBoxLayout()
        self.btn_desk_icons = QPushButton(tab)
        self._update_desk_icons_btn()
        self.btn_desk_icons.clicked.connect(self._on_toggle_desk_icons)

        btn_unhide = QPushButton("恢复已移除桌面项", tab)
        btn_unhide.clicked.connect(self._on_unhide_all)

        btn_reset = QPushButton("重置双栏默认布局", tab)
        btn_reset.clicked.connect(self.reset_layout_requested.emit)

        row_tools.addWidget(self.btn_desk_icons)
        row_tools.addWidget(btn_unhide)
        row_tools.addWidget(btn_reset)
        lay.addLayout(row_tools)
        lay.addStretch(1)
        return tab

    def _reload_workspace_combo(self):
        self.ws_combo.clear()
        for ws in self.config_manager.get_workspaces():
            self.ws_combo.addItem(f"{ws.get('icon', '✨')} {ws['name']}", ws["id"])
        active_id = self.config_manager.get("active_workspace", "all")
        idx = self.ws_combo.findData(active_id)
        if idx >= 0:
            self.ws_combo.setCurrentIndex(idx)

    def _create_workspace(self):
        name, ok = QInputDialog.getText(self, "新建工作空间", "输入新工作空间名称：")
        if not ok or not name.strip():
            return
        cats = [c["id"] for c in self.config_manager.get_categories()]
        # Let user choose one category or all
        choices = ["全部应用分类"] + [c["name"] for c in self.config_manager.get_categories()]
        picked, ok2 = QInputDialog.getItem(self, "聚焦分类", "选择该模式主要显示的应用分类：", choices, 0, False)
        if not ok2:
            return
        sel_cats = []
        if picked != "全部应用分类":
            for c in self.config_manager.get_categories():
                if c["name"] == picked:
                    sel_cats = [c["id"]]
                    break
        new_ws = self.config_manager.add_workspace(name.strip(), "✨", sel_cats, "all")
        self._reload_workspace_combo()
        idx = self.ws_combo.findData(new_ws["id"])
        if idx >= 0:
            self.ws_combo.setCurrentIndex(idx)

    def _delete_workspace(self):
        wid = self.ws_combo.currentData()
        if not self.config_manager.delete_workspace(wid):
            QMessageBox.information(self, "提示", "内置默认工作空间预设不可删除。")
            return
        self._reload_workspace_combo()
        self.workspace_selected.emit(self.config_manager.get("active_workspace", "all"))

    def _reset_default_hotkeys(self):
        for key, edit in self.hotkey_edits.items():
            edit.setKeySequence(QKeySequence(DEFAULT_HOTKEYS.get(key, "")))

    def _refresh_backups_list(self):
        self.backup_list.clear()
        for p in self.config_manager.list_backups():
            item = QListWidgetItem(os.path.basename(p))
            item.setData(Qt.UserRole, p)
            self.backup_list.addItem(item)

    def _create_snapshot(self):
        p = self.config_manager.create_backup_snapshot("manual")
        self._refresh_backups_list()
        QMessageBox.information(self, "备份完成", f"已创建配置快照：\n{os.path.basename(p)}")

    def _restore_snapshot(self):
        cur = self.backup_list.currentItem()
        if not cur:
            QMessageBox.information(self, "提示", "请先在列表中选择一个快照备份。")
            return
        path = cur.data(Qt.UserRole)
        try:
            self.config_manager.restore_backup(path)
            self.config_reloaded.emit()
            QMessageBox.information(self, "恢复成功", "已从所选快照恢复配置并立即生效。")
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "恢复失败", str(exc))

    def _export_config(self):
        target, _ = QFileDialog.getSaveFileName(
            self, "导出配置", "hakimi-dock-config.json", "JSON 文件 (*.json)"
        )
        if not target:
            return
        try:
            self.config_manager.export_config(target)
            QMessageBox.information(self, "导出成功", f"配置已导出至：\n{target}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _import_config(self):
        src, _ = QFileDialog.getOpenFileName(
            self, "导入配置", "", "JSON 文件 (*.json)"
        )
        if not src:
            return
        try:
            self.config_manager.import_config(src)
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.config_reloaded.emit()
        self._open_path_recovery()

    def _open_path_recovery(self):
        self.recovery_requested = True
        self.accept()

    def _update_desk_icons_btn(self):
        vis = are_desktop_icons_visible()
        self.btn_desk_icons.setText("隐藏系统桌面图标" if vis else "显示系统桌面图标")

    def _on_toggle_desk_icons(self):
        toggle_desktop_icons()
        self._update_desk_icons_btn()

    def _on_unhide_all(self):
        self.config_manager.unhide_all()
        self.unhide_all_requested.emit()

    def _choose_avatar(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择本机头像", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if not path:
            return
        avatar = read_custom_avatar(path)
        if avatar.isNull():
            QMessageBox.warning(self, "无法读取头像", "请选择最长边不超过 4096 像素的 PNG、JPEG 或 WebP 图片。")
            return
        self._avatar_path = path
        self.avatar.set_custom_portrait(avatar)
        self._update_avatar_controls()

    def _reset_avatar(self):
        self._avatar_path = ""
        self.avatar.set_custom_portrait(read_custom_avatar(""))
        self.chk_hide_avatar.setChecked(False)
        if self.decor_combo.currentData() == "off":
            self.decor_combo.setCurrentIndex(self.decor_combo.findData("minimal"))
        self._update_avatar_controls()

    def _update_avatar_controls(self):
        hidden = self.chk_hide_avatar.isChecked() or self.decor_combo.currentData() == "off"
        self.avatar.setVisible(not hidden)
        self.reset_avatar_btn.setEnabled(bool(self._avatar_path) or hidden)

    def _save(self):
        new_hotkeys = {}
        for key, label in HOTKEY_LABELS:
            edit = self.hotkey_edits[key]
            seq = edit.keySequence().toString(QKeySequence.PortableText).strip()
            if seq and parse_hotkey_string(seq) is None:
                QMessageBox.warning(self, "快捷键格式不支持", f"{label}需要使用单组受支持的组合键。")
                edit.setFocus()
                return
            new_hotkeys[key] = seq

        self.config_manager.set("theme", self.theme_combo.currentData(), persist=False)
        self.config_manager.set("gemini_decor_mode", self.decor_combo.currentData(), persist=False)
        self.config_manager.set("avatar_hidden", self.chk_hide_avatar.isChecked(), persist=False)
        self.config_manager.set("avatar_path", self._avatar_path, persist=False)
        self.config_manager.set("opacity", round(self.opacity_slider.value() / 100.0, 2), persist=False)
        self.config_manager.set("icon_size", self.icon_slider.value(), persist=False)
        self.config_manager.set("item_spacing", self.spacing_slider.value(), persist=False)
        self.config_manager.set("click_mode", self.click_combo.currentData(), persist=False)
        self.config_manager.set("window_level", self.level_combo.currentData(), persist=False)
        self.config_manager.set("hide_on_maximized", self.chk_hide_on_maximized.isChecked(), persist=False)
        self.config_manager.set("dock_paired", False, persist=False)
        self.config_manager.set("show_in_taskbar", False, persist=False)

        self.config_manager.set("hotkeys", new_hotkeys, persist=False)

        app_auto = self.chk_app_autohide.isChecked()
        self.config_manager.update_bar_state(
            "app_bar",
            {
                "auto_hide": app_auto,
                "pinned_visible": (not app_auto),
                "locked": self.chk_app_locked.isChecked(),
            },
            persist=False,
        )

        files_auto = self.chk_files_autohide.isChecked()
        self.config_manager.update_bar_state(
            "files_bar",
            {
                "auto_hide": files_auto,
                "pinned_visible": (not files_auto),
                "locked": self.chk_files_locked.isChecked(),
            },
            persist=False,
        )

        self.config_manager.save()
        set_autostart(self.chk_autostart.isChecked(), self.entry_script_path)
        self.settings_applied.emit()
        self.accept()
