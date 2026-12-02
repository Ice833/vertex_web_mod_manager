"""游戏检测：Steam / GOG / Epic / 常见目录 + 版本、写权限、REDmod 状态。"""
import ctypes
import json
import os
import re
from ctypes import wintypes

from core import logging_setup, paths

log = logging_setup.get("game")
GAME_FOLDER = "Cyberpunk 2077"


# ---------- 候选路径 ----------
def _steam_candidates():
    out = []
    try:
        import winreg
        roots = [(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                 (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")]
        for root, key in roots:
            try:
                with winreg.OpenKey(root, key) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            value, _ = winreg.QueryValueEx(k, name)
                            if value:
                                out.append(value)
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass

    libs = list(out)
    for base in out:
        vdf = os.path.join(base.replace("/", os.sep), "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                with open(vdf, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
                libs.extend(p.replace("\\\\", "\\")
                            for p in re.findall(r'"path"\s+"([^"]+)"', text))
            except OSError:
                pass
    return [os.path.join(paths_normalize(lib), "steamapps", "common", GAME_FOLDER)
            for lib in libs]


def paths_normalize(p):
    return p.replace("/", os.sep) if p else p


def _gog_candidates():
    out = []
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key in (r"SOFTWARE\WOW6432Node\GOG.com\Games", r"SOFTWARE\GOG.com\Games"):
                try:
                    with winreg.OpenKey(root, key) as k:
                        i = 0
                        while True:
                            try:
                                sub = winreg.EnumKey(k, i)
                                i += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(k, sub) as gk:
                                    vals = {}
                                    for n in ("path", "gameName", "GAMENAME"):
                                        try:
                                            vals[n], _ = winreg.QueryValueEx(gk, n)
                                        except OSError:
                                            pass
                                    name = str(vals.get("gameName") or vals.get("GAMENAME") or "")
                                    if "cyberpunk" in name.lower() and vals.get("path"):
                                        out.append(vals["path"])
                            except OSError:
                                pass
                except OSError:
                    pass
    except Exception:
        pass
    return out


def _epic_candidates():
    dat = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                       "Epic", "UnrealEngineLauncher", "LauncherInstalled.dat")
    try:
        with open(dat, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for item in data.get("InstallationList", []) or []:
        app = str(item.get("AppName") or "")
        if app in ("Ginger", "Cyberpunk2077") or "cyberpunk" in app.lower():
            if item.get("InstallLocation"):
                out.append(item["InstallLocation"])
    return out


def _common_candidates():
    out = [
        r"C:\Program Files (x86)\GOG Galaxy\Games\Cyberpunk 2077",
        r"C:\Program Files\GOG Galaxy\Games\Cyberpunk 2077",
        r"C:\Program Files\Epic Games\Cyberpunk 2077",
    ]
    for drive in "CDEFGH":
        out.append(f"{drive}:\\SteamLibrary\\steamapps\\common\\{GAME_FOLDER}")
        out.append(f"{drive}:\\Games\\{GAME_FOLDER}")
        out.append(f"{drive}:\\Steam\\steamapps\\common\\{GAME_FOLDER}")
    return out


def detect_candidates():
    """返回 [{"path":..., "source":...}]，只保留真的存在游戏 exe 的目录。"""
    result, seen = [], set()
    groups = (("steam", _steam_candidates()), ("gog", _gog_candidates()),
              ("epic", _epic_candidates()), ("scan", _common_candidates()))
    for source, cands in groups:
        for cand in cands:
            if not cand:
                continue
            path = os.path.normpath(paths_normalize(cand))
            key = os.path.normcase(path)
            if key in seen:
                continue
            if os.path.isfile(os.path.join(path, paths.GAME_EXE)):
                seen.add(key)
                result.append({"path": path, "source": source})
    return result


# ---------- 版本 / 权限 ----------
class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wintypes.DWORD), ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD), ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD), ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD), ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD), ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD), ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


def file_version(exe_path: str) -> str:
    try:
        ver = ctypes.WinDLL("version")
        ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
        ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        size = ver.GetFileVersionInfoSizeW(exe_path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                            wintypes.DWORD, ctypes.c_void_p]
        ver.GetFileVersionInfoW.restype = wintypes.BOOL
        if not ver.GetFileVersionInfoW(exe_path, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                       ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(wintypes.UINT)]
        ver.VerQueryValueW.restype = wintypes.BOOL
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        # 游戏版本以 ProductVersion 为准（FileVersion 是启动器/编译版本，如 3.0.x）
        ms, ls = info.dwProductVersionMS, info.dwProductVersionLS
        if not ms:
            ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"
    except Exception:
        return ""


def is_writable(folder: str) -> bool:
    try:
        probe = os.path.join(folder, ".cpmgr_write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False


def info(game_path: str) -> dict:
    exe = os.path.join(game_path, paths.GAME_EXE) if game_path else ""
    exists = bool(game_path) and os.path.isfile(exe)
    return {
        "path": game_path or "",
        "exists": exists,
        "version": file_version(exe) if exists else "",
        "writable": is_writable(game_path) if game_path and os.path.isdir(game_path) else False,
        "redmod": bool(game_path) and os.path.isfile(
            os.path.join(game_path, "tools", "redmod", "bin", "redMod.exe")),
    }


# ---------- 核心框架"已安装"检测（依赖检查用，避免把手动装过的框架误判为缺失） ----------
CORE_MOD_FILES = {
    107: ["bin/x64/plugins/cyber_engine_tweaks.asi"],          # Cyber Engine Tweaks
    1511: ["engine/tools/scc_lib.dll"],                          # redscript
    2380: ["red4ext/RED4ext.dll"],                              # RED4ext
    4197: ["red4ext/plugins/TweakXL/TweakXL.dll"],              # TweakXL
    4198: ["red4ext/plugins/ArchiveXL/ArchiveXL.dll"],          # ArchiveXL
    4885: ["bin/x64/plugins/cyber_engine_tweaks/mods/mod_settings"],  # Mod Settings
    7780: ["red4ext/plugins/Codeware/Codeware.dll"],            # Codeware
}
# 没有固定文件名、只能按目录/文件名特征判断的框架
CORE_MOD_PATH_TOKENS = {
    # Virtual Atelier：不同整合包目录名可能是 virtual-atelier-full / VirtualAtelier
    2987: [("r6/scripts", "virtualatelier"), ("r6/scripts", "virtual-atelier")],
}
_core_cache = {}


def _path_token_hit(game_path: str, sub: str, token: str) -> bool:
    root = os.path.join(game_path, *sub.split("/"))
    if not os.path.isdir(root):
        return False
    token = token.lower()
    for base, dirs, names in os.walk(root):
        for name in dirs + names:
            if token in name.lower():
                return True
    return False


def core_mod_installed(mod_id: int, game_path: str) -> bool:
    """判断某个核心框架是否已经在游戏目录里（不依赖管理器安装记录）。"""
    mod_id = int(mod_id)
    if not game_path or not os.path.isdir(game_path):
        return False
    key = (os.path.normcase(game_path), mod_id)
    if key in _core_cache:
        return _core_cache[key]
    found = False
    for rel in CORE_MOD_FILES.get(mod_id, []):
        if os.path.exists(os.path.join(game_path, *rel.split("/"))):
            found = True
            break
    if not found:
        for sub, token in CORE_MOD_PATH_TOKENS.get(mod_id, []):
            if _path_token_hit(game_path, sub, token):
                found = True
                break
    _core_cache[key] = found
    return found


def clear_core_cache():
    _core_cache.clear()
