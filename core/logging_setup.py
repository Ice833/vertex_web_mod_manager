"""日志：按天轮转写到 %LOCALAPPDATA%\\CP2077ModManager\\logs。"""
import logging
import logging.handlers
import os

from core import paths

_initialized = False


def setup(level: int = logging.INFO) -> logging.Logger:
    global _initialized
    root = logging.getLogger("cpmgr")
    if _initialized:
        return root
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    fh = logging.handlers.TimedRotatingFileHandler(
        os.path.join(paths.logs_dir(), "app.log"), when="midnight",
        backupCount=7, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    _initialized = True
    return root


def get(name: str) -> logging.Logger:
    return logging.getLogger("cpmgr." + name)


def tail(lines: int = 200) -> str:
    path = os.path.join(paths.logs_dir(), "app.log")
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read().splitlines()
    return "\n".join(content[-lines:])
