"""集中管理本地数据目录与常量。

**关于 Microsoft Store(MSIX) 版 Python**：
Store 版 Python 带包身份，写 `%LOCALAPPDATA%` 会被重定向到
`%LOCALAPPDATA%\\Packages\\PythonSoftwareFoundation.Python.*\\LocalCache\\Local\\...`。
Python 自己看得见，但 7z.exe 这类普通 Win32 子进程看不见，
会报 "系统找不到指定的路径"。所以检测到 Store 版 Python 时，
数据目录改到项目内的 data\\（真实路径，所有子进程可见），
并在首次启动时把旧的虚拟目录数据迁移过来、重写数据库里的路径。
"""
import os
import shutil
import sys

APP_NAME = "CP2077ModManager"
APP_VERSION = "1.0.5"
GAME_NAME = "Cyberpunk 2077"
GAME_DOMAIN = "cyberpunk2077"
GAME_ID = 3333
GAME_EXE = os.path.join("bin", "x64", "Cyberpunk2077.exe")
NEXUS_WEB = "https://www.nexusmods.com"


def project_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def static_dir() -> str:
    return os.path.join(project_dir(), "web", "static")


def is_packaged_python() -> bool:
    """是否运行在 Microsoft Store(MSIX) 版 Python 下。"""
    if os.environ.get("CPMGR_FORCE_PACKAGED") == "1":
        return True
    exe = os.path.normcase(sys.executable or "")
    if "windowsapps" in exe:
        return True
    local = os.environ.get("LOCALAPPDATA")
    if local:
        packages = os.path.join(local, "Packages")
        try:
            for name in os.listdir(packages):
                if name.lower().startswith("pythonsoftwarefoundation.python"):
                    return True
        except OSError:
            pass
    return False


def legacy_app_dir() -> str:
    """旧版（按 %LOCALAPPDATA% 存放）的数据目录逻辑路径。

    在 Store Python 下，这个逻辑路径会被重定向到包缓存目录。
    """
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                        APP_NAME)


def data_root() -> str:
    """数据根目录（不创建）。测试时可用 CPMGR_HOME 覆盖。"""
    override = os.environ.get("CPMGR_HOME")
    if override:
        return override
    if is_packaged_python():
        return os.path.join(project_dir(), "data")
    # 之前用 Store 版 Python 时把数据建在项目 data\ 下：换回普通 Python 也继续沿用，
    # 否则用户会看到"数据凭空消失"
    project_data = os.path.join(project_dir(), "data")
    if os.path.isfile(os.path.join(project_data, "app.db")):
        return project_data
    return legacy_app_dir()


def app_dir() -> str:
    d = data_root()
    os.makedirs(d, exist_ok=True)
    return d


def _sub(name: str) -> str:
    d = os.path.join(app_dir(), name)
    os.makedirs(d, exist_ok=True)
    return d


def logs_dir() -> str:
    return _sub("logs")


def cache_dir() -> str:
    return _sub("cache")


def downloads_dir() -> str:
    """下载目录：默认在数据目录下，可在设置里改成任意自定义路径。"""
    d = _downloads_override or default_downloads_dir()
    os.makedirs(d, exist_ok=True)
    return d


def default_downloads_dir() -> str:
    return os.path.join(app_dir(), "downloads")


_downloads_override = None


def set_downloads_override(path):
    """设置自定义下载目录（None = 恢复默认）。由 Service 启动时从数据库恢复。"""
    global _downloads_override
    path = (path or "").strip()
    _downloads_override = os.path.normpath(path) if path else None
    return _downloads_override


def staging_dir() -> str:
    return _sub("staging")


def backups_dir() -> str:
    return _sub("backups")


def manifests_dir() -> str:
    return _sub("manifests")


def db_path() -> str:
    return os.path.join(app_dir(), "app.db")


def runtime_path() -> str:
    return os.path.join(app_dir(), "runtime.json")


