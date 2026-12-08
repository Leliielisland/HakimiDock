import json
import re
from pathlib import Path


THEMES = {
    "dark_glass": {
        "id": "dark_glass",
        "name": "深色流光 (Win11 Fluent)",
        "starry": False,
        "bg_top": (28, 33, 46, 226),
        "bg_bottom": (18, 22, 33, 234),
        "mica_tint": (96, 205, 255, 16),
        "border": (255, 255, 255, 34),
        "border_highlight": (255, 255, 255, 76),
        "card_bg": (255, 255, 255, 12),
        "card_border": (255, 255, 255, 22),
        "tile_hover": (255, 255, 255, 26),
        "tile_hover_border": (96, 205, 255, 95),
        "text_primary": "#F3F6FA",
        "text_secondary": "#9CA8BA",
        "text_muted": "#6B788D",
        "accent_app": "#60CDFF",
        "accent_files": "#FBBF24",
        "active_text": "#0B1120",
        "pill_bg": "rgba(255, 255, 255, 0.07)",
        "pill_hover": "rgba(255, 255, 255, 0.14)",
        "input_bg": "rgba(255, 255, 255, 0.06)",
        "input_border": "rgba(255, 255, 255, 0.14)",
        "scroll_handle": "rgba(255, 255, 255, 0.20)",
        "scroll_hover": "rgba(255, 255, 255, 0.36)",
        "menu_bg": "#1B202C",
        "menu_border": "rgba(255, 255, 255, 0.15)",
        "menu_hover": "rgba(96, 205, 255, 0.22)",
        "shadow_alpha": 120,
    },
    "light_glass": {
        "id": "light_glass",
        "name": "浅色云母 (Win11 Fluent)",
        "starry": False,
        "bg_top": (249, 251, 254, 236),
        "bg_bottom": (238, 243, 249, 240),
        "mica_tint": (0, 103, 192, 12),
        "border": (15, 23, 42, 24),
        "border_highlight": (255, 255, 255, 230),
        "card_bg": (255, 255, 255, 168),
        "card_border": (15, 23, 42, 18),
        "tile_hover": (0, 103, 192, 24),
        "tile_hover_border": (0, 103, 192, 90),
        "text_primary": "#111827",
        "text_secondary": "#4B5563",
        "text_muted": "#6B7280",
        "accent_app": "#0067C0",
        "accent_files": "#D97706",
        "active_text": "#FFFFFF",
        "pill_bg": "rgba(15, 23, 42, 0.06)",
        "pill_hover": "rgba(15, 23, 42, 0.11)",
        "input_bg": "rgba(255, 255, 255, 0.80)",
        "input_border": "rgba(15, 23, 42, 0.12)",
        "scroll_handle": "rgba(15, 23, 42, 0.18)",
        "scroll_hover": "rgba(15, 23, 42, 0.34)",
        "menu_bg": "#F9FAFB",
        "menu_border": "rgba(15, 23, 42, 0.14)",
        "menu_hover": "rgba(0, 103, 192, 0.12)",
        "shadow_alpha": 72,
    },
    "hakimi_starry": {
        "id": "hakimi_starry",
        "name": "哈基米星空 · 蓝紫星光",
        "starry": True,
        "bg_top": (27, 30, 69, 232),
        "bg_bottom": (13, 15, 42, 240),
        "mica_tint": (139, 156, 255, 32),
        "border": (146, 159, 240, 62),
        "border_highlight": (195, 201, 255, 112),
        "card_bg": (197, 203, 255, 13),
        "card_border": (166, 176, 249, 37),
        "tile_hover": (150, 166, 255, 36),
        "tile_hover_border": (202, 174, 251, 108),
        "text_primary": "#F5F4FF",
        "text_secondary": "#CACDF6",
        "text_muted": "#A3A7D8",
        "accent_app": "#A3B5FF",
        "accent_files": "#CCB1FA",
        "active_text": "#0B1120",
        "pill_bg": "rgba(151, 165, 255, 0.14)",
        "pill_hover": "rgba(164, 177, 255, 0.25)",
        "input_bg": "rgba(185, 194, 255, 0.09)",
        "input_border": "rgba(160, 173, 248, 0.29)",
        "scroll_handle": "rgba(180, 190, 251, 0.29)",
        "scroll_hover": "rgba(202, 174, 251, 0.48)",
        "menu_bg": "#1A1D40",
        "menu_border": "rgba(160, 173, 248, 0.29)",
        "menu_hover": "rgba(155, 169, 250, 0.26)",
        "shadow_alpha": 135,
    },
}

THEME_ALIASES = {
    "aurora_mint": "hakimi_starry",
}


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_RGBA_COLOR = re.compile(
    r"rgba\(\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*\)"
)


