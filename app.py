"""CP2077 Mod Manager 启动器。

用法：
    python app.py                 启动界面（默认打开浏览器）
    python app.py --no-browser    只启动服务
    python app.py --register     注册 nxm:// 协议（让网页的「Mod manager download」交给本程序）
    python app.py --unregister   取消注册
    python app.py --nxm "nxm://..."  由协议注册调用的回调入口
"""
import argparse
import ctypes
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import logging_setup, paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.install import deploy as deploy_mod  # noqa: E402
from core.service import Service  # noqa: E402
from web import server as web_server  # noqa: E402

ERROR_ALREADY_EXISTS = 183
_mutex_handle = None


def acquire_instance_mutex():
    """单实例互斥体；已有实例时返回 False。"""
    global _mutex_handle
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\CP2077ModManager-Single")
        if not handle:
            return True
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _mutex_handle = handle
        return True
    except Exception:
        return True


def read_runtime():
    try:
        with open(paths.runtime_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_runtime(data: dict):
    path = paths.runtime_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def ping(port, token) -> bool:
    if not port or not token:
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status",
                                 headers={"X-Token": token, "Host": f"127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def open_existing(browser: bool):
    runtime = read_runtime()
    if not runtime:
        return False
    if not ping(runtime.get("port"), runtime.get("token", "")):
        return False
    if browser:
        webbrowser.open(f"http://127.0.0.1:{runtime['port']}/?t={runtime['token']}")
    return True


def forward_nxm(url: str):
    """返回 True=已转交，False=运行中实例拒绝（别开新实例），None=没有实例。"""
    runtime = read_runtime()
    if not runtime or not ping(runtime.get("port"), runtime.get("token", "")):
        return None
    payload = json.dumps({"url": url}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{runtime['port']}/api/nxm", data=payload, method="POST",
        headers={"X-Token": runtime["token"], "Content-Type": "application/json",
                 "Host": f"127.0.0.1:{runtime['port']}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8") or "{}").get("error", "")
        except Exception:
            detail = ""
        print(f"授权链接未能匹配下载任务：{detail}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"转发授权链接失败：{e}", file=sys.stderr)
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CP2077 Mod Manager")
    parser.add_argument("--nxm", help="nxm:// 链接（协议回调）")
    parser.add_argument("--port", type=int, default=0, help="固定端口（默认随机）")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--unregister", action="store_true")
    args = parser.parse_args(argv)

    migration = paths.migrate_if_needed()
    paths.ensure()
    logging_setup.setup()
    log = logging_setup.get("app")
    if migration.get("migrated"):
        log.warning("数据目录已迁移：%s -> %s（方式=%s，搬移 %s 项，重写路径 %s 条，失败 %s）",
                    migration.get("legacy"), migration.get("target"),
                    migration.get("mode"), migration.get("moved"),
                    migration.get("rewritten"), migration.get("failed"))
        print(f"[迁移] 数据目录已从\n  {migration.get('legacy')}\n迁移到\n  "
              f"{migration.get('target')}")
        if migration.get("failed"):
            print("[迁移] 以下项目未能搬走（已保留在原位置）：", migration["failed"])
    elif paths.is_packaged_python():
        log.info("检测到 Microsoft Store 版 Python；数据目录：%s", paths.app_dir())

    from core import nxm
    if args.unregister:
        ok = nxm.unregister()
        print("已取消 nxm 协议注册" if ok else "取消注册失败（当前 handler 可能属于其它程序）")
        return 0 if ok else 1
    if args.register:
        print("已注册 nxm 协议：", nxm.register())
        return 0

    if args.nxm:
        forwarded = forward_nxm(args.nxm)
        if forwarded is True:
            log.info("nxm 链接已转交给运行中的实例")
            return 0
        if forwarded is False:
            # 运行中的实例明确拒绝/失败：不要另起一个实例
            return 2

    if not acquire_instance_mutex():
        log.info("已有实例在运行，打开现有界面")
        if not open_existing(not args.no_browser):
            time.sleep(1.5)
            open_existing(not args.no_browser)
        return 0

    db = DB()
    service = Service(db)
    recovered = deploy_mod.recover_pending(db, service.game_path())
    if recovered:
        log.warning("已回滚上次中断的部署：%s", recovered)
    httpd, token = web_server.make_server(service, args.port)
    port = httpd.server_address[1]
    write_runtime({"port": port, "token": token, "pid": os.getpid()})
    url = f"http://127.0.0.1:{port}/?t={token}"
    log.info("CP2077 Mod Manager 已启动：http://127.0.0.1:%s/", port)

    if args.nxm:
        try:
            service.downloads.handle_nxm(args.nxm)
            log.info("已处理 nxm 回调")
        except Exception as e:  # noqa: BLE001
            log.warning("处理 nxm 回调失败：%s", e)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.downloads.stop()
        httpd.shutdown()
        db.close()
        try:
            os.remove(paths.runtime_path())
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
