import copy
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid

from themes import ThemeRegistry
from win_utils import get_desktop_dirs

BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
LEGACY_DATA_DIR = os.path.join(BASE_DIR, "data")
BAR_KEYS = ("app_bar", "files_bar")
DEVICE_FIELDS = {*BAR_KEYS, "scene_layouts", "recent_usage", "bindings", "replaced_shortcuts", "avatar_path"}
LAYOUT_NUMBERS = ("x", "y", "width", "height")
LAYOUT_FLAGS = ("collapsed", "auto_hide", "pinned_visible", "locked")
MAX_LAYOUT_COORDINATE = 1000000  # Leave headroom for Qt's QRect coordinate arithmetic.
LAST_UNIX_SECOND_OF_9999 = 253402300799

DEFAULT_CATEGORIES = [
    {"id": "dev_ai", "name": "开发与 AI", "color": "#38BDF8", "order": 0},
    {"id": "creative_office", "name": "创作与办公", "color": "#A78BFA", "order": 1},
    {"id": "games", "name": "游戏与娱乐", "color": "#FB7185", "order": 2},
    {"id": "media_social", "name": "影音与社交", "color": "#34D399", "order": 3},
    {"id": "network_system", "name": "浏览与工具", "color": "#FBBF24", "order": 4},
    {"id": "other_apps", "name": "其他应用", "color": "#94A3B8", "order": 5},
]

DEFAULT_WORKSPACES = [
    {"id": "all", "name": "全部模式", "icon": "🌐", "app_categories": [], "files_filter": "all"},
    {"id": "dev", "name": "开发模式", "icon": "💻", "app_categories": ["dev_ai", "network_system", "creative_office"], "files_filter": "folders"},
    {"id": "study", "name": "学习模式", "icon": "📚", "app_categories": ["creative_office", "dev_ai", "network_system"], "files_filter": "all"},
    {"id": "play", "name": "娱乐模式", "icon": "🎮", "app_categories": ["games", "media_social"], "files_filter": "all"},
]

DEFAULT_HOTKEYS = {
    "toggle_bars": "Ctrl+Alt+D",
    "toggle_app_bar": "Ctrl+Alt+A",
    "toggle_files_bar": "Ctrl+Alt+F",
    "workspace_all": "Ctrl+Alt+0",
    "workspace_dev": "Ctrl+Alt+1",
    "workspace_study": "Ctrl+Alt+2",
    "workspace_play": "Ctrl+Alt+3",
}

DEFAULT_CONFIG = {
    "schema_version": 7,
    "theme": "hakimi_starry",
    "gemini_decor_mode": "minimal",
    "avatar_hidden": False,
    "avatar_path": "",
    "click_mode": "single",          # "single" or "double"
    "window_level": "normal",        # "normal", "top", "bottom"
    "hide_on_maximized": False,
    "app_view_mode": "grouped",      # "grouped" or "tabs"
    "files_filter": "all",           # "all", "folders", "files"
    "files_sort": "name",            # "name", "size", "mtime"
    "dock_paired": False,            # kept False for strict bar independence
    "show_in_taskbar": False,        # always hidden from Windows taskbar
    "opacity": 0.94,                 # 0.45 .. 1.00
    "icon_size": 42,                 # 28 .. 72
    "item_spacing": 6,               # 2 .. 24
    "active_workspace": "all",
    "workspaces": copy.deepcopy(DEFAULT_WORKSPACES),
    "scene_layouts": {},             # workspace_id -> {bar_key: saved bar state}
    "recent_usage": {},              # normalized path -> {count, last_used} (Unix time)
    "hotkeys": copy.deepcopy(DEFAULT_HOTKEYS),
    "categories": copy.deepcopy(DEFAULT_CATEGORIES),
    "collapsed_categories": [],
    "items": {},                    # logical ID -> name, kind and user preferences
    "bindings": {},                 # logical ID -> absolute path on this device
    "replaced_shortcuts": [],       # original broken shortcuts replaced on this device
    "item_orders": {},               # group key -> logical IDs
    "app_bar": {
        "x": 44,
        "y": 46,
        "width": 1030,
        "height": 680,
        "collapsed": False,
        "auto_hide": False,
        "pinned_visible": True,
        "locked": False,
    },
    "files_bar": {
        "x": 1094,
        "y": 46,
        "width": 782,
        "height": 680,
        "collapsed": False,
        "auto_hide": False,
        "pinned_visible": True,
        "locked": False,
    },
}

