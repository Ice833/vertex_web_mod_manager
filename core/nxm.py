"""nxm:// 协议注册（仅写 HKCU，可撤销；注册前备份原有 handler 以便还原）。"""
import json
import os
import sys
import winreg

from core import logging_setup, paths

PROTOCOL = "nxm"
BASE_KEY = rf"Software\Classes\{PROTOCOL}"
log = logging_setup.get("nxm")


def app_script() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "app.py"))


def python_for_protocol() -> str:
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return pythonw if os.path.isfile(pythonw) else exe


def command_line() -> str:
    return f'"{python_for_protocol()}" "{app_script()}" --nxm "%1"'


def _norm(cmd: str) -> str:
    return os.path.normcase(" ".join((cmd or "").split()))


def is_ours(cmd: str | None = None) -> bool:
    """注册表里当前的 nxm handler 是否指向本程序。"""
    value = current() if cmd is None else cmd
    return bool(value) and _norm(value) == _norm(command_line())


def _backup_path() -> str:
    return os.path.join(paths.app_dir(), "nxm_backup.json")


def _read_backup() -> str:
    try:
        with open(_backup_path(), "r", encoding="utf-8") as f:
            return str(json.load(f).get("command") or "")
    except (OSError, ValueError):
        return ""


def _write_backup(command: str):
    try:
        with open(_backup_path(), "w", encoding="utf-8") as f:
            json.dump({"command": command}, f)
    except OSError:
        pass


def _clear_backup():
    try:
        os.remove(_backup_path())
    except OSError:
        pass


def _set_command(command: str):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, BASE_KEY) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:NXM Protocol")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          BASE_KEY + r"\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command)


def register() -> str:
    cmd = command_line()
    previous = current()
    if previous and not is_ours(previous):
        _write_backup(previous)      # 记住原来的（例如 Vortex），取消注册时还原
        log.info("已备份原有 nxm handler：%s", previous)
    _set_command(cmd)
    return cmd


def _delete_tree(root, path):
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(root, path + "\\" + sub)
    except OSError:
        return
    try:
        winreg.DeleteKey(root, path)
    except OSError:
        pass


def unregister() -> bool:
    current_cmd = current()
    backup = _read_backup()
    if current_cmd and not is_ours(current_cmd):
        # 当前 handler 不是本程序写的，不动它
        log.warning("nxm handler 不属于本程序，拒绝删除：%s", current_cmd)
        return False
    if backup:
        _set_command(backup)         # 还原原来的 handler
        _clear_backup()
        log.info("已还原原有 nxm handler")
        return True
    _delete_tree(winreg.HKEY_CURRENT_USER, BASE_KEY)
    _clear_backup()
    return not current()


def current() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            BASE_KEY + r"\shell\open\command") as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return ""
