from PySide6.QtCore import QEvent, QDateTime, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from fuzzy_search import ranked_matches
from gemini_decor import GeminiBadge
from themes import build_shared_qss
from ui_widgets import BaseGlassBar, CategoryCard, FlowLayout, ItemTileWidget
from win_utils import (
    are_desktop_icons_visible,
    launch_item,
    open_in_explorer,
    open_properties,
    toggle_desktop_icons,
)

RECENT_FILTER = "__recent__"


class AppBadgeIcon(GeminiBadge):
    """Minimalist 2x2 rounded grid icon painted with theme accent."""

    def __init__(self, color_hex="#38BDF8", parent=None):
        super().__init__(color_hex, "smile", parent)

    def draw_symbol(self, p):
        c = QColor(self.color_hex)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(2, 2, 8, 8, 2.5, 2.5)
        p.drawRoundedRect(12, 12, 8, 8, 2.5, 2.5)
        c2 = QColor(self.color_hex)
        c2.setAlpha(150)
        p.setBrush(c2)
        p.drawRoundedRect(12, 2, 8, 8, 2.5, 2.5)
        p.drawRoundedRect(2, 12, 8, 8, 2.5, 2.5)


class AppOrganizerBar(BaseGlassBar):
    """Primary floating glass bar for categorized desktop applications."""

    refresh_requested = Signal()
    theme_changed = Signal(str)
    settings_requested = Signal()
    reset_self_requested = Signal()
    show_files_bar_requested = Signal()
    workspace_changed = Signal(str)
    hakimi_decor_toggled = Signal(bool)

    def __init__(self, config_manager, theme, parent=None):
        super().__init__("app_bar", config_manager, theme, accent_key="accent_app", parent=parent)
        self._apps = []
        self._filtered_apps = []
        self._workspace_recent = self.config_manager.get_active_workspace().get("recent_apps", False)
        self._active_cat_filter = RECENT_FILTER if self._workspace_recent else "all"
        self._search_text = ""
        self._recent_refresh = QTimer(self)
        self._recent_refresh.setSingleShot(True)
        self._recent_refresh.timeout.connect(self._render_items)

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

        self.badge_icon = AppBadgeIcon(self.theme["accent_app"], header)
        self.surface.decoration.attach_badge(self.badge_icon)
        self.title_lbl = QLabel("应用收纳栏", header)
        self.title_lbl.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")

        self.count_lbl = QLabel("0", header)
        self.count_lbl.setStyleSheet(
            f"font-size: 11px; color: {self.theme['text_secondary']}; "
            f"background: {self.theme['pill_bg']}; border-radius: 10px; padding: 2px 8px;"
        )

        self.search_input = QLineEdit(header)
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("搜索应用 (Enter启动)...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedWidth(185)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self._launch_first_match)
        self.search_input.installEventFilter(self)

        self.view_btn = QPushButton(header)
        self.view_btn.setObjectName("HeaderPill")
        self.view_btn.setCursor(Qt.PointingHandCursor)
        self.view_btn.setToolTip("切换「分组卡片视图」或「标签页紧凑视图」")
        self.view_btn.clicked.connect(self._toggle_view_mode)

        self.files_jump_btn = QPushButton("📁 文件栏", header)
        self.files_jump_btn.setObjectName("HeaderPill")
        self.files_jump_btn.setCursor(Qt.PointingHandCursor)
        self.files_jump_btn.setToolTip("唤醒/展开独立的文件夹与文件收纳栏")
        self.files_jump_btn.clicked.connect(self.show_files_bar_requested.emit)

        self.ws_btn = QPushButton(header)
        self.ws_btn.setObjectName("HeaderPill")
        self.ws_btn.setCursor(Qt.PointingHandCursor)
        self.ws_btn.setToolTip("切换工作空间预设（全部 / 开发 / 学习 / 娱乐）")
        self.ws_btn.clicked.connect(self._open_workspace_menu)

        self.pin_btn = QPushButton("📌", header)
        self.pin_btn.setObjectName("IconBtn")
        self.pin_btn.setCursor(Qt.PointingHandCursor)
        self.pin_btn.clicked.connect(self._toggle_pin_visible)

        self.menu_btn = QPushButton("⚙", header)
        self.menu_btn.setObjectName("IconBtn")
        self.menu_btn.setCursor(Qt.PointingHandCursor)
        self.menu_btn.setToolTip("外观、添加应用、桌面图标与布局选项")
        self.menu_btn.clicked.connect(self._open_quick_menu)

        self.collapse_btn = QPushButton("—", header)
        self.collapse_btn.setObjectName("IconBtn")
        self.collapse_btn.setCursor(Qt.PointingHandCursor)
        self.collapse_btn.setToolTip("收起 / 展开收纳栏")
        self.collapse_btn.clicked.connect(self.toggle_collapsed)

        hbox.addWidget(self.badge_icon)
        hbox.addWidget(self.title_lbl)
        hbox.addWidget(self.count_lbl)
        hbox.addStretch(1)
        hbox.addWidget(self.search_input)
        hbox.addWidget(self.ws_btn)
        hbox.addWidget(self.view_btn)
        hbox.addWidget(self.files_jump_btn)
        hbox.addWidget(self.pin_btn)
        hbox.addWidget(self.menu_btn)
        hbox.addWidget(self.collapse_btn)
        self.surface_layout.addWidget(header)

        self.pills_bar = QWidget(self.surface)
        self.pills_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.pills_layout = FlowLayout(self.pills_bar, margin=0, h_spacing=6, v_spacing=6)
        self.surface_layout.addWidget(self.pills_bar)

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

        self._update_view_button_text()
        self._update_pin_button_ui()
        self.update_workspace_button()

    def eventFilter(self, obj, event):
        if obj is self.search_input and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key_Escape:
            self.search_input.clear()
            return True
        return super().eventFilter(obj, event)

    def _launch_first_match(self):
        if self._filtered_apps:
            self._launch_app(self._filtered_apps[0], record=False)

    def _update_view_button_text(self):
        mode = self.config_manager.get("app_view_mode", "grouped")
        self.view_btn.setText("分组" if mode == "grouped" else "标签")

    def update_workspace_button(self):
        ws = self.config_manager.get_active_workspace()
        self.ws_btn.setText(f"{ws.get('icon', '🌐')} {ws.get('name', '全部')} ▾")
        is_filtered = bool(ws.get("app_categories"))
        self.ws_btn.setProperty("active", is_filtered)
        self.ws_btn.style().unpolish(self.ws_btn)
        self.ws_btn.style().polish(self.ws_btn)

    def _open_workspace_menu(self):
        self._context_open = True
        try:
            menu = QMenu(self)
            active_id = self.config_manager.get_active_workspace().get("id", "all")
            ws_actions = {}
            for ws in self.config_manager.get_workspaces():
                prefix = "✓ " if ws["id"] == active_id else "   "
                act = menu.addAction(f"{prefix}{ws.get('icon', '✨')} {ws['name']}")
                ws_actions[act] = ws["id"]
            menu.addSeparator()
            act_save_ws = menu.addAction("➕ 保存当前筛选为新工作空间...")
            chosen = menu.exec(self.ws_btn.mapToGlobal(self.ws_btn.rect().bottomLeft()))
            if not chosen:
                return
            if chosen in ws_actions:
                self.workspace_changed.emit(ws_actions[chosen])
            elif chosen == act_save_ws:
                name, ok = QInputDialog.getText(self, "新建工作空间预设", "输入工作空间名称：")
                if ok and name.strip():
                    recent = self._active_cat_filter == RECENT_FILTER
                    if recent:
                        cats = self.config_manager.get_active_workspace()["app_categories"]
                    else:
                        cats = [] if self._active_cat_filter == "all" else [self._active_cat_filter]
                    new_ws = self.config_manager.add_workspace(
                        name.strip(), "✨", cats, self.config_manager.get("files_filter", "all"),
                        recent_apps=recent,
                    )
                    self.workspace_changed.emit(new_ws["id"])
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()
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

    def _toggle_view_mode(self):
        cur = self.config_manager.get("app_view_mode", "grouped")
        nxt = "tabs" if cur == "grouped" else "grouped"
        self.config_manager.set("app_view_mode", nxt)
        self._update_view_button_text()
        self._render_items()

    def _on_search_changed(self, text):
        self._search_text = text.strip()
        self._render_items()

    def _allowed_ws_categories(self):
        ws = self.config_manager.get_active_workspace()
        cats = ws.get("app_categories") or []
        return set(cats) if cats else None

    def set_workspace_updated(self):
        self.update_workspace_button()
        allowed = self._allowed_ws_categories()
        recent = self.config_manager.get_active_workspace().get("recent_apps", False)
        if recent:
            self._active_cat_filter = RECENT_FILTER
        elif self._workspace_recent and self._active_cat_filter == RECENT_FILTER:
            self._active_cat_filter = "all"
        self._workspace_recent = recent
        if (
            allowed is not None
            and self._active_cat_filter not in ("all", RECENT_FILTER)
            and self._active_cat_filter not in allowed
        ):
            self._active_cat_filter = "all"
        self._render_pills()
        self._render_items()

    def _on_collapse_state_changed(self, collapsed):
        self.search_input.setVisible(not collapsed)
        self.ws_btn.setVisible(not collapsed)
        self.view_btn.setVisible(not collapsed)
        self.files_jump_btn.setVisible(not collapsed)
        self.pin_btn.setVisible(not collapsed)
        self.menu_btn.setVisible(not collapsed)
        self.pills_bar.setVisible(not collapsed)
        self.scroll.setVisible(not collapsed)
        self.collapse_btn.setText("▾" if collapsed else "—")

    def apply_theme(self, theme):
        super().apply_theme(theme)
        self.badge_icon.set_color(theme["accent_app"])
        self.setStyleSheet(build_shared_qss(theme, "accent_app"))
        self.count_lbl.setStyleSheet(
            f"font-size: 11px; color: {theme['text_secondary']}; "
            f"background: {theme['pill_bg']}; border-radius: 10px; padding: 2px 8px;"
        )
        self._update_pin_button_ui()
        if getattr(self, "_initialized", False):
            self._render_pills()
            self._render_items()

    def set_apps(self, apps):
        if self._defer_item_update(self.set_apps, apps):
            return
        self._apps = list(apps)
        self.count_lbl.setText(f"{len(self._apps)} 个应用")
        self._render_pills()
        self._render_items()

    def _clear_layout(self, layout):
        while layout.count():
            child = layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_pills(self):
        self._clear_layout(self.pills_layout)
        cats = self.config_manager.get_categories()
        allowed = self._allowed_ws_categories()

        visible_apps = [a for a in self._apps if allowed is None or a.category_id in allowed]
        counts = {}
        for a in visible_apps:
            counts[a.category_id] = counts.get(a.category_id, 0) + 1

        all_btn = QPushButton(f"全部 ({len(visible_apps)})", self.pills_bar)
        all_btn.setObjectName("TabPill")
        all_btn.setProperty("active", self._active_cat_filter == "all")
        all_btn.setCursor(Qt.PointingHandCursor)
        all_btn.adjustSize()
        all_btn.clicked.connect(lambda: self._select_cat_filter("all"))
        self.pills_layout.addWidget(all_btn)

        recent_btn = QPushButton("最近使用", self.pills_bar)
        recent_btn.setObjectName("TabPill")
        recent_btn.setProperty("active", self._active_cat_filter == RECENT_FILTER)
        recent_btn.setCursor(Qt.PointingHandCursor)
        recent_btn.setToolTip("显示当前工作空间内从收纳栏点击启动过的应用")
        recent_btn.clicked.connect(lambda: self._select_cat_filter(RECENT_FILTER))
        self.pills_layout.addWidget(recent_btn)

        for cat in cats:
            if allowed is not None and cat["id"] not in allowed:
                continue
            cnt = counts.get(cat["id"], 0)
            if cnt == 0 and not cat["id"].startswith("custom_"):
                continue
            btn = QPushButton(f"{cat['name']} ({cnt})", self.pills_bar)
            btn.setObjectName("TabPill")
            btn.setProperty("active", self._active_cat_filter == cat["id"])
            btn.setCursor(Qt.PointingHandCursor)
            btn.adjustSize()
            cid = cat["id"]
            btn.clicked.connect(lambda _=False, c_id=cid: self._select_cat_filter(c_id))
            self.pills_layout.addWidget(btn)

        add_btn = QPushButton("+ 分类", self.pills_bar)
        add_btn.setObjectName("TabPill")
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.setToolTip("新建自定义应用分类")
        add_btn.adjustSize()
        add_btn.clicked.connect(self._prompt_new_category)
        self.pills_layout.addWidget(add_btn)

    def _select_cat_filter(self, cid):
        self._active_cat_filter = cid
        self._render_pills()
        self._render_items()

    def _render_items(self):
        self._recent_refresh.stop()
        self._clear_layout(self.body_layout)
        click_mode = self.config_manager.get("click_mode", "single")
        view_mode = self.config_manager.get("app_view_mode", "grouped")
        icon_size = self.config_manager.get("icon_size", 42)
        spacing = self.config_manager.get("item_spacing", 6)

        allowed = self._allowed_ws_categories()
        recent = self._active_cat_filter == RECENT_FILTER
        usage = {}
        filtered = self._apps
        if allowed is not None and (recent or not self._search_text):
            filtered = [a for a in filtered if a.category_id in allowed]
        if recent:
            usage = {
                a.reference: entry for a in filtered
                if a.path and (entry := self.config_manager.get_recent_usage(a.path))
            }
            filtered = sorted(
                (a for a in filtered if a.reference in usage),
                key=lambda a: (usage[a.reference]["last_used"], usage[a.reference]["count"]),
                reverse=True,
            )
        elif self._active_cat_filter != "all":
            filtered = [a for a in filtered if a.category_id == self._active_cat_filter]
        if self._search_text:
            filtered = ranked_matches(filtered, self._search_text, lambda a: (a.name, a.target_path))

        self._filtered_apps = list(filtered)

        if not filtered:
            message = "没有匹配的应用 ✨（可拖拽程序到此处添加）"
            if recent:
                message = "没有匹配的最近使用记录" if self._search_text else "从收纳栏点击启动应用后，记录会显示在这里。"
            empty = QLabel(message, self.scroll_content)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet(
                f"color: {self.theme['text_secondary']}; font-size: 13px; padding: 48px;"
            )
            self.body_layout.addWidget(empty)
            self.body_layout.addStretch(1)
            return

        if view_mode == "tabs" or self._active_cat_filter != "all" or self._search_text:
            cat_title = "搜索结果" if self._search_text else "应用列表"
            cat_color = self.theme["accent_app"]
            if recent:
                cat_title = "最近使用"
            elif self._active_cat_filter != "all" and not self._search_text:
                for c in self.config_manager.get_categories():
                    if c["id"] == self._active_cat_filter:
                        cat_title = c["name"]
                        cat_color = c["color"]
                        break
            card = CategoryCard(
                self._active_cat_filter,
                cat_title,
                cat_color,
                len(filtered),
                self.theme,
                collapsed=False,
                accept_drops=True,
                spacing=spacing,
                parent=self.scroll_content,
                item_drop_source="files_bar",
            )
            card.urls_dropped.connect(self._on_urls_dropped_to_category)
            card.item_dropped.connect(lambda path, _cid: self._on_cross_bar_item_dropped(path))
            order = None if recent or self._search_text else filtered
            for item in filtered:
                tile = self._make_tile(item, click_mode, icon_size, item.category_id, order)
                if recent:
                    entry = usage[item.reference]
                    used = QDateTime.fromMSecsSinceEpoch(int(entry["last_used"] * 1000))
                    tile.setToolTip(f"{tile.toolTip()}\n启动 {entry['count']} 次 · 上次 {used.toString('yyyy-MM-dd HH:mm')}")
                card.add_tile(tile)
            self.body_layout.addWidget(card)
            self.body_layout.addStretch(1)
            return

        pinned_items = [a for a in filtered if a.is_pinned]
        if pinned_items:
            ranks = {key: index for index, key in enumerate(self.config_manager.get_group_order("__pinned__"))}
            pinned_items.sort(key=lambda item: ranks.get(item.reference, len(ranks)))
            pin_card = CategoryCard(
                "__pinned__",
                "常用置顶",
                "#FBBF24",
                len(pinned_items),
                self.theme,
                collapsed=self.config_manager.is_category_collapsed("__pinned__"),
                accept_drops=False,
                spacing=spacing,
                parent=self.scroll_content,
            )
            pin_card.collapse_toggled.connect(self._on_category_collapse_toggled)
            for item in pinned_items:
                pin_card.add_tile(
                    self._make_tile(item, click_mode, icon_size, "__pinned__", pinned_items)
                )
            self.body_layout.addWidget(pin_card)

        cats = self.config_manager.get_categories()
        grouped = {}
        for item in filtered:
            grouped.setdefault(item.category_id, []).append(item)

        for cat in cats:
            cid = cat["id"]
            items = grouped.get(cid, [])
            if not items and not cid.startswith("custom_"):
                continue
            card = CategoryCard(
                cid,
                cat["name"],
                cat.get("color", "#38BDF8"),
                len(items),
                self.theme,
                collapsed=self.config_manager.is_category_collapsed(cid),
                accept_drops=True,
                spacing=spacing,
                parent=self.scroll_content,
            )
            card.collapse_toggled.connect(self._on_category_collapse_toggled)
            card.item_dropped.connect(self._on_item_dropped_to_category)
            card.urls_dropped.connect(self._on_urls_dropped_to_category)
            card.header_context.connect(self._on_category_header_context)
            for item in items:
                card.add_tile(self._make_tile(item, click_mode, icon_size, cid, items))
            self.body_layout.addWidget(card)

        self.body_layout.addStretch(1)

    def _make_tile(self, item, click_mode, icon_size, group_key, group_items):
        tile = ItemTileWidget(
            item,
            self.theme,
            click_mode=click_mode,
            icon_size=icon_size,
            bar_key="app_bar",
            group_key=group_key,
            allow_drag=True,
            parent=self.scroll_content,
        )
        tile.clicked.connect(self._launch_app)
        tile.double_clicked.connect(self._launch_app)
        tile.context_requested.connect(self._open_item_context)
        if group_items is None:
            tile.setAcceptDrops(False)
        else:
            ordered_paths = [i.reference for i in group_items]
            tile.reordered.connect(
                lambda src, dst, gk, seq=ordered_paths: self._on_tile_reordered(gk, src, dst, seq)
            )
        return tile

    def _on_tile_reordered(self, group_key, src_path, dst_path, ordered_paths):
        self.config_manager.reorder_item(group_key, src_path, dst_path, ordered_paths)
        self.refresh_requested.emit()

    def _on_external_urls_dropped(self, paths):
        cat_id = self._active_cat_filter if self._active_cat_filter not in ("all", RECENT_FILTER) else None
        changed = False
        for p in paths:
            if self.config_manager.add_custom_item(p, bar="apps", category_id=cat_id):
                changed = True
        if changed:
            self.surface.decoration.pulse()
            self.refresh_requested.emit()

    def _on_urls_dropped_to_category(self, paths, target_cid):
        cid = target_cid if target_cid not in ("all", "__pinned__", RECENT_FILTER) else None
        changed = False
        for p in paths:
            if self.config_manager.add_custom_item(p, bar="apps", category_id=cid):
                changed = True
        if changed:
            self.surface.decoration.pulse()
            self.refresh_requested.emit()

    def _on_cross_bar_item_dropped(self, item_path):
        self.config_manager.set_bar_override(item_path, "apps")
        if self._active_cat_filter not in ("all", "__pinned__", RECENT_FILTER):
            self.config_manager.set_item_category(item_path, self._active_cat_filter)
        self.refresh_requested.emit()

    def _launch_app(self, item, as_admin=False, record=True):
        if item.invalid:
            QMessageBox.information(self, "路径失效", "请右键选择「重新绑定路径...」。")
            return
        ok, err = launch_item(item.path, as_admin=as_admin)
        if ok and record:
            self.config_manager.record_launch(item.path)
            if self._active_cat_filter == RECENT_FILTER:
                # Rebuild after the launching tile has finished handling the mouse event.
                self._recent_refresh.start(0)
        elif not ok and err:
            QMessageBox.warning(self, "启动失败", f"无法打开 {item.name}：\n{err}")

    def _on_category_collapse_toggled(self, cid):
        self.config_manager.toggle_category_collapsed(cid)
        self._render_items()

    def _on_item_dropped_to_category(self, item_path, target_cid):
        if target_cid in ("__pinned__", "all"):
            return
        self.config_manager.set_bar_override(item_path, "apps")
        self.config_manager.set_item_category(item_path, target_cid)
        self.refresh_requested.emit()

    def _open_item_context(self, item, global_pos):
        self._context_open = True
        try:
            menu = QMenu(self)
            act_open = menu.addAction("🚀 打开应用")
            act_admin = menu.addAction("🛡 以管理员身份运行")
            act_loc = menu.addAction("📂 打开文件所在位置")
            act_rebind = menu.addAction("重新绑定路径...")
            menu.addSeparator()

            pin_label = "取消置顶" if item.is_pinned else "⭐ 置顶到常用"
            act_pin = menu.addAction(pin_label)

            move_menu = menu.addMenu("📁 移动到分类")
            cat_actions = {}
            for c in self.config_manager.get_categories():
                a = move_menu.addAction(c["name"])
                if c["id"] == item.category_id:
                    a.setEnabled(False)
                cat_actions[a] = c["id"]

            act_to_files = menu.addAction("📦 移入「文件夹与文件栏」")
            menu.addSeparator()
            act_hide = menu.addAction("🙈 从收纳栏移除（不删除原文件）")
            act_prop = menu.addAction("ℹ 属性")
            if item.invalid:
                for action in (act_open, act_admin, act_loc, act_prop):
                    action.setEnabled(False)

            chosen = menu.exec(global_pos)
            if not chosen:
                return
            if chosen == act_open:
                self._launch_app(item, False)
            elif chosen == act_admin:
                self._launch_app(item, True)
            elif chosen == act_loc:
                target = item.target_path if item.target_path else item.path
                open_in_explorer(target)
            elif chosen == act_rebind:
                self._rebind_item(item)
            elif chosen == act_pin:
                self.config_manager.toggle_pin(item.reference, item.kind)
                self.refresh_requested.emit()
            elif chosen in cat_actions:
                self.config_manager.set_item_category(item.reference, cat_actions[chosen], item.kind)
                self.refresh_requested.emit()
            elif chosen == act_to_files:
                self.config_manager.set_bar_override(item.reference, "files", item.kind)
                self.refresh_requested.emit()
            elif chosen == act_hide:
                self.config_manager.remove_item_from_dock(item.reference)
                self.refresh_requested.emit()
            elif chosen == act_prop:
                open_properties(item.path)
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()

    def _on_category_header_context(self, cid, global_pos):
        if cid == "__pinned__":
            return
        self._context_open = True
        try:
            menu = QMenu(self)
            act_rename = menu.addAction("✏ 重命名分类")
            act_new = menu.addAction("➕ 新建分类")
            act_del = None
            if cid.startswith("custom_"):
                act_del = menu.addAction("🗑 删除此分类")

            chosen = menu.exec(global_pos)
            if chosen == act_rename:
                cur_name = ""
                for c in self.config_manager.get_categories():
                    if c["id"] == cid:
                        cur_name = c["name"]
                        break
                new_name, ok = QInputDialog.getText(self, "重命名分类", "分类名称：", text=cur_name)
                if ok and new_name.strip():
                    self.config_manager.rename_category(cid, new_name.strip())
                    self._render_pills()
                    self._render_items()
            elif chosen == act_new:
                self._prompt_new_category()
            elif act_del and chosen == act_del:
                self.config_manager.delete_category(cid)
                if self._active_cat_filter == cid:
                    self._active_cat_filter = "all"
                self.refresh_requested.emit()
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()

    def _prompt_new_category(self):
        name, ok = QInputDialog.getText(self, "新建分类", "输入新分类名称：")
        if ok and name.strip():
            self.config_manager.add_category(name.strip())
            self._render_pills()
            self._render_items()

    def _pick_and_add_app(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "添加应用到收纳栏（不移动原文件）", "", "可执行文件或快捷方式 (*.lnk *.exe *.url *.bat);;所有文件 (*.*)"
        )
        if paths:
            self._on_external_urls_dropped(paths)

    def _open_quick_menu(self):
        self._context_open = True
        try:
            menu = QMenu(self)

            act_add = menu.addAction("➕ 添加外部应用到收纳栏...")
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

            icons_visible = are_desktop_icons_visible()
            act_desk_icons = menu.addAction(
                "👁 显示系统桌面原生图标" if not icons_visible else "🧹 隐藏系统桌面原生图标"
            )

            act_refresh = menu.addAction("↻ 立即刷新桌面")
            act_reset = menu.addAction("📐 重置本栏位置")
            menu.addSeparator()
            act_settings = menu.addAction("⚙ 更多设置（透明度/图标大小/间距）...")

            chosen = menu.exec(self.menu_btn.mapToGlobal(self.menu_btn.rect().bottomLeft()))
            if not chosen:
                return
            if chosen == act_add:
                self._pick_and_add_app()
            elif chosen in theme_actions:
                self.theme_changed.emit(theme_actions[chosen])
            elif chosen == act_decor:
                self.hakimi_decor_toggled.emit(not decor)
            elif chosen == act_lock:
                self.config_manager.update_bar_state("app_bar", {"locked": not locked})
                self.surface.set_locked(not locked)
            elif chosen == act_autohide:
                self._toggle_pin_visible()
            elif chosen == act_desk_icons:
                toggle_desktop_icons()
            elif chosen == act_refresh:
                self.refresh_requested.emit()
            elif chosen == act_reset:
                self.reset_self_requested.emit()
            elif chosen == act_settings:
                self.settings_requested.emit()
        finally:
            self._context_open = False
            self._schedule_edge_hide_if_needed()
