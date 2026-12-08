import os
import re


APP_RULES = [
    (
        "dev_ai",
        [
            "antigravity", "visual studio", "vscode", "code.exe", "pycharm",
            "copilot", "docker", "deepseek", "orca", "gpu atlas", "cursor",
            "windsurf", "claude", "gemini", "terminal", "powershell", "cmd.exe",
            "git", "python", "conda", "jupyter", "postman", "intellij", "idea",
            "webstorm", "clion", "datagrip", "goland", "rider", "ollama",
            "lm studio", "android studio", "unity", "unreal", "godot", "wsl",
            "dbeaver", "navicat", "apifox", "charles", "fiddler", "wireshark",
        ],
    ),
    (
        "creative_office",
        [
            "blender", "剪映", "jianying", "wps", "ksolaunch", "word", "excel",
            "powerpoint", "office", "onenote", "photoshop", "illustrator",
            "premiere", "after effects", "lightroom", "figma", "obs", "notion",
            "obsidian", "typora", "xmind", "acrobat", "foxit", "draw.io",
            "canva", "visio", "autocad", "cad", "sketch", "davinci", "audition",
            "capcut", "zbrush", "maya", "cinema 4d", "c4d",
        ],
    ),
    (
        "games",
        [
            "steam", "鸣潮", "wuthering", "uu加速器", "uu_launcher", "plain craft",
            "pcl", "minecraft", "trainer", "修改器", "epic", "riot", "genshin",
            "原神", "star rail", "崩坏", "绝区零", "wegame", "xbox", "ea app",
            "ubisoft", "battle.net", "sekiro", "steamcommunity", "roblox",
            "league of legends", "valorant", "cs2", "dota", "apex", "overwatch",
        ],
    ),
    (
        "media_social",
        [
            "微信", "weixin", "wechat", "qq", "tim", "哔哩哔哩", "bilibili",
            "抖音", "douyin", "网易云", "cloudmusic", "小小桌宠", "桌宠",
            "bailongpet", "spotify", "potplayer", "vlc", "telegram", "discord",
            "爱奇艺", "腾讯视频", "优酷", "斗鱼", "虎牙", "小红书", "飞书",
            "feishu", "lark", "钉钉", "dingtalk", "slack", "zoom", "腾讯会议",
            "wemeet", "qq音乐", "qqmusic", "foobar", "mpv",
        ],
    ),
    (
        "network_system",
        [
            "chrome", "edge", "msedge", "firefox", "brave", "arc", "opera",
            "百度网盘", "baidunetdisk", "阿里云盘", "夸克", "onedrive", "dropbox",
            "vpn", "星连", "singlink", "clash", "v2ray", "nekoray", "shadowsocks",
            "火绒", "huorong", "hipsmain", "360", "defender", "nvidia", "amd",
            "legion", "logitech", "lghub", "razer", "corsair", "bandizip",
            "7-zip", "winrar", "everything", "snipaste", "utools", "powertoys",
            "watt toolkit", "ccleaner", "geek", "dism++", "rufus", "cpu-z",
            "gpu-z", "hwinfo", "aida64", "taskmgr",
        ],
    ),
]

INSTALLER_PATTERN = re.compile(
    r"(setup|install|uninst|anaconda3|miniconda|redist|vc_redist|updater?|x86_64\.exe|win64\.exe|win32\.exe)",
    re.IGNORECASE,
)

FILE_GROUP_MAP = {
    ".pdf": ("document", "文档"),
    ".doc": ("document", "文档"),
    ".docx": ("document", "文档"),
    ".xls": ("document", "表格"),
    ".xlsx": ("document", "表格"),
    ".ppt": ("document", "演示"),
    ".pptx": ("document", "演示"),
    ".txt": ("document", "文本"),
    ".md": ("document", "Markdown"),
    ".csv": ("document", "数据"),
    ".rtf": ("document", "文档"),
    ".wps": ("document", "文档"),
    ".zip": ("archive", "压缩包"),
    ".rar": ("archive", "压缩包"),
    ".7z": ("archive", "压缩包"),
    ".tar": ("archive", "压缩包"),
    ".gz": ("archive", "压缩包"),
    ".xz": ("archive", "压缩包"),
    ".iso": ("archive", "镜像"),
    ".png": ("image", "图片"),
    ".jpg": ("image", "图片"),
    ".jpeg": ("image", "图片"),
    ".gif": ("image", "图片"),
    ".webp": ("image", "图片"),
    ".svg": ("image", "矢量图"),
    ".bmp": ("image", "图片"),
    ".mp4": ("media", "视频"),
    ".mkv": ("media", "视频"),
    ".avi": ("media", "视频"),
    ".mov": ("media", "视频"),
    ".mp3": ("media", "音频"),
    ".wav": ("media", "音频"),
    ".flac": ("media", "音频"),
    ".py": ("code_data", "Python"),
    ".js": ("code_data", "脚本"),
    ".ts": ("code_data", "脚本"),
    ".json": ("code_data", "JSON"),
    ".yaml": ("code_data", "配置"),
    ".yml": ("code_data", "配置"),
    ".sql": ("code_data", "SQL"),
    ".ipynb": ("code_data", "Notebook"),
    ".html": ("code_data", "网页"),
    ".bat": ("code_data", "批处理"),
    ".ps1": ("code_data", "脚本"),
    ".msi": ("installer", "安装包"),
    ".msix": ("installer", "安装包"),
    ".appx": ("installer", "安装包"),
}


def is_installer_exe(filename):
    lower = filename.lower()
    if lower.endswith((".msi", ".msix", ".appx")):
        return True
    if lower.endswith(".exe") and INSTALLER_PATTERN.search(lower):
        return True
    return False


def _keyword_matches(kw, haystack):
    if all(ord(ch) < 128 for ch in kw):
        pattern = r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"
        return re.search(pattern, haystack) is not None
    return kw in haystack


def classify_app(name, target_path, description):
    """Determine category_id for an app item."""
    haystack = f"{name} {target_path} {description}".lower()
    for cat_id, keywords in APP_RULES:
        for kw in keywords:
            if _keyword_matches(kw, haystack):
                return cat_id
    return "other_apps"


def classify_file_badge(filename):
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".exe" and is_installer_exe(filename):
        return "installer", "安装包"
    if ext in FILE_GROUP_MAP:
        return FILE_GROUP_MAP[ext]
    if ext:
        return "other_file", ext.lstrip(".").upper()[:6]
    return "other_file", "文件"