_LOG = logging.getLogger("hakimi_dock.config")
_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}")


def resolve_data_dir():
    override = os.environ.get("HAKIMI_DOCK_DATA_DIR")
    if override:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(override)))
    return default_data_dir()


def default_data_dir():
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "HakimiDesktopDock")


def _is_absolute_path(path):
    return isinstance(path, str) and "\0" not in path and bool(os.path.splitdrive(path)[0]) and os.path.isabs(path)


def norm_path(path):
    return os.path.normcase(os.path.abspath(path))


def _item_kind(path, bar="", inspect_path=True):
    extension = os.path.splitext(path)[1].lower()
    if inspect_path and os.path.isdir(path):
        return "folder"
    if not extension and (not inspect_path or not os.path.isfile(path)):
        return "folder"
    if bar == "apps" or (bar != "files" and extension in (".lnk", ".url", ".appref-ms", ".exe")):
        return "app"
    return "file"


def _item_name(path):
    drive, tail = os.path.splitdrive(os.path.normpath(path))
    return os.path.basename(tail) or drive.strip("\\:").replace("\\", " ") or "根目录"


def _write_json(path, payload):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def _copy_atomic(source, target):
    shutil.copyfile(source, target + ".tmp")
    os.replace(target + ".tmp", target)


class ConfigManager:
    def __init__(self, path=None):
        self.data_dir = resolve_data_dir() if path is None else os.path.dirname(os.path.abspath(path))
        self.path = os.path.join(self.data_dir, "config.json") if path is None else os.path.abspath(path)
        self.backup_path = self.path + ".bak"
        self.backups_dir = os.path.join(self.data_dir, "backups")
        os.makedirs(self.data_dir, exist_ok=True)
        self.recovered_from_backup = False
        if path is None:
            self._copy_legacy_profile()
        self.theme_registry = ThemeRegistry(os.path.join(self.data_dir, "themes"))
        self.data, self.is_new, needs_save = self._load()
        self._index_bindings()
        if needs_save:
            self._save(self.data, backup_primary=not self.recovered_from_backup)

    def _copy_legacy_profile(self):
        source = os.path.join(LEGACY_DATA_DIR, "config.json")
        if (norm_path(source) == norm_path(self.path) or os.path.exists(self.path)
                or os.path.exists(self.backup_path) or not os.path.isfile(source)):
            return
        for subdir in ("themes", "backups"):
            old_dir = os.path.join(LEGACY_DATA_DIR, subdir)
            if os.path.isdir(old_dir):
                new_dir = os.path.join(self.data_dir, subdir)
                os.makedirs(new_dir, exist_ok=True)
                for name in os.listdir(old_dir):
                    old_file, new_file = os.path.join(old_dir, name), os.path.join(new_dir, name)
                    if name.lower().endswith(".json") and os.path.isfile(old_file) and not os.path.exists(new_file):
                        _copy_atomic(old_file, new_file)
        # Commit the new primary last. Its presence makes startup migration idempotent.
        _copy_atomic(source, self.path)
        if os.path.isfile(source + ".bak"):
            _copy_atomic(source + ".bak", self.backup_path)

    def _load(self):
        for path in (self.path, self.backup_path):
            try:
                loaded = self._read_json(path)
                cfg = self._decode(loaded)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError):
                _LOG.warning("Cannot read configuration %s", path, exc_info=True)
                if path == self.path:
                    try:
                        shutil.copyfile(path, f"{path}.corrupt.{time.time_ns()}")
                    except OSError:
                        _LOG.warning("Cannot preserve invalid configuration %s", path, exc_info=True)
                continue
            self.recovered_from_backup = path == self.backup_path
            needs_save = self.recovered_from_backup or loaded != self._encode(cfg)
            return cfg, False, needs_save
        return copy.deepcopy(DEFAULT_CONFIG), True, False

    @staticmethod
    def _read_json(path):
        with open(path, encoding="utf-8-sig") as stream:
            raw = json.load(stream)
        if not isinstance(raw, dict):
            raise ValueError("配置文件格式无效")
        return raw

    @staticmethod
    def _encode(cfg, portable_only=False):
        user = {key: cfg[key] for key in DEFAULT_CONFIG if key not in DEVICE_FIELDS and key != "schema_version"}
        result = {"schema_version": cfg["schema_version"], "user": user}
        if not portable_only:
            result["device"] = {key: cfg[key] for key in DEFAULT_CONFIG if key in DEVICE_FIELDS}
        return result

    def _decode(self, raw, portable_only=False):
        exported = raw.get("hakimi_dock_export") is True
        raw = raw.get("config", raw) if exported else raw
        if not isinstance(raw, dict):
            raise ValueError("配置内容无效")
        version = raw.get("schema_version", 1)
        if type(version) is int and version > DEFAULT_CONFIG["schema_version"]:
            raise RuntimeError("配置版本高于当前应用支持的版本")
        if portable_only:
            preferences = raw.get("user") if "user" in raw or "device" in raw else raw
            categories = preferences.get("categories") if isinstance(preferences, dict) else None
            category_ids = {
                category["id"] for category in categories
                if isinstance(category, dict)
                and isinstance(category.get("id"), str) and _ID.fullmatch(category["id"])
                and isinstance(category.get("name"), str) and category["name"].strip()
            } if isinstance(categories, list) else set()
            known_ids = {category["id"] for category in DEFAULT_CATEGORIES}
            legacy_keys = {"custom_items", "item_overrides", "bar_overrides", "item_orders"}
            if not category_ids or not (exported or category_ids & known_ids or legacy_keys & preferences.keys()):
                raise ValueError("不是有效的哈基米收纳栏配置文件")
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        if "user" in raw or "device" in raw:
            user, device = raw.get("user"), raw.get("device", {})
            if not isinstance(user, dict) or not isinstance(device, dict):
                raise ValueError("配置分域结构无效")
            cfg.update({key: user[key] for key in self._encode(cfg)["user"] if key in user})
            if not portable_only:
                cfg.update({key: device[key] for key in DEVICE_FIELDS if key in device})
        else:
            cfg.update({key: raw[key] for key in cfg if key in raw and key != "schema_version"
                        and (not portable_only or key not in DEVICE_FIELDS)})
            self._migrate_legacy_items(raw, cfg)
        preferences = raw.get("user", raw)
        if "gemini_decor_mode" not in preferences and preferences.get("hakimi_decor") is False:
            cfg["gemini_decor_mode"] = "off"
        if portable_only:
            # A legacy export may contain old path hints. Local bindings win for known IDs.
            hints = cfg["bindings"]
            for key in DEVICE_FIELDS:
                cfg[key] = copy.deepcopy(self.data[key])
            cfg["bindings"] = {**hints, **cfg["bindings"]}
        self._sanitize(cfg)
        return cfg

    @staticmethod
    def _migrate_legacy_items(raw, cfg):
        def mapping(key):
            value = raw.get(key)
            return value if isinstance(value, dict) else {}

        def sequence(key):
            value = raw.get(key)
            return value if isinstance(value, list) else []

        cfg.update(items={}, bindings={}, item_orders={})

        def register(path):
            if not _is_absolute_path(path):
                return None
            key = uuid.uuid5(uuid.NAMESPACE_URL, norm_path(path)).hex
            cfg["bindings"].setdefault(key, path)
            return key, cfg["items"].setdefault(key, {"name": _item_name(path)})

        for entry in sequence("custom_items"):
            if isinstance(entry, dict) and (registered := register(entry.get("path"))):
                registered[1].update(custom=True, bar=entry.get("bar"), category=entry.get("category_id"))
        for old_field, new_field in (("item_overrides", "category"), ("bar_overrides", "bar")):
            for path, value in mapping(old_field).items():
                if registered := register(path):
                    registered[1][new_field] = value
        for flag in ("pinned", "hidden"):
            for path in sequence(flag):
                if registered := register(path):
                    registered[1][flag] = True
        for group, paths in mapping("item_orders").items():
            if isinstance(paths, list):
                cfg["item_orders"][group] = [record[0] for path in paths if (record := register(path))]
        for key, item in cfg["items"].items():
            item["kind"] = _item_kind(cfg["bindings"][key], item.get("bar"), inspect_path=False)

    def _sanitize(self, cfg):
        cfg["schema_version"] = DEFAULT_CONFIG["schema_version"]
        cfg["show_in_taskbar"] = False
        cfg["dock_paired"] = False
        cfg["hide_on_maximized"] = cfg["hide_on_maximized"] is True
        for key, low, high, convert in (("opacity", 0.45, 1.0, float), ("icon_size", 28, 72, int),
                                        ("item_spacing", 2, 24, int)):
            try:
                cfg[key] = max(low, min(high, convert(cfg[key])))
            except (TypeError, ValueError, OverflowError):
                cfg[key] = DEFAULT_CONFIG[key]
        for key, choices in {
            "click_mode": ("single", "double"), "window_level": ("normal", "top", "bottom"),
            "app_view_mode": ("grouped", "tabs"), "files_filter": ("all", "folders", "files"),
            "files_sort": ("name", "custom", "size", "mtime"),
        }.items():
            if cfg[key] not in choices:
                cfg[key] = DEFAULT_CONFIG[key]
        if not isinstance(cfg["theme"], str):
            cfg["theme"] = DEFAULT_CONFIG["theme"]
        if cfg["gemini_decor_mode"] not in ("off", "minimal", "dynamic"):
            cfg["gemini_decor_mode"] = "minimal"
        cfg["avatar_hidden"] = cfg["avatar_hidden"] is True
        if not _is_absolute_path(cfg["avatar_path"]):
            cfg["avatar_path"] = ""
        self._sanitize_collections(cfg)
        ws_ids = {ws["id"] for ws in cfg["workspaces"]}
        usage = cfg.get("recent_usage")
        cfg["recent_usage"] = {
            path: {"count": entry["count"], "last_used": entry["last_used"]}
            for path, entry in usage.items()
            if path and isinstance(entry, dict)
            and type(entry.get("count")) is int and entry["count"] > 0
            and type(entry.get("last_used")) in (int, float)
            and 0 < entry["last_used"] <= LAST_UNIX_SECOND_OF_9999
        } if isinstance(usage, dict) else {}
        scenes = cfg.get("scene_layouts")
        cfg["scene_layouts"] = {
            wid: layout for wid, scene in scenes.items()
            if wid in ws_ids and (layout := self._validated_scene_layout(scene))
        } if isinstance(scenes, dict) else {}
        for bar_key in BAR_KEYS:
            fields = self._validated_scene_layout({bar_key: cfg[bar_key]}).get(bar_key, {})
            cfg[bar_key] = {**DEFAULT_CONFIG[bar_key], **fields}
            cfg[bar_key]["width"] = max(380, cfg[bar_key]["width"])
            cfg[bar_key]["height"] = max(280, cfg[bar_key]["height"])

    @staticmethod
    def _sanitize_collections(cfg):
        for field in ("categories", "workspaces"):
            valid = {}
            entries = cfg[field] if isinstance(cfg[field], list) else []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                key, name = entry.get("id"), entry.get("name")
                if not isinstance(key, str) or not _ID.fullmatch(key) or not isinstance(name, str) or not name.strip():
                    continue
                cleaned = {"id": key, "name": name}
                if field == "categories":
                    color, order = entry.get("color"), entry.get("order")
                    cleaned.update(color=color if isinstance(color, str) and re.fullmatch(r"#[\da-fA-F]{6}", color) else "#94A3B8",
                                   order=order if type(order) is int else len(valid))
                else:
                    cats = entry.get("app_categories")
                    cats = cats if isinstance(cats, list) else []
                    cleaned.update(app_categories=[c for c in cats if isinstance(c, str) and c != "__recent__"],
                                   icon=entry["icon"] if isinstance(entry.get("icon"), str) else "✨",
                                   files_filter=entry["files_filter"] if entry.get("files_filter") in ("all", "files", "folders") else "all")
                    if entry.get("recent_apps") is True or "__recent__" in cats:
                        cleaned["recent_apps"] = True
                valid.setdefault(key, cleaned)
            cfg[field] = list(valid.values()) or copy.deepcopy(DEFAULT_CONFIG[field])
        if not any(cat["id"] == "other_apps" for cat in cfg["categories"]):
            cfg["categories"].append(DEFAULT_CATEGORIES[-1].copy())
        if cfg["active_workspace"] not in [ws["id"] for ws in cfg["workspaces"]]:
            cfg["active_workspace"] = cfg["workspaces"][0]["id"]
        if not isinstance(cfg["hotkeys"], dict):
            cfg["hotkeys"] = DEFAULT_HOTKEYS.copy()
        cfg["hotkeys"] = {key: value for key, value in cfg["hotkeys"].items() if isinstance(value, str)}
        collapsed = cfg["collapsed_categories"]
        cfg["collapsed_categories"] = [key for key in collapsed if isinstance(key, str)] if isinstance(collapsed, list) else []

        clean_items = {}
        categories = {cat["id"] for cat in cfg["categories"]}
        for key, item in cfg["items"].items() if isinstance(cfg["items"], dict) else ():
            if not isinstance(key, str) or not _ID.fullmatch(key) or not isinstance(item, dict):
                continue
            name, kind = item.get("name"), item.get("kind")
            if not isinstance(name, str) or not name or any(c in name for c in "\\/:\0"):
                continue
            clean_items[key] = {
                "name": name, "kind": kind if kind in ("app", "folder", "file") else "file",
                "bar": item["bar"] if item.get("bar") in ("apps", "files") else "",
                "category": item["category"] if isinstance(item.get("category"), str) and item["category"] in categories else "",
                **{flag: item.get(flag) is True for flag in ("custom", "pinned", "hidden")},
            }
        cfg["items"] = clean_items
        bindings = cfg["bindings"]
        cfg["bindings"] = {key: path for key, path in bindings.items() if key in clean_items and _is_absolute_path(path)} if isinstance(bindings, dict) else {}
        replaced = cfg["replaced_shortcuts"]
        cfg["replaced_shortcuts"] = list(dict.fromkeys(
            norm_path(path) for path in replaced if _is_absolute_path(path)
        )) if isinstance(replaced, list) else []
        orders = cfg["item_orders"]
        cfg["item_orders"] = {
            key: list(dict.fromkeys(item for item in order if isinstance(item, str) and item in clean_items))
            for key, order in orders.items() if isinstance(order, list)
        } if isinstance(orders, dict) else {}

    def _save(self, data, backup_primary=True):
        self._sanitize(data)
        if os.path.exists(self.path) and backup_primary:
            try:
                self._read_json(self.path)
                _copy_atomic(self.path, self.backup_path)
            except (OSError, ValueError, RecursionError):
                _LOG.warning("Cannot back up configuration %s", self.path, exc_info=True)
        _write_json(self.path, self._encode(data))
        self.data = data
        self._index_bindings()

    def save(self):
        self._save(self.data)

    def _index_bindings(self):
        self._path_ids = {}
        for key, path in self.data["bindings"].items():
            self._path_ids.setdefault(norm_path(path), key)

    def scan_snapshot(self):
        return {key: copy.deepcopy(self.data[key]) for key in (
            "items", "bindings", "item_orders", "categories", "replaced_shortcuts",
        )}

    def _track_item(self, reference, kind=None):
        if reference in self.data["items"]:
            return reference
        path = os.path.abspath(reference)
        key = self._path_ids.get(norm_path(path))
        if key is None:
            key = uuid.uuid4().hex
            self.data["items"][key] = {"name": _item_name(path), "kind": kind or _item_kind(path)}
            self.data["bindings"][key] = path
            self._path_ids[norm_path(path)] = key
        return key

    def bind_item(self, reference, path, kind=None, *, replace_invalid=False):
        if not _is_absolute_path(path) or not os.path.exists(path):
            return False
        existing = self._path_ids.get(norm_path(path))
        old_key = reference if reference in self.data["items"] else self._path_ids.get(norm_path(reference))
        if existing is not None and existing != old_key:
            return False
        old_path = self.data["bindings"].get(old_key, "") if old_key else reference
        if replace_invalid and old_path and norm_path(old_path) == norm_path(path):
            return False
        data = copy.deepcopy(self.data)
        key = old_key or uuid.uuid4().hex
        if old_key is None:
            if not _is_absolute_path(reference):
                return False
            data["items"][key] = {"name": _item_name(reference), "kind": kind or _item_kind(reference)}
        data["items"][key]["custom"] = True
        data["bindings"][key] = os.path.abspath(path)
        if replace_invalid and old_path.lower().endswith(".lnk") and os.path.isfile(old_path):
            data["replaced_shortcuts"].append(norm_path(old_path))
        self._save(data)
        return True

    def apply_scan_bindings(self, bindings):
        if bindings:
            data = copy.deepcopy(self.data)
            data["bindings"].update(bindings)
            self._save(data)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, persist=True):
        self.data[key] = value
        if persist:
            self.save()

    def get_bar_state(self, bar_key):
        return self.data.setdefault(bar_key, {})

    def update_bar_state(self, bar_key, updates, persist=True):
        state = self.data.setdefault(bar_key, {})
        state.update(updates)
        if persist:
            self.save()

    def get_recent_usage(self, path):
        entry = self.data["recent_usage"].get(norm_path(path))
        return dict(entry) if entry else None

    def record_launch(self, path):
        records = self.data["recent_usage"]
        key = norm_path(path)
        previous = records.get(key, {})
        records[key] = {"count": previous.get("count", 0) + 1, "last_used": time.time()}
        self.save()

    @staticmethod
    def _validated_scene_layout(scene):
        result = {}
        if not isinstance(scene, dict):
            return result
        for bar_key in BAR_KEYS:
            state = scene.get(bar_key)
            if not isinstance(state, dict):
                continue
            fields = {
                key: state[key] for key in LAYOUT_NUMBERS
                if type(state.get(key)) is int and abs(state[key]) <= MAX_LAYOUT_COORDINATE
            }
            fields.update({key: state[key] for key in LAYOUT_FLAGS if type(state.get(key)) is bool})
            if fields:
                result[bar_key] = fields
        return result

    def get_scene_layout(self, workspace_id):
        return copy.deepcopy(self.data["scene_layouts"].get(workspace_id, {}))

    def set_scene_layout(self, workspace_id, scene):
        layout = self._validated_scene_layout(scene)
        if not layout or not any(ws["id"] == workspace_id for ws in self.get_workspaces()):
            return False
        self.data["scene_layouts"][workspace_id] = layout
        self.save()
        return True

    def get_categories(self):
        cats = list(self.data.get("categories", DEFAULT_CATEGORIES))
        cats.sort(key=lambda c: c.get("order", 999))
        return cats

    def add_category(self, name, color="#60A5FA"):
        cats = self.data.setdefault("categories", copy.deepcopy(DEFAULT_CATEGORIES))
        cid = "custom_" + str(abs(hash(name)) % 1000000)
        existing_ids = {c["id"] for c in cats}
        while cid in existing_ids:
            cid += "_1"
        new_cat = {
            "id": cid,
            "name": name.strip(),
            "color": color,
            "order": len(cats),
        }
        cats.append(new_cat)
        self.save()
        return new_cat

    def rename_category(self, cid, new_name):
        for c in self.data.get("categories", []):
            if c["id"] == cid:
                c["name"] = new_name.strip()
                self.save()
                return True
        return False

    def delete_category(self, cid):
        if cid == "other_apps":
            return False
        cats = self.data.get("categories", [])
        self.data["categories"] = [c for c in cats if c["id"] != cid]
        for item in self.data["items"].values():
            if item.get("category") == cid:
                item["category"] = "other_apps"
        self.save()
        return True

    def set_item_category(self, reference, category_id, kind=None):
        key = self._track_item(reference, kind)
        self.data["items"][key]["category"] = category_id
        self.save()

    def set_bar_override(self, reference, bar_name, kind=None):
        key = self._track_item(reference, kind)
        self.data["items"][key]["bar"] = bar_name
        self.save()

    def add_custom_item(self, path, bar="apps", category_id=None):
        """Register an external file/folder/app path into the dock without touching disk."""
        if not os.path.exists(path):
            return False
        key = self._track_item(path, _item_kind(path, bar))
        entry = self.data["items"][key]
        entry.update(bar=bar, custom=True, hidden=False)
        if category_id:
            entry["category"] = category_id
        self.save()
        return True

    def remove_item_from_dock(self, reference):
        """Remove an item from the dock safely. NEVER deletes or modifies original files."""
        key = self._track_item(reference)
        entry = self.data["items"][key]
        path = self.data["bindings"].get(key)
        # Only direct children of the two Windows desktop directories are rescanned.
        external_custom_item = entry.get("custom") and (
            not path or norm_path(os.path.dirname(path)) not in {
                norm_path(root) for root in get_desktop_dirs()
            }
        )
        if external_custom_item:
            del self.data["items"][key]
            self.data["bindings"].pop(key, None)
        else:
            entry.update(pinned=False, hidden=True, custom=False)
        for seq in self.data["item_orders"].values():
            if key in seq:
                seq.remove(key)
        self.save()

    def get_group_order(self, group_key):
        return list(self.data.get("item_orders", {}).get(group_key, []))

    def reorder_item(self, group_key, src_path, dst_path, ordered_paths):
        """Move src_path before dst_path inside group_key and persist order."""
        kind = {"__folders__": "folder", "__files__": "file"}.get(group_key, "app")
        source = self._track_item(src_path, kind)
        target = self._track_item(dst_path, kind)
        if source == target:
            return
        cur = self.get_group_order(group_key)
        cur = list(dict.fromkeys(cur + [self._track_item(path, kind) for path in ordered_paths] + [target]))
        if source in cur:
            cur.remove(source)
        cur.insert(cur.index(target), source)
        self.data["item_orders"][group_key] = cur
        self.save()

    def toggle_pin(self, reference, kind=None):
        key = self._track_item(reference, kind)
        item = self.data["items"][key]
        state = not item.get("pinned")
        item["pinned"] = state
        self.save()
        return state

    def is_pinned(self, reference):
        key = reference if reference in self.data["items"] else self._path_ids.get(norm_path(reference))
        return self.data["items"].get(key, {}).get("pinned", False)

    def hide_item(self, path):
        self.remove_item_from_dock(path)

    def unhide_all(self):
        for item in self.data["items"].values():
            item["hidden"] = False
        self.save()

    def is_category_collapsed(self, cid):
        return cid in self.data.get("collapsed_categories", [])

    def toggle_category_collapsed(self, cid):
        col = self.data.setdefault("collapsed_categories", [])
        if cid in col:
            col.remove(cid)
            res = False
        else:
            col.append(cid)
            res = True
        self.save()
        return res

    def reset_single_bar_position(self, bar_key, screen_rect, persist=True):
        w, h = screen_rect.width(), screen_rect.height()
        margin_x = max(24, int(w * 0.022))
        margin_y = max(30, int(h * 0.04))
        gap = 20
        usable_w = w - margin_x * 2 - gap
        app_w = max(560, int(usable_w * 0.57))
        files_w = max(420, usable_w - app_w)
        bar_h = min(740, max(480, int(h * 0.66)))

        if bar_key == "app_bar":
            self.update_bar_state(
                "app_bar",
                {
                    "x": screen_rect.x() + margin_x,
                    "y": screen_rect.y() + margin_y,
                    "width": app_w,
                    "height": bar_h,
                    "collapsed": False,
                    "pinned_visible": True,
                    "auto_hide": False,
                    "locked": False,
                },
                persist=persist,
            )
        else:
            self.update_bar_state(
                "files_bar",
                {
                    "x": screen_rect.x() + margin_x + app_w + gap,
                    "y": screen_rect.y() + margin_y,
                    "width": files_w,
                    "height": bar_h,
                    "collapsed": False,
                    "pinned_visible": True,
                    "auto_hide": False,
                    "locked": False,
                },
                persist=persist,
            )

    def reset_positions(self, screen_rect):
        self.reset_single_bar_position("app_bar", screen_rect, persist=False)
        self.reset_single_bar_position("files_bar", screen_rect, persist=False)
        self.save()

    # --- Workspace Presets (P3) ---

    def get_workspaces(self):
        return list(self.data.get("workspaces", DEFAULT_WORKSPACES))

    def get_active_workspace(self):
        wid = self.data.get("active_workspace", "all")
        for w in self.get_workspaces():
            if w.get("id") == wid:
                return w
        return self.get_workspaces()[0]

    def set_active_workspace(self, ws_id, persist=True):
        for w in self.get_workspaces():
            if w.get("id") == ws_id:
                self.data["active_workspace"] = ws_id
                if persist:
                    self.save()
                return w
        return None

    def add_workspace(self, name, icon="✨", app_categories=None, files_filter="all", *, recent_apps=False):
        wss = self.data.setdefault("workspaces", copy.deepcopy(DEFAULT_WORKSPACES))
        wid = "ws_" + str(abs(hash(name)) % 1000000)
        existing = {w["id"] for w in wss}
        while wid in existing:
            wid += "_1"
        new_ws = {
            "id": wid,
            "name": name.strip(),
            "icon": icon,
            "app_categories": list(app_categories or []),
            "files_filter": files_filter if files_filter in ("all", "folders", "files") else "all",
        }
        if recent_apps:
            new_ws["recent_apps"] = True
        wss.append(new_ws)
        self.save()
        return new_ws

    def delete_workspace(self, ws_id):
        if ws_id in ("all", "dev", "study", "play"):
            return False
        wss = self.data.get("workspaces", [])
        self.data["workspaces"] = [w for w in wss if w.get("id") != ws_id]
        if self.data.get("active_workspace") == ws_id:
            self.data["active_workspace"] = "all"
        self.save()
        return True

    # --- Export / Import / Snapshot Backups (P3) ---

    def export_config(self, target_path):
        if norm_path(target_path) in (norm_path(self.path), norm_path(self.backup_path)):
            raise ValueError("请选择与本机配置不同的导出路径")
        self._sanitize(self.data)
        payload = {
            **self._encode(self.data, portable_only=True),
            "hakimi_dock_export": True,
            "exported_at": int(time.time()),
        }
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
        _write_json(os.path.abspath(target_path), payload)

    def import_config(self, source_path):
        new_cfg = self._decode(self._read_json(source_path), portable_only=True)
        self.create_backup_snapshot("before_import")
        self._save(new_cfg)

    def create_backup_snapshot(self, label="manual"):
        os.makedirs(self.backups_dir, exist_ok=True)
        safe_label = "".join(c for c in label if c.isalnum() or c in ("_", "-")) or "snap"
        ts = time.strftime("%Y%m%d_%H%M%S")
        snap_path = os.path.join(self.backups_dir, f"config_{ts}_{safe_label}.json")
        # Avoid collision within the same second
        counter = 1
        while os.path.exists(snap_path):
            snap_path = os.path.join(self.backups_dir, f"config_{ts}_{safe_label}_{counter}.json")
            counter += 1
        _write_json(snap_path, self._encode(self.data))
        self._prune_backups(max_keep=20)
        return snap_path

    def _prune_backups(self, max_keep=20):
        snaps = self.list_backups()
        for old_path in snaps[max_keep:]:
            try:
                os.remove(old_path)
            except Exception:
                pass

    def list_backups(self):
        if not os.path.isdir(self.backups_dir):
            return []
        files = [
            os.path.join(self.backups_dir, fn)
            for fn in os.listdir(self.backups_dir)
            if fn.endswith(".json")
        ]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return files

    def restore_backup(self, backup_path):
        new_cfg = self._decode(self._read_json(backup_path))
        self.create_backup_snapshot("before_restore")
        self._save(new_cfg)
