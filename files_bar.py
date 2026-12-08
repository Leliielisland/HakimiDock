from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QPainterPath
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from fuzzy_search import ranked_matches
from gemini_decor import GeminiBadge
from themes import build_shared_qss
from ui_widgets import BaseGlassBar, CategoryCard, ItemTileWidget
from win_utils import (
    find_vscode_exe,
    get_desktop_dirs,
    launch_item,
    open_folder_in_terminal,
    open_folder_in_vscode,
    open_in_explorer,
    open_properties,
)


class FilesBadgeIcon(GeminiBadge):
    """Minimalist folder-shelf icon painted with files accent."""

    def __init__(self, color_hex="#F59E0B", parent=None):
        super().__init__(color_hex, "curious", parent)

    def draw_symbol(self, p):
        c = QColor(self.color_hex)
        p.setPen(Qt.NoPen)

        c_back = QColor(self.color_hex)
        c_back.setAlpha(155)
        p.setBrush(c_back)
        p.drawRoundedRect(2, 4, 9, 6, 2, 2)

        p.setBrush(c)
        path = QPainterPath()
        path.addRoundedRect(2, 7, 18, 12, 3, 3)
        p.drawPath(path)


class FilesOrganizerBar(BaseGlassBar):
    """Separate dedicated floating glass bar for Desktop Folders and Files."""

    refresh_requested = Signal()
    theme_changed = Signal(str)
    settings_requested = Signal()
    reset_self_requested = Signal()
    hakimi_decor_toggled = Signal(bool)

    def __init__(self, config_manager, theme, parent=None):
        super().__init__("files_bar", config_manager, theme, accent_key="accent_files", parent=parent)
        self._folders = []
        self._files = []
        self._visible_items = []
        self._search_text = ""

        self._build_ui()
        self.apply_theme(theme)
        self._initialized = True

        self.external_urls_dropped.connect(self._on_external_urls_dropped)
        self.cross_bar_item_dropped.connect(self._on_cross_bar_item_dropped)

    def _build_ui(self):
        header = QWidget(self.surface)
        hbox = QHBoxLayout(header)
        hbox.setContentsMargins(2, 0, 2, 0)
        hbox.setSpacing(8)

        self.badge_icon = FilesBadgeIcon(self.theme["accent_files"], header)
        self.surface.decoration.attach_badge(self.badge_icon)
        self.title_lbl = QLabel("文件夹与文件", header)
        self.title_lbl.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")

        self.count_lbl = QLabel("0 项", header)
        self.count_lbl.setStyleSheet(
            f"font-size: 11px; color: {self.theme['text_secondary']}; "
            f"background: {self.theme['pill_bg']}; border-radius: 10px; padding: 2px 8px;"
        )

        self.search_input = QLineEdit(header)
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("搜索文件夹/文件...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedWidth(155)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self._open_first_match)
        self.search_input.installEventFilter(self)

        self.sort_btn = QPushButton(header)
        self.sort_btn.setObjectName("HeaderPill")
        self.sort_btn.setCursor(Qt.PointingHandCursor)
        self.sort_btn.setToolTip("切换排序方式（自定义 / 名称 / 时间 / 大小）")
        self.sort_btn.clicked.connect(self._cycle_sort)

        self.pin_btn = QPushButton("📌", header)
        self.pin_btn.setObjectName("IconBtn")
        self.pin_btn.setCursor(Qt.PointingHandCursor)
        self.pin_btn.clicked.connect(self._toggle_pin_visible)

        self.refresh_btn = QPushButton("↻", header)
        self.refresh_btn.setObjectName("IconBtn")
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.setToolTip("刷新桌面文件夹与文件")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)

        self.menu_btn = QPushButton("⚙", header)
        self.menu_btn.setObjectName("IconBtn")
        self.menu_btn.setCursor(Qt.PointingHandCursor)
        self.menu_btn.setToolTip("本栏设置、添加文件夹/文件与布局选项")
        self.menu_btn.clicked.connect(self._open_quick_menu)

        self.collapse_btn = QPushButton("—", header)
        self.collapse_btn.setObjectName("IconBtn")
        self.collapse_btn.setCursor(Qt.PointingHandCursor)
        self.collapse_btn.setToolTip("收起 / 展开文件夹与文件栏")
        self.collapse_btn.clicked.connect(self.toggle_collapsed)

        hbox.addWidget(self.badge_icon)
        hbox.addWidget(self.title_lbl)
        hbox.addWidget(self.count_lbl)
        hbox.addStretch(1)
        hbox.addWidget(self.search_input)
        hbox.addWidget(self.sort_btn)
        hbox.addWidget(self.pin_btn)
        hbox.addWidget(self.refresh_btn)
        hbox.addWidget(self.menu_btn)
        hbox.addWidget(self.collapse_btn)
        self.surface_layout.addWidget(header)

        self.filter_bar = QWidget(self.surface)
        fbox = QHBoxLayout(self.filter_bar)
        fbox.setContentsMargins(0, 0, 0, 0)
        fbox.setSpacing(6)

        self.btn_all = QPushButton("全部", self.filter_bar)
        self.btn_folders = QPushButton("📁 文件夹", self.filter_bar)
        self.btn_files = QPushButton("📄 文件", self.filter_bar)
        for key, btn in [("all", self.btn_all), ("folders", self.btn_folders), ("files", self.btn_files)]:
            btn.setObjectName("TabPill")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self._select_filter(k))
            fbox.addWidget(btn)

        fbox.addStretch(1)

        self.open_desktop_btn = QPushButton("打开桌面目录", self.filter_bar)
        self.open_desktop_btn.setObjectName("TabPill")
        self.open_desktop_btn.setCursor(Qt.PointingHandCursor)
        self.open_desktop_btn.setToolTip("在资源管理器中打开用户桌面目录")
        self.open_desktop_btn.clicked.connect(self._open_desktop_dir)
        fbox.addWidget(self.open_desktop_btn)

        self.surface_layout.addWidget(self.filter_bar)

        self.scroll = QScrollArea(self.surface)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.viewport().setStyleSheet("background: transparent;")

        self.scroll_content = QWidget()
        self.scroll_content.setStyleSheet("background: transparent;")
        self.body_layout = QVBoxLayout(self.scroll_content)
        self.body_layout.setContentsMargins(0, 2, 4, 4)
        self.body_layout.setSpacing(10)
        self.scroll.setWidget(self.scroll_content)
        self.surface_layout.addWidget(self.scroll, 1)

        self._update_sort_button()
        self._update_filter_pills()
        self._update_pin_button_ui()

    def eventFilter(self, obj, event):
        if obj is self.search_input and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key_Escape:
            self.search_input.clear()
            return True
        return super().eventFilter(obj, event)

    def _open_first_match(self):
        if self._visible_items:
            self._open_item(self._visible_items[0], record=False)

    def _open_desktop_dir(self):
        user_desktop, _ = get_desktop_dirs()
        open_in_explorer(user_desktop)

    def _update_pin_button_ui(self):
        pinned = self.is_pinned_visible()
        self.pin_btn.setText("📌" if pinned else "🧲")
        self.pin_btn.setToolTip(
            "当前：固定显示（点击切换为靠边自动隐藏）"
            if pinned
            else "当前：靠边自动隐藏（点击恢复固定显示）"
        )

    def _toggle_pin_visible(self):
        self.set_pinned_visible(not self.is_pinned_visible())
        self._update_pin_button_ui()

    def _update_sort_button(self):
        s = self.config_manager.get("files_sort", "name")
        label = {
            "custom": "自定义序",
            "name": "按名称",
            "size": "按大小",
            "mtime": "按时间",
        }.get(s, "按名称")
        self.sort_btn.setText(label)

    def _cycle_sort(self):
        order = ["name", "custom", "mtime", "size"]
        cur = self.config_manager.get("files_sort", "name")
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "name"
        self.config_manager.set("files_sort", nxt)
        self._update_sort_button()
        self._render_items()

    def _select_filter(self, key):
        self.config_manager.set("files_filter", key)
        self._update_filter_pills()
        self._render_items()

    def _update_filter_pills(self):
        cur = self.config_manager.get("files_filter", "all")
        self.btn_all.setText(f"全部 ({len(self._folders) + len(self._files)})")
        self.btn_folders.setText(f"📁 文件夹 ({len(self._folders)})")
        self.btn_files.setText(f"📄 文件 ({len(self._files)})")
        for key, btn in [("all", self.btn_all), ("folders", self.btn_folders), ("files", self.btn_files)]:
            btn.setProperty("active", cur == key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _on_search_changed(self, text):
        self._search_text = text.strip()
        self._render_items()

    def _on_collapse_state_changed(self, collapsed):
        self.search_input.setVisible(not collapsed)
        self.sort_btn.setVisible(not collapsed)
        self.pin_btn.setVisible(not collapsed)
        self.refresh_btn.setVisible(not collapsed)
        self.menu_btn.setVisible(not collapsed)
        self.filter_bar.setVisible(not collapsed)
        self.scroll.setVisible(not collapsed)
        self.collapse_btn.setText("▾" if collapsed else "—")

    def apply_theme(self, theme):
        super().apply_theme(theme)
        self.badge_icon.set_color(theme["accent_files"])
        self.setStyleSheet(build_shared_qss(theme, "accent_files"))
        self.count_lbl.setStyleSheet(
            f"font-size: 11px; color: {theme['text_secondary']}; "
            f"background: {theme['pill_bg']}; border-radius: 10px; padding: 2px 8px;"
        )
        self._update_filter_pills()
        self._update_pin_button_ui()
        if getattr(self, "_initialized", False):
            self._render_items()

    def set_items(self, folders, files):
        if self._defer_item_update(self.set_items, folders, files):
            return
        self._folders = list(folders)
        self._files = list(files)
        self.count_lbl.setText(f"{len(self._folders)} 文件夹 · {len(self._files)} 文件")
        self._update_filter_pills()
        self._render_items()

    def _clear_layout(self, layout):
        while layout.count():
            child = layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _sort_list(self, items, group_key):
        mode = self.config_manager.get("files_sort", "name")
        if mode == "custom":
            ranks = {key: index for index, key in enumerate(self.config_manager.get_group_order(group_key))}
            return sorted(
                items,
                key=lambda x: (
                    not x.is_pinned,
                    ranks.get(x.item_id, 100000),
                    x.name.lower(),
                ),
            )
        if mode == "size":
            return sorted(items, key=lambda x: (not x.is_pinned, -x.size, -x.item_count, x.name.lower()))
        if mode == "mtime":
            return sorted(items, key=lambda x: (not x.is_pinned, -x.mtime, x.name.lower()))
        return sorted(items, key=lambda x: (not x.is_pinned, x.name.lower()))

    def _render_items(self):
        self._clear_layout(self.body_layout)
        click_mode = self.config_manager.get("click_mode", "single")
        icon_size = self.config_manager.get("icon_size", 42)
        spacing = self.config_manager.get("item_spacing", 6)
        flt = self.config_manager.get("files_filter", "all")

        show_folders = flt in ("all", "folders")
        show_files = flt in ("all", "files")
        folders = self._sort_list(self._folders, "__folders__") if show_folders else []
        files = self._sort_list(self._files, "__files__") if show_files else []
        self._visible_items = []

        if self._search_text:
            self._visible_items = ranked_matches(
                folders + files, self._search_text,
                lambda item: (item.name, item.badge) if item.kind == "file" else (item.name,),
            )
            card = CategoryCard(
                "__search__", "搜索结果", self.theme["accent_files"], len(self._visible_items),
                self.theme, collapsed=False, accept_drops=True, spacing=spacing, parent=self.scroll_content,
            )
            card.urls_dropped.connect(lambda paths, _cid: self._on_external_urls_dropped(paths))
            card.item_dropped.connect(lambda path, _cid: self._on_cross_bar_item_dropped(path))
            for item in self._visible_items:
                card.add_tile(self._make_tile(item, click_mode, icon_size, "__search__", None))
            if not self._visible_items:
                hint = QLabel("没有匹配的文件或文件夹", card)
                card.flow.addWidget(hint)
            self.body_layout.addWidget(card)
            self.body_layout.addStretch(1)
            return

        if show_folders:
            self._visible_items.extend(folders)
            folder_card = CategoryCard(
                "__folders__",
                "桌面文件夹",
                self.theme["accent_files"],
                len(folders),
                self.theme,
                collapsed=self.config_manager.is_category_collapsed("__folders__"),
                accept_drops=True,
                spacing=spacing,
                parent=self.scroll_content,
            )
            folder_card.collapse_toggled.connect(self._on_section_collapse)
            folder_card.urls_dropped.connect(lambda paths, _cid: self._on_external_urls_dropped(paths))
            folder_card.item_dropped.connect(lambda path, _cid: self._on_cross_bar_item_dropped(path))
            if folders:
                for item in folders:
                    folder_card.add_tile(
                        self._make_tile(item, click_mode, icon_size, "__folders__", folders)
                    )
            else:
                hint = QLabel("没有匹配的桌面文件夹（可拖拽文件夹到这里）", folder_card)
                hint.setStyleSheet(f"color: {self.theme['text_secondary']}; font-size: 12px; padding: 12px;")
                folder_card.flow.addWidget(hint)
            self.body_layout.addWidget(folder_card)

        if show_files:
            self._visible_items.extend(files)
            file_card = CategoryCard(
                "__files__",
                "桌面文件与安装包",
                "#34D399",
                len(files),
                self.theme,
                collapsed=self.config_manager.is_category_collapsed("__files__"),
                accept_drops=True,
                spacing=spacing,
                parent=self.scroll_content,
            )
            file_card.collapse_toggled.connect(self._on_section_collapse)
            file_card.urls_dropped.connect(lambda paths, _cid: self._on_external_urls_dropped(paths))
            file_card.item_dropped.connect(lambda path, _cid: self._on_cross_bar_item_dropped(path))
            if files:
                for item in files:
                    file_card.add_tile(
                        self._make_tile(item, click_mode, icon_size, "__files__", files)
                    )
            else:
                hint = QLabel("桌面暂无散落文件 — 保持得很整洁 ✨（可拖拽文件到此处收纳）", file_card)
                hint.setStyleSheet(f"color: {self.theme['text_secondary']}; font-size: 12px; padding: 12px;")
                file_card.flow.addWidget(hint)
            self.body_layout.addWidget(file_card)

        self.body_layout.addStretch(1)

    def _on_section_collapse(self, cid):
        self.config_manager.toggle_category_collapsed(cid)
        self._render_items()

    def _make_tile(self, item, click_mode, icon_size, group_key, group_items):
        tile = ItemTileWidget(
            item,
            self.theme,
            click_mode=click_mode,
            icon_size=icon_size,
            bar_key="files_bar",
            group_key=group_key,
            allow_drag=True,
            parent=self.scroll_content,
        )
        tile.clicked.connect(self._open_item)
        tile.double_clicked.connect(self._open_item)
        tile.context_requested.connect(self._open_context)
        if group_items is None:
            tile.setAcceptDrops(False)
        else:
            ordered_paths = [i.reference for i in group_items]
            tile.reordered.connect(
                lambda src, dst, gk, seq=ordered_paths: self._on_tile_reordered(gk, src, dst, seq)
            )
        return tile

    def _on_tile_reordered(self, group_key, src_path, dst_path, ordered_paths):
        self.config_manager.set("files_sort", "custom", persist=False)
        self._update_sort_button()
        self.config_manager.reorder_item(group_key, src_path, dst_path, ordered_paths)
        self.refresh_requested.emit()

    def _on_external_urls_dropped(self, paths):
        changed = False
        for p in paths:
            if self.config_manager.add_custom_item(p, bar="files"):
                changed = True
        if changed:
            self.surface.decoration.pulse()
            self.refresh_requested.emit()

    def _on_cross_bar_item_dropped(self, item_path):
        self.config_manager.set_bar_override(item_path, "files")
        self.refresh_requested.emit()

    def _open_item(self, item, record=True):
        if item.invalid:
            QMessageBox.information(self, "路径失效", "请右键选择「重新绑定路径...」。")
            return
        ok, err = launch_item(item.path)
        if ok and record:
            self.config_manager.record_launch(item.path)
        elif not ok and err:
            QMessageBox.warning(self, "打开失败", f"无法打开 {item.name}：\n{err}")

    def _open_context(self, item, global_pos):
        self._context_open = True
        try:
            menu = QMenu(self)
            act_open = menu.addAction("📂 打开" if item.kind == "folder" else "📄 打开文件")
            act_loc = menu.addAction("🔍 在资源管理器中定位")
            act_rebind = menu.addAction("重新绑定路径...")

            act_vscode = None
            act_term = None
            if item.kind == "folder" and not item.invalid:
                if find_vscode_exe():
                    act_vscode = menu.addAction("💻 在 VS Code 中打开")
                act_term = menu.addAction("⌨ 在终端中打开")

            menu.addSeparator()
            pin_label = "取消置顶" if item.is_pinned else "⭐ 置顶到前面"
            act_pin = menu.addAction(pin_label)

            act_to_apps = menu.addAction("🚀 移入「应用收纳栏」")
            act_hide = menu.addAction("🙈 从收纳栏移除（不删除原文件）")
            menu.addSeparator()
            act_prop = menu.addAction("ℹ 属性")
            if item.invalid:
                for action in (act_open, act_loc, act_prop):
                    action.setEnabled(False)

            chosen = menu.exec(global_pos)
            if not chosen:
                return
            if chosen == act_open:
                self._open_item(item)
            elif chosen == act_loc:
                open_in_explorer(item.path)
            elif chosen == act_rebind:
                self._rebind_item(item)
            elif act_vscode and chosen == act_vscode:
                if open_folder_in_vscode(item.target_path or item.path):
                    self.config_manager.record_launch(item.path)
            elif act_term and chosen == act_term:
                open_folder_in_terminal(item.target_path or item.path)
                self.config_manager.record_launch(item.path)
            elif chosen == act_pin:
                self.config_manager.toggle_pin(item.reference, item.kind)
                self.refresh_requested.emit()
            elif chosen == act_to_apps:
                self.config_manager.set_bar_override(item.reference, "apps", item.kind)
                self.refresh_requested.emit()
            elif chosen == act_hide:
                self.config_manager.remove_item_from_dock(item.reference)
                self.refresh_requested.emit()
            elif chosen == act_prop:
                open_properties(item.path)
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()

    def _pick_and_add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "添加外部文件到本栏（不移动原文件）", "", "所有文件 (*.*)"
        )
        if paths:
            self._on_external_urls_dropped(paths)

    def _pick_and_add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "添加外部文件夹到本栏（不移动原文件夹）")
        if folder:
            self._on_external_urls_dropped([folder])

    def apply_workspace_filter(self, files_filter):
        if files_filter in ("all", "folders", "files"):
            self.config_manager.set("files_filter", files_filter)
            self._update_filter_pills()
            self._render_items()

    def _open_quick_menu(self):
        self._context_open = True
        try:
            menu = QMenu(self)
            act_add_folder = menu.addAction("📁 添加外部文件夹到本栏...")
            act_add_file = menu.addAction("📄 添加外部文件到本栏...")

            theme_menu = menu.addMenu("🎨 切换外观主题")
            cur_theme = self.theme["id"]
            theme_actions = {}
            for tid, tdata in self.config_manager.theme_registry.items():
                prefix = "✓ " if tid == cur_theme else "   "
                act = theme_menu.addAction(prefix + tdata["name"])
                theme_actions[act] = tid

            decor = self.config_manager.get("gemini_decor_mode", "minimal") != "off"
            act_decor = menu.addAction(("✓ " if decor else "") + "Gemini 角色装饰")

            locked = self.is_locked()
            act_lock = menu.addAction(("✓ " if locked else "") + "🔒 锁定本栏位置与尺寸")

            auto_hide = not self.is_pinned_visible()
            act_autohide = menu.addAction(("✓ " if auto_hide else "") + "🧲 靠边自动隐藏（仅本栏）")

            act_refresh = menu.addAction("↻ 立即刷新本栏")
            act_reset = menu.addAction("📐 重置本栏位置")
            menu.addSeparator()
            act_settings = menu.addAction("⚙ 更多设置（透明度/图标大小/间距）...")

            chosen = menu.exec(self.menu_btn.mapToGlobal(self.menu_btn.rect().bottomLeft()))
            if not chosen:
                return
            if chosen == act_add_folder:
                self._pick_and_add_folder()
            elif chosen == act_add_file:
                self._pick_and_add_files()
            elif chosen in theme_actions:
                self.theme_changed.emit(theme_actions[chosen])
            elif chosen == act_decor:
                self.hakimi_decor_toggled.emit(not decor)
            elif chosen == act_lock:
                self.config_manager.update_bar_state("files_bar", {"locked": not locked})
                self.surface.set_locked(not locked)
            elif chosen == act_autohide:
                self._toggle_pin_visible()
            elif chosen == act_refresh:
                self.refresh_requested.emit()
            elif chosen == act_reset:
                self.reset_self_requested.emit()
            elif chosen == act_settings:
                self.settings_requested.emit()
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()
