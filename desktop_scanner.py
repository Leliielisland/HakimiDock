import os
import stat as stat_mode
from dataclasses import dataclass

from classifier import (
    classify_app,
    classify_file_badge,
    is_installer_exe,
)
from config_manager import norm_path
from win_utils import format_size, get_desktop_dirs, get_start_menu_dirs, resolve_shortcut, shortcut_com_session


APP_EXTS = {".lnk", ".url", ".appref-ms"}
RUNNABLE_SCRIPT_OR_EXE = {".exe", ".bat", ".cmd", ".ps1", ".msc"}
IGNORED_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}


@dataclass
class DesktopItem:
    path: str
    norm_path: str
    name: str
    raw_name: str
    kind: str                  # "app" | "folder" | "file"
    category_id: str           # category id for apps, or "folder"/"file"
    badge: str                 # secondary label (size, item count, etc.)
    sub_group: str             # file group or "shortcut"
    target_path: str
    description: str
    size: int
    mtime: float
    is_public: bool
    is_pinned: bool
    item_count: int = 0
    is_custom: bool = False
    item_id: str = ""
    invalid: bool = False
    match_candidates: tuple = ()

    @property
    def reference(self):
        return self.item_id or self.path


def _count_folder_items(folder_path):
    count = 0
    try:
        with os.scandir(folder_path) as it:
            for entry in it:
                if entry.name.lower() in IGNORED_FILES:
                    continue
                count += 1
                if count >= 999:
                    break
    except Exception:
        return 0
    return count


