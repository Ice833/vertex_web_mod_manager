"""下载中途网络中断（TLS EOF / 提前断开 / 5xx）的自动续传测试。"""
import http.server
import os
import re
import sys
import threading
import unittest
import uuid
from unittest import mock

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.downloads import DownloadManager, DownloadError  # noqa: E402

BODY = bytes(range(256)) * 40          # 10240 字节
CUT = 1000                             # 第一次只发这么多就断


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, mode):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.mode = mode
        self.attempts = 0


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        srv = self.server
        rng = self.headers.get("Range") or ""
        match = re.match(r"bytes=(\d+)-", rng)
        start = int(match.group(1)) if match else 0

        if srv.mode == "503_once" and srv.attempts == 0:
            srv.attempts += 1
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if srv.mode in ("short_once", "short_always") and (
                srv.mode == "short_always" or srv.attempts == 0):
            # 声明完整长度，但只发一部分就断开 → 模拟 TLS EOF / 连接中断
            srv.attempts += 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY[:CUT])
            self.wfile.flush()
            self.close_connection = True
            try:
                self.connection.close()
            except OSError:
                pass
            return

        srv.attempts += 1
        payload = BODY[start:]
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range",
                             f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _Service:
    def __init__(self, db):
        self.db = db
        self.client = None
        self.account = None

    def download_concurrency(self):
        return 4


class DownloadRetryTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.manager = DownloadManager(_Service(self.db))
        self.dl_id = self.db.new_download(1, 1, "auto")
        self.part = os.path.join(self.tmp, "file.part")
        self.servers = []

    def tearDown(self):
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, mode):
        srv = _Server(mode)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}/download/file.zip"

    def fetch(self, url, expected=len(BODY)):
        with mock.patch("core.downloads.time.sleep", lambda s: None):
            return self.manager._fetch(url, self.part, self.dl_id, expected)

    # ---------- 用例 ----------
    def test_recovers_from_truncated_connection(self):
        srv, url = self.start("short_once")
        self.fetch(url)
        with open(self.part, "rb") as f:
            self.assertEqual(f.read(), BODY, "中断后应从断点续传补齐")
        self.assertEqual(srv.attempts, 2, "应重试一次并成功")
        self.assertEqual(self.db.get_download(self.dl_id)["error"], "",
                         "重试成功后不应残留错误信息")

    def test_recovers_from_http_503(self):
        srv, url = self.start("503_once")
        self.fetch(url)
        with open(self.part, "rb") as f:
            self.assertEqual(f.read(), BODY)
        self.assertGreaterEqual(srv.attempts, 2)

    def test_gives_up_after_max_attempts(self):
        srv, url = self.start("short_always")
        with mock.patch("core.downloads.MAX_FETCH_ATTEMPTS", 3):
            with self.assertRaises(DownloadError) as ctx:
                self.fetch(url)
        self.assertIn("自动重试", str(ctx.exception))
        self.assertGreaterEqual(srv.attempts, 3)

    def test_resume_from_existing_part(self):
        srv, url = self.start("normal")
        with open(self.part, "wb") as f:
            f.write(BODY[:CUT])
        self.fetch(url)
        with open(self.part, "rb") as f:
            self.assertEqual(f.read(), BODY)
        self.assertEqual(srv.attempts, 1)

    def test_cancel_during_retry_raises(self):
        srv, url = self.start("short_always")
        self.manager._cancel.add(self.dl_id)
        with self.assertRaises(Exception) as ctx:
            self.fetch(url)
        self.assertIn("Canceled", ctx.exception.__class__.__name__)


if __name__ == "__main__":
    unittest.main(verbosity=2)