def ensure() -> None:
    for f in (logs_dir, cache_dir, downloads_dir, staging_dir, backups_dir, manifests_dir):
        f()


_move_path = os.replace


def migrate_legacy(legacy: str, target: str) -> dict:
    """把旧数据目录搬到新位置，并把数据库里记录的绝对路径改成新前缀。

    逐项“先 rename（同盘瞬间完成），失败再复制”，避免大目录复制耗时；
    只要有任意一项失败就保留旧目录（绝不删数据），只把成功的项搬过去。
    只在目标为空时执行。
    """
    if os.path.normcase(legacy) == os.path.normcase(target):
        return {"migrated": False, "reason": "same-path"}
    if not os.path.isdir(legacy):
        return {"migrated": False, "reason": "no-legacy"}
    if os.path.isdir(target) and os.listdir(target):
        return {"migrated": False, "reason": "target-not-empty"}

    os.makedirs(target, exist_ok=True)
    moved, failed = [], []
    for name in sorted(os.listdir(legacy)):
        src = os.path.join(legacy, name)
        dst = os.path.join(target, name)
        try:
            _move_path(src, dst)
            moved.append(name)
            continue
        except OSError:
            pass  # 退回复制
        try:
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            moved.append(name)
        except OSError as e:  # noqa: BLE001
            failed.append(f"{name}: {e}")

    rewritten = 0
    try:
        from core.db import DB
        db = DB(os.path.join(target, "app.db"))
        try:
            rewritten = db.rewrite_paths(legacy, target)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 迁移失败不影响启动
        rewritten = 0

    try:
        with open(os.path.join(target, ".migrated"), "w", encoding="utf-8") as f:
            f.write(f"{legacy} -> {target}\nmoved={moved}\nfailed={failed}\n")
    except OSError:
        pass

    if not failed:
        shutil.rmtree(legacy, ignore_errors=True)

    return {"migrated": True,
            "mode": "move" if not failed else "partial",
            "moved": len(moved), "failed": failed, "rewritten": rewritten,
            "legacy": legacy, "target": target}


def _package_cache_dirs() -> list:
    """Store(MSIX) 版 Python 的包私有数据目录（可能多个 Python 版本）。"""
    local = os.environ.get("LOCALAPPDATA") or ""
    base = os.path.join(local, "Packages")
    out = []
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for name in names:
        if not name.lower().startswith("pythonsoftwarefoundation.python"):
            continue
        candidate = os.path.join(base, name, "LocalCache", "Local", APP_NAME)
        if os.path.isdir(candidate):
            out.append(candidate)
    return out


def legacy_candidates() -> list:
    """可能存有历史数据的目录（AppData 正常路径 + Store Python 包缓存）。"""
    candidates = []
    app = legacy_app_dir()
    if os.path.isdir(app):
        candidates.append(app)
    candidates.extend(_package_cache_dirs())
    seen, out = set(), []
    for path in candidates:
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def migrate_if_needed() -> dict:
    """首次启动时把历史数据搬到当前数据目录。

    - Store Python：搬到项目 data\\（否则子进程看不到）；
    - 普通 Python：搬到 %LOCALAPPDATA%\\CP2077ModManager，
      同时会把以前 Store Python 留在包缓存里的数据接过来。
    """
    if os.environ.get("CPMGR_HOME"):
        return {"migrated": False, "reason": "CPMGR_HOME"}
    target = data_root()
    if os.path.isfile(os.path.join(target, "app.db")):
        return {"migrated": False, "reason": "target-has-data"}
    for legacy in legacy_candidates():
        if os.path.normcase(legacy) == os.path.normcase(target):
            continue
        try:
            empty = not os.listdir(legacy)
        except OSError:
            continue
        if empty and not os.path.isfile(os.path.join(legacy, "app.db")):
            continue
        result = migrate_legacy(legacy, target)
        if result.get("migrated"):
            return result
    return {"migrated": False, "reason": "no-legacy"}