def _build_item_from_path(
    full_path,
    is_dir,
    mtime,
    size,
    is_public,
    is_custom,
    record,
    category_ids,
):
    raw_name = os.path.basename(full_path)
    np = norm_path(full_path)
    forced_bar = record.get("bar")
    is_pinned = record.get("pinned", False)

    def category_for(name, target, description=""):
        category = record.get("category") or classify_app(name, target, description)
        return category if category in category_ids else "other_apps"

    if is_dir:
        cnt = _count_folder_items(full_path)
        badge = f"{cnt} 项" if cnt > 0 else "空文件夹"
        if forced_bar == "apps":
            cat_id = category_for(raw_name, full_path)
            return DesktopItem(
                path=full_path,
                norm_path=np,
                name=raw_name,
                raw_name=raw_name,
                kind="app",
                category_id=cat_id,
                badge=badge,
                sub_group="folder_app",
                target_path=full_path,
                description=full_path,
                size=0,
                mtime=mtime,
                is_public=is_public,
                is_pinned=is_pinned,
                item_count=cnt,
                is_custom=is_custom,
            )
        return DesktopItem(
            path=full_path,
            norm_path=np,
            name=raw_name,
            raw_name=raw_name,
            kind="folder",
            category_id="folder",
            badge=badge,
            sub_group="folder",
            target_path=full_path,
            description=full_path,
            size=0,
            mtime=mtime,
            is_public=is_public,
            is_pinned=is_pinned,
            item_count=cnt,
            is_custom=is_custom,
        )

    ext = os.path.splitext(raw_name)[1].lower()
    target_path = full_path
    desc = ""

    if ext == ".lnk":
        target_path, _args, desc = resolve_shortcut(full_path)
        display_name = os.path.splitext(raw_name)[0]
        if target_path and os.path.isdir(target_path) and forced_bar != "apps":
            cnt = _count_folder_items(target_path)
            badge = f"快捷 · {cnt} 项" if cnt > 0 else "快捷文件夹"
            return DesktopItem(
                path=full_path,
                norm_path=np,
                name=display_name,
                raw_name=raw_name,
                kind="folder",
                category_id="folder",
                badge=badge,
                sub_group="folder_shortcut",
                target_path=target_path,
                description=target_path,
                size=0,
                mtime=mtime,
                is_public=is_public,
                is_pinned=is_pinned,
                item_count=cnt,
                is_custom=is_custom,
            )

        target_ext = os.path.splitext(target_path)[1].lower() if target_path else ""
        if (
            target_path
            and os.path.isfile(target_path)
            and target_ext
            and target_ext not in RUNNABLE_SCRIPT_OR_EXE
            and forced_bar != "apps"
        ):
            fg, fg_label = classify_file_badge(target_path)
            return DesktopItem(
                path=full_path,
                norm_path=np,
                name=display_name,
                raw_name=raw_name,
                kind="file",
                category_id="file",
                badge=f"快捷 · {fg_label}",
                sub_group=fg,
                target_path=target_path,
                description=target_path,
                size=size,
                mtime=mtime,
                is_public=is_public,
                is_pinned=is_pinned,
                is_custom=is_custom,
            )

        if forced_bar == "files":
            fg, fg_label = classify_file_badge(raw_name)
            return DesktopItem(
                path=full_path,
                norm_path=np,
                name=display_name,
                raw_name=raw_name,
                kind="file",
                category_id="file",
                badge=fg_label,
                sub_group=fg,
                target_path=target_path or full_path,
                description=desc or target_path or full_path,
                size=size,
                mtime=mtime,
                is_public=is_public,
                is_pinned=is_pinned,
                is_custom=is_custom,
            )

        cat_id = category_for(display_name, target_path, desc)
        return DesktopItem(
            path=full_path,
            norm_path=np,
            name=display_name,
            raw_name=raw_name,
            kind="app",
            category_id=cat_id,
            badge="",
            sub_group="shortcut",
            target_path=target_path or full_path,
            description=desc or target_path or full_path,
            size=size,
            mtime=mtime,
            is_public=is_public,
            is_pinned=is_pinned,
            is_custom=is_custom,
        )

    if ext in {".url", ".appref-ms"} and forced_bar != "files":
        display_name = os.path.splitext(raw_name)[0]
        cat_id = category_for(display_name, full_path)
        return DesktopItem(
            path=full_path,
            norm_path=np,
            name=display_name,
            raw_name=raw_name,
            kind="app",
            category_id=cat_id,
            badge="",
            sub_group="web_app",
            target_path=full_path,
            description=full_path,
            size=size,
            mtime=mtime,
            is_public=is_public,
            is_pinned=is_pinned,
            is_custom=is_custom,
        )

    if ext == ".exe":
        installer = is_installer_exe(raw_name)
        if (installer and forced_bar != "apps") or forced_bar == "files":
            fg, fg_label = classify_file_badge(raw_name)
            return DesktopItem(
                path=full_path,
                norm_path=np,
                name=raw_name,
                raw_name=raw_name,
                kind="file",
                category_id="file",
                badge=f"{fg_label} · {format_size(size)}",
                sub_group=fg,
                target_path=full_path,
                description=full_path,
                size=size,
                mtime=mtime,
                is_public=is_public,
                is_pinned=is_pinned,
                is_custom=is_custom,
            )
        display_name = os.path.splitext(raw_name)[0]
        cat_id = category_for(display_name, full_path)
        return DesktopItem(
            path=full_path,
            norm_path=np,
            name=display_name,
            raw_name=raw_name,
            kind="app",
            category_id=cat_id,
            badge="",
            sub_group="exe",
            target_path=full_path,
            description=full_path,
            size=size,
            mtime=mtime,
            is_public=is_public,
            is_pinned=is_pinned,
            is_custom=is_custom,
        )

    if forced_bar == "apps":
        cat_id = category_for(raw_name, full_path)
        return DesktopItem(
            path=full_path,
            norm_path=np,
            name=raw_name,
            raw_name=raw_name,
            kind="app",
            category_id=cat_id,
            badge="",
            sub_group="file_app",
            target_path=full_path,
            description=full_path,
            size=size,
            mtime=mtime,
            is_public=is_public,
            is_pinned=is_pinned,
            is_custom=is_custom,
        )

    fg, fg_label = classify_file_badge(raw_name)
    return DesktopItem(
        path=full_path,
        norm_path=np,
        name=raw_name,
        raw_name=raw_name,
        kind="file",
        category_id="file",
        badge=f"{fg_label} · {format_size(size)}",
        sub_group=fg,
        target_path=full_path,
        description=full_path,
        size=size,
        mtime=mtime,
        is_public=is_public,
        is_pinned=is_pinned,
        is_custom=is_custom,
    )


def _apply_custom_sort(items, group_key_fn, orders):
    ranks = {key: {item_id: index for index, item_id in enumerate(order)} for key, order in orders.items()}

    def sort_key(item):
        pos = ranks.get(group_key_fn(item), {}).get(item.item_id, 100000)
        return not item.is_pinned, pos, item.name.casefold()

    items.sort(key=sort_key)


def _usable_path(path):
    if not path or not os.path.exists(path):
        return False
    if path.lower().endswith(".lnk"):
        target, _, _ = resolve_shortcut(path)
        # Shell links for virtual/advertised targets can have no filesystem target.
        if target and os.path.isabs(target) and not os.path.exists(target):
            return False
    return True


