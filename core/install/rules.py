"""CP2077 mod 安装规则表（依据 redmodding wiki）。"""

# 游戏根目录下允许出现的合法顶层目录
GAME_DIRS = {"archive", "bin", "r6", "red4ext", "engine", "tools", "mods"}

# 散文件按扩展名归位的目标目录（相对游戏根）
EXT_TARGETS = {
    ".archive": "archive/pc/mod",
    ".xl": "archive/pc/mod",
    ".reds": "r6/scripts",
    ".tweak": "r6/tweaks",
    ".yaml": "r6/tweaks",
    ".yml": "r6/tweaks",
    ".lua": "bin/x64/plugins/cyber_engine_tweaks/mods",
    ".dll": "red4ext/plugins",
    ".ini": "engine/config/platform/pc",
}

IGNORED_NAMES = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini", ".git", ".svn"}

CET_MODS_DIR = "bin/x64/plugins/cyber_engine_tweaks/mods"


def is_ignored_part(part: str) -> bool:
    return part in IGNORED_NAMES or part.startswith("._")