class ThemeRegistry:
    """Load one JSON object per file with id, optional name/base and palette fields.

    Base is a built-in theme ID and defaults to dark_glass. Qt painter colors
    accept four integer RGBA channels. QSS colors accept #RRGGBB or rgba() with
    RGB channels from 0 to 255 and alpha from 0 to 1.
    """

    def __init__(self, directory=None):
        self._themes = {key: dict(theme) for key, theme in THEMES.items()}
        if directory is not None:
            for path in sorted(Path(directory).glob("*.json")):
                try:
                    self.load_json(path)
                except (OSError, ValueError, RecursionError):
                    continue

    def items(self):
        return self._themes.items()

    def get(self, theme_id):
        if not isinstance(theme_id, str):
            theme_id = "dark_glass"
        resolved = THEME_ALIASES.get(theme_id, theme_id)
        return self._themes.get(resolved, self._themes["dark_glass"])

    def load_json(self, path):
        with open(path, encoding="utf-8-sig") as stream:
            fields = json.load(stream)
        theme_id = fields.get("id") if isinstance(fields, dict) else None
        if not isinstance(theme_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", theme_id):
            raise ValueError("Theme id must use letters, digits, underscores or hyphens")
        if theme_id in self._themes or theme_id in THEME_ALIASES:
            raise ValueError(f"Theme id already exists: {theme_id}")
        base = fields.get("base")
        base = base if isinstance(base, str) else "dark_glass"
        palette = dict(THEMES.get(base, THEMES["dark_glass"]))
        for key, fallback in palette.items():
            if key not in ("id", "name"):
                palette[key] = self._validated_field(fields.get(key), fallback)
        name = fields.get("name")
        name = name.strip() if isinstance(name, str) else ""
        palette.update(id=theme_id, name=name or theme_id)
        self._themes[theme_id] = palette
        return palette

    @staticmethod
    def _validated_field(value, fallback):
        if isinstance(fallback, tuple):
            if isinstance(value, list) and len(value) == 4 and all(type(c) is int and 0 <= c <= 255 for c in value):
                return tuple(value)
        elif isinstance(fallback, bool):
            if isinstance(value, bool):
                return value
        elif isinstance(fallback, int):
            if type(value) is int and 0 <= value <= 255:
                return value
        elif isinstance(value, str):
            if _HEX_COLOR.fullmatch(value):
                return value
            if fallback.startswith("rgba"):
                rgba = _RGBA_COLOR.fullmatch(value)
                if rgba and all(int(c) <= 255 for c in rgba.groups()[:3]) and float(rgba[4]) <= 1:
                    return value
        return fallback


_BUILTIN_REGISTRY = ThemeRegistry()


def get_theme(theme_id):
    return _BUILTIN_REGISTRY.get(theme_id)


def build_shared_qss(theme, accent_key="accent_app"):
    accent = theme[accent_key]
    active_fg = theme["active_text"]
    return f"""
    QWidget {{
        font-family: "Microsoft YaHei UI", "Segoe UI Variable", "Segoe UI", sans-serif;
        color: {theme['text_primary']};
    }}
    QLineEdit#SearchInput {{
        background: {theme['input_bg']};
        border: 1px solid {theme['input_border']};
        border-radius: 14px;
        padding: 4px 12px;
        font-size: 12px;
        color: {theme['text_primary']};
        selection-background-color: {accent};
    }}
    QLineEdit#SearchInput:focus {{
        border: 1.5px solid {accent};
    }}
    QPushButton#HeaderPill {{
        background: {theme['pill_bg']};
        border: 1px solid rgba(255, 255, 255, 0.05);
        border-radius: 13px;
        padding: 4px 10px;
        font-size: 12px;
        color: {theme['text_primary']};
    }}
    QPushButton#HeaderPill:hover {{
        background: {theme['pill_hover']};
    }}
    QPushButton#HeaderPill[active="true"] {{
        background: {accent};
        color: {active_fg};
        font-weight: 600;
    }}
    QPushButton#IconBtn {{
        background: {theme['pill_bg']};
        border: none;
        border-radius: 13px;
        font-size: 13px;
        color: {theme['text_primary']};
        min-width: 26px;
        max-width: 26px;
        min-height: 26px;
        max-height: 26px;
    }}
    QPushButton#IconBtn:hover {{
        background: {theme['pill_hover']};
    }}
    QPushButton#TabPill {{
        background: {theme['pill_bg']};
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 4px 11px;
        font-size: 12px;
        color: {theme['text_secondary']};
    }}
    QPushButton#TabPill:hover {{
        background: {theme['pill_hover']};
        color: {theme['text_primary']};
    }}
    QPushButton#TabPill[active="true"] {{
        background: {accent};
        color: {active_fg};
        font-weight: 600;
    }}
    QScrollArea {{
        background: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 4px 1px 4px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {theme['scroll_handle']};
        border-radius: 3px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {theme['scroll_hover']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        height: 0px;
        background: transparent;
    }}
    QMenu {{
        background-color: {theme['menu_bg']};
        border: 1px solid {theme['menu_border']};
        border-radius: 10px;
        padding: 6px;
        color: {theme['text_primary']};
        font-size: 12px;
    }}
    QMenu::item {{
        padding: 6px 18px 6px 12px;
        border-radius: 6px;
    }}
    QMenu::item:selected {{
        background-color: {theme['menu_hover']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {theme['menu_border']};
        margin: 4px 8px;
    }}
    """