def _find_bindings(records, existing, desktop_entries, cancelled):
    unresolved = {key: item for key, item in records.items() if key not in existing}
    if not unresolved or cancelled():
        return {}, {}
    taken = set(existing.values())
    desktop = [entry.path for entry, _ in desktop_entries]
    candidates = {norm_path(path): path for path in desktop}
    if any(item["kind"] == "app" for item in unresolved.values()):
        for root in get_start_menu_dirs():
            for directory, _, files in os.walk(root):
                if cancelled():
                    return {}, {}
                for name in files:
                    if os.path.splitext(name)[1].lower() in APP_EXTS:
                        path = os.path.join(directory, name)
                        candidates.setdefault(norm_path(path), path)

    desktop_paths = {norm_path(path) for path in desktop}
    by_name = {}
    by_app_name = {}
    for key, path in candidates.items():
        name = os.path.basename(path).casefold()
        stem, extension = os.path.splitext(name)
        by_name.setdefault(name, []).append(key)
        if extension in APP_EXTS or extension in RUNNABLE_SCRIPT_OR_EXE:
            by_app_name.setdefault(stem, []).append(key)

    proposed = {}
    choices = {}
    for item_id, item in unresolved.items():
        if cancelled():
            return {}, {}
        name = item["name"].casefold()
        kind = item["kind"]
        exact = by_name.get(name, [])
        fallback = by_app_name.get(os.path.splitext(name)[0], []) if kind == "app" else []
        for matches in (exact, fallback):
            viable = []
            for key in matches:
                if key in taken or (kind != "app" and key not in desktop_paths):
                    continue
                path = candidates[key]
                is_folder = os.path.isdir(path)
                if kind == "folder" and path.lower().endswith(".lnk"):
                    target, _, _ = resolve_shortcut(path)
                    is_folder = bool(target) and os.path.isdir(target)
                if (kind == "folder") != is_folder or not _usable_path(path):
                    continue
                viable.append(path)
            if viable:
                choices[item_id] = tuple(sorted(viable, key=str.casefold))
                if len(viable) == 1:
                    proposed[item_id] = viable[0]
                break  # Leave ambiguous matches for an explicit user choice.
    # A single candidate may match two previously independent items. Bind neither.
    counts = {}
    for path in proposed.values():
        key = norm_path(path)
        counts[key] = counts.get(key, 0) + 1
    automatic = {item_id: path for item_id, path in proposed.items() if counts[norm_path(path)] == 1}
    assigned = {norm_path(path): item_id for item_id, path in automatic.items()}
    return automatic, {
        item_id: tuple(path for path in paths if assigned.get(norm_path(path), item_id) == item_id)
        for item_id, paths in choices.items()
    }


def _missing_item(item_id, record, path, candidates):
    kind = record["kind"]
    if record["bar"] == "apps":
        kind = "app"
    elif record["bar"] == "files" and kind == "app":
        kind = "file"
    raw = record["name"]
    name = os.path.splitext(raw)[0] if os.path.splitext(raw)[1].lower() in APP_EXTS else raw
    return DesktopItem(
        path=path, norm_path=norm_path(path) if path else "", name=name, raw_name=raw, kind=kind,
        category_id=(record["category"] or "other_apps") if kind == "app" else kind, badge="路径失效",
        sub_group="missing", target_path="", description="", size=0, mtime=0.0, is_public=False,
        is_pinned=record["pinned"], is_custom=record["custom"], item_id=item_id, invalid=True,
        match_candidates=candidates,
    )


def scan_desktop(config, *, binding_updates=None, recovery_items=None, cancelled=lambda: False):
    """Scan a detached preferences snapshot. Return proposals without mutating it."""
    snapshot = config.scan_snapshot() if hasattr(config, "scan_snapshot") else config
    with shortcut_com_session():
        return _scan_desktop(snapshot, binding_updates, recovery_items, cancelled)


