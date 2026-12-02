"""本地 Web 服务：静态界面 + JSON API（仅 127.0.0.1，带本地 token 校验）。"""
import json
import logging
import mimetypes
import os
import secrets as pysecrets
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import logging_setup, nxm as nxm_mod, paths
from core.nexus.client import NexusError

log = logging_setup.get("web")


class _State:
    def __init__(self, service, token: str):
        self.service = service
        self.token = token


class Handler(BaseHTTPRequestHandler):
    state: _State = None
    server_version = "CP2077ModManager/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    # ---------- HTTP ----------
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method: str):
        try:
            if not self._check_host():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if path.startswith("/api/"):
                if not self._check_token():
                    return
                body = self._read_json() if method == "POST" else {}
                result = self._route(method, path, query, body)
                self._json(200, result)
                return
            self._static(path)
        except NexusError as e:
            self._json(400, {"error": e.message, "kind": e.kind,
                             "detail": e.detail})
        except (ValueError, KeyError) as e:
            self._json(400, {"error": str(e)})
        except BrokenPipeError:
            pass
        except Exception as e:
            log.exception("请求处理失败 %s %s", method, self.path)
            try:
                self._json(500, {"error": f"服务器内部错误：{e}"})
            except Exception:
                pass

    def _check_host(self) -> bool:
        """只接受 127.0.0.1/localhost，防 DNS rebinding 读取本地 token。"""
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}",
                   f"[::1]:{port}", "127.0.0.1", "localhost"}
        host = (self.headers.get("Host") or "").strip()
        if host in allowed:
            return True
        self._json(403, {"error": "只允许通过 127.0.0.1 访问"})
        return False

    def _check_token(self) -> bool:
        token = self.headers.get("X-Token") or ""
        if token and pysecrets.compare_digest(token, self.state.token):
            return True
        self._json(401, {"error": "本地 token 校验失败，请从启动时打开的页面访问"})
        return False

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def _json(self, status: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, content_type: str, data: bytes):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path: str):
        if path in ("", "/", "/index.html"):
            file_path = os.path.join(paths.static_dir(), "index.html")
            if not os.path.isfile(file_path):
                self._send_bytes(500, "text/plain; charset=utf-8",
                                 "缺少 web/static/index.html".encode("utf-8"))
                return
            with open(file_path, "rb") as f:
                html = f.read()
            html = html.replace(b"__APP_TOKEN__", self.state.token.encode("ascii"))
            self._send_bytes(200, "text/html; charset=utf-8", html)
            return
        rel = path.lstrip("/")
        if ".." in rel or rel.startswith("/"):
            self._send_bytes(404, "text/plain; charset=utf-8", b"not found")
            return
        file_path = os.path.join(paths.static_dir(), *rel.split("/"))
        if not os.path.isfile(file_path):
            self._send_bytes(404, "text/plain; charset=utf-8", b"not found")
            return
        ctype = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        with open(file_path, "rb") as f:
            self._send_bytes(200, ctype, f.read())

    # ---------- 路由 ----------
    def _route(self, method: str, path: str, query: dict, body: dict):
        svc = self.state.service
        parts = [p for p in path[len("/api/"):].split("/") if p]

        if method == "GET":
            if parts == ["status"]:
                return svc.status()
            if parts == ["tracked"]:
                return {"rows": svc.tracked_rows()}
            if parts == ["mods"]:
                return {"rows": svc.mod_overview()}
            if len(parts) == 2 and parts[0] == "mods":
                return svc.mod_detail(int(parts[1]), refresh=bool(query.get("refresh")))
            if parts == ["downloads"]:
                return {"rows": svc.download_rows()}
            if parts == ["installs"]:
                return {"rows": svc.install_rows()}
            if len(parts) == 2 and parts[0] == "tasks":
                return svc.tasks.get(parts[1]) or {}
            if parts == ["logs"]:
                lines = int((query.get("lines") or ["200"])[0])
                return {"text": logging_setup.tail(lines)}
            if parts == ["game", "candidates"]:
                return {"candidates": svc.list_game_candidates()}

        if method == "POST":
            if parts == ["settings", "api-key"]:
                return svc.set_api_key(body.get("key", ""))
            if parts == ["settings", "api-key", "test"]:
                return svc.refresh_account()
            if parts == ["settings", "game"]:
                return svc.set_game_path(body.get("path", ""))
            if parts == ["game", "detect"]:
                return svc.detect_game()
            if parts == ["sync"]:
                refresh = bool(body.get("refresh"))
                tid = svc.tasks.run(
                    "同步追踪清单",
                    lambda progress: svc.sync_tracked(progress=progress, refresh=refresh))
                return {"task_id": tid}
            if parts == ["downloads"]:
                return svc.enqueue_downloads(body.get("items") or [])
            if parts == ["downloads", "batch"]:
                mod_ids = body.get("mod_ids") or []
                tid = svc.tasks.run(
                    "批量加入下载队列",
                    lambda progress: svc.enqueue_downloads_batch(mod_ids,
                                                                 progress=progress))
                return {"task_id": tid}
            if parts == ["downloads", "batch-action"]:
                return svc.batch_action(body.get("action", ""), body.get("ids") or [])
            if parts == ["downloads", "prune"]:
                return svc.prune_downloads(keep_done=bool(body.get("keep_done")))
            if parts == ["deps", "check"]:
                mod_ids = body.get("mod_ids") or []
                tid = svc.tasks.run(
                    "检查前置依赖",
                    lambda progress: svc.dependency_report(mod_ids, progress=progress))
                return {"task_id": tid}
            if parts == ["deps", "install"]:
                mod_ids = body.get("mod_ids") or []
                include_optional = bool(body.get("include_optional"))
                tid = svc.tasks.run(
                    "安装前置依赖",
                    lambda progress: svc.install_dependencies(
                        mod_ids, include_optional=include_optional, progress=progress))
                return {"task_id": tid}
            if parts == ["mods", "install-by-id"]:
                mod_ids = body.get("mod_ids") or []
                tid = svc.tasks.run(
                    "按 ID 加入下载队列",
                    lambda progress: svc.install_mods_by_id(mod_ids, progress=progress))
                return {"task_id": tid}
            if parts == ["mods", "batch-action"]:
                action = body.get("action", "")
                mod_ids = body.get("mod_ids") or []
                tid = svc.tasks.run(
                    f"批量{action}",
                    lambda progress: svc.batch_mod_action(
                        action, mod_ids, progress=progress,
                        skip_variants=body.get("variants") or None))
                return {"task_id": tid}
            if parts == ["mods", "reinstall"]:
                mod_id = int(body.get("mod_id") or 0)
                skips = body.get("variants")
                if skips is None and body.get("variant"):
                    skips = [body["variant"]]
                tid = svc.tasks.run(
                    "从本地压缩包重新安装",
                    lambda progress: svc.reinstall_mod(
                        mod_id, skip_variants=skips, progress=progress))
                return {"task_id": tid}
            if parts == ["mods", "install-variant"]:
                mod_id = int(body.get("mod_id") or 0)
                skips = body.get("variants") or []
                if not skips and body.get("variant"):
                    skips = [body["variant"]]
                tid = svc.tasks.run(
                    "跳过变体后安装",
                    lambda progress: svc.install_mod_variants(
                        mod_id, skips, progress=progress))
                return {"task_id": tid}
            if parts == ["installs", "batch-analyze"]:
                download_ids = body.get("download_ids") or []
                skips = body.get("variants")
                if skips is None and body.get("variant"):
                    skips = [body["variant"]]
                tid = svc.tasks.run(
                    "批量分析安装包",
                    lambda progress: svc.batch_analyze(
                        download_ids, progress=progress, skip_variants=skips))
                return {"task_id": tid}
            if parts == ["installs", "batch-deploy"]:
                install_ids = body.get("install_ids") or []
                tid = svc.tasks.run(
                    "批量部署",
                    lambda progress: svc.batch_deploy(install_ids, progress=progress))
                return {"task_id": tid}
            if parts == ["settings", "download-concurrency"]:
                return {"value": svc.set_download_concurrency(body.get("value", 4))}
            if parts == ["settings", "download-dir"]:
                path = body.get("path", "")
                move_existing = bool(body.get("move_existing", True))
                tid = svc.tasks.run(
                    "修改下载目录",
                    lambda progress: svc.set_download_dir(
                        path, move_existing=move_existing, progress=progress))
                return {"task_id": tid}
            if parts == ["open-dir"]:
                return svc.open_dir(body.get("path", ""))
            if len(parts) == 3 and parts[0] == "downloads":
                dl_id = int(parts[1])
                if parts[2] == "retry":
                    svc.downloads.retry(dl_id)
                    return {"ok": True}
                if parts[2] == "cancel":
                    svc.downloads.cancel(dl_id)
                    return {"ok": True}
                if parts[2] == "forget":
                    svc.downloads.delete_record(dl_id)
                    return {"ok": True}
            if parts == ["nxm"]:
                return svc.downloads.handle_nxm(body.get("url", ""))
            if parts == ["import"]:
                return svc.import_manual_file(body.get("path", ""),
                                              body.get("mod_id"), body.get("file_id"))
            if parts == ["analyze"]:
                raw_ids = body.get("download_ids")
                if raw_ids is None:
                    raw_ids = [body.get("download_id")] if body.get("download_id") else []
                dl_ids = [int(i) for i in raw_ids]
                skips = body.get("variants")
                if skips is None and body.get("variant"):
                    skips = [body["variant"]]
                tid = svc.tasks.run(
                    "分析安装包",
                    lambda progress: svc.analyze_downloads(
                        dl_ids, progress=progress, skip_variants=skips))
                return {"task_id": tid}
            if parts == ["deploy"]:
                install_id = int(body.get("install_id") or 0)
                tid = svc.tasks.run(
                    "部署安装",
                    lambda progress: svc.deploy_install(install_id, progress=progress))
                return {"task_id": tid}
            if len(parts) == 3 and parts[0] == "installs":
                install_id = int(parts[1])
                if parts[2] == "uninstall":
                    tid = svc.tasks.run(
                        "卸载 mod",
                        lambda progress: svc.uninstall_install(install_id))
                    return {"task_id": tid}
                if parts[2] == "verify":
                    tid = svc.tasks.run(
                        "校验已安装文件",
                        lambda progress: svc.verify_install(install_id))
                    return {"task_id": tid}
            if parts == ["nxm", "register"]:
                return {"command": nxm_mod.register()}
            if parts == ["nxm", "unregister"]:
                return {"ok": nxm_mod.unregister()}

        raise KeyError(f"未知接口：{method} {path}")


def make_server(service, port: int = 0):
    token = pysecrets.token_urlsafe(24)
    handler = type("BoundHandler", (Handler,), {"state": _State(service, token)})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    httpd.daemon_threads = True
    listener = logging.getLogger("cpmgr.web")
    listener.info("监听 127.0.0.1:%s", httpd.server_address[1])
    return httpd, token