def _scan_desktop(snapshot, binding_updates, recovery_items, cancelled):
    user_desktop, public_desktop = get_desktop_dirs()
    roots = {norm_path(user_desktop): (user_desktop, False)}
    roots.setdefault(norm_path(public_desktop), (public_desktop, True))
    entries = []
    for root, is_public in roots.values():
        try:
            with os.scandir(root) as directory:
                for entry in directory:
                    if cancelled():
                        return None
                    if entry.name.casefold() not in IGNORED_FILES:
                        entries.append((entry, is_public))
        except OSError:
            continue

    records = snapshot["items"]
    raw_bindings = snapshot["bindings"]
    bound = {}
    seen_bindings = set()
    for key, path in raw_bindings.items():
        if cancelled():
            return None
        normalized = norm_path(path)
        if normalized not in seen_bindings and _usable_path(path):
            bound[key] = normalized
            seen_bindings.add(normalized)

    proposals, choices = _find_bindings(records, bound, entries, cancelled)
    if cancelled():
        return None
    if binding_updates is not None:
        binding_updates.update(proposals)
    effective = {key: raw_bindings[key] for key in bound}
    effective.update(proposals)
    path_ids = {norm_path(path): key for key, path in effective.items()}
    old_paths = {norm_path(path): key for key, path in raw_bindings.items()}
    replaced_shortcuts = set(snapshot.get("replaced_shortcuts", ()))
    category_ids = {entry["id"] for entry in snapshot["categories"]}
    groups = {"app": [], "folder": [], "file": []}
    seen_paths = set()
    seen_ids = set()

    def add_path(path, is_public=False, entry=None):
        normalized = norm_path(path)
        if normalized in seen_paths:
            return
        seen_paths.add(normalized)
        item_id = path_ids.get(normalized, "")
        if not item_id and normalized in old_paths:
            # Represent the tracked invalid path exactly once via its portable entry.
            return
        record = records.get(item_id, {})
        if record.get("hidden"):
            return
        try:
            stat = entry.stat() if entry is not None else os.stat(path)
        except OSError:
            return
        item = _build_item_from_path(path, stat_mode.S_ISDIR(stat.st_mode), stat.st_mtime, stat.st_size,
                                     is_public, record.get("custom", False), record, category_ids)
        item.item_id = item_id
        target = item.target_path
        if path.lower().endswith(".lnk") and target != path and os.path.isabs(target) and not os.path.exists(target):
            if not item_id and normalized in replaced_shortcuts:
                return
            item.invalid = True
            item.badge = "路径失效"
            if recovery_items is not None:
                recovery_items.append(item)
        groups[item.kind].append(item)
        if item_id:
            seen_ids.add(item_id)

    for entry, is_public in entries:
        if cancelled():
            return None
        add_path(entry.path, is_public, entry)
    for key, record in records.items():
        if cancelled():
            return None
        if key in seen_ids:
            continue
        if key in effective and not record["hidden"]:
            add_path(effective[key])
        if key in seen_ids or (record["hidden"] and key in effective):
            continue
        path = effective.get(key, raw_bindings.get(key, ""))
        item = _missing_item(key, record, path, choices.get(key, ()))
        if recovery_items is not None:
            recovery_items.append(item)
        if not record["hidden"]:
            groups[item.kind].append(item)

    orders = snapshot["item_orders"]
    _apply_custom_sort(groups["app"], lambda x: x.category_id, orders)
    _apply_custom_sort(groups["folder"], lambda _: "__folders__", orders)
    _apply_custom_sort(groups["file"], lambda _: "__files__", orders)
    return groups["app"], groups["folder"], groups["file"]


def compute_scan_signature(apps, folders, files, config_manager):
    """Lightweight fingerprint to avoid unnecessary UI rebuilds during background polls."""
    app_sig = tuple(
        (a.item_id, a.norm_path, a.name, a.category_id, a.is_pinned, a.badge, a.mtime, a.target_path, a.invalid)
        for a in apps
    )
    folder_sig = tuple(
        (f.item_id, f.norm_path, f.name, f.item_count, f.is_pinned, f.badge, f.mtime, f.target_path, f.invalid)
        for f in folders
    )
    file_sig = tuple(
        (f.item_id, f.norm_path, f.name, f.size, f.is_pinned, f.badge, f.mtime, f.target_path, f.invalid)
        for f in files
    )
    cfg_sig = (
        config_manager.get("icon_size", 42),
        config_manager.get("item_spacing", 6),
        config_manager.get("click_mode", "single"),
        tuple((c["id"], c["name"], c.get("order", 0)) for c in config_manager.get_categories()),
        tuple(sorted((k, tuple(v)) for k, v in config_manager.get("item_orders", {}).items())),
    )
    return hash((app_sig, folder_sig, file_sig, cfg_sig))
