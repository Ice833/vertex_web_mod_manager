"""下载地址规范化与镜像回退测试（复现 "URL can't contain control characters"）。"""
import functools
import http.server
import os
import sys
import threading
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.downloads import DownloadManager, normalize_download_uri  # noqa: E402

FILE_NAME = "PM Pack - Panam Poses-4022-1-1646958133.zip"
FILE_BODY = b"PK\x03\x04 fake zip content " * 10


class FakeService:
    def __init__(self, db):
        self.db = db
        self.client = None
        self.account = None

    def download_concurrency(self):
        return 4


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class DownloadUrlTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.manager = DownloadManager(FakeService(self.db))
        self.dl_id = self.db.new_download(4022, 1, "auto")

        # 本地静态服务器：路径里带空格，模拟 Nexus CDN 的原始文件名
        self.webroot = os.path.join(self.tmp, "www", "files")
        os.makedirs(self.webroot, exist_ok=True)
        with open(os.path.join(self.webroot, FILE_NAME), "wb") as f:
            f.write(FILE_BODY)
        handler = functools.partial(_QuietHandler, directory=os.path.join(self.tmp, "www"))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 规范化 ----------
    def test_normalize_encodes_spaces(self):
        raw = f"https://cf-files.nexusmods.com/cdn/3333/4022/{FILE_NAME}?expires=1795795459&md5=MjoUEIDww0q9uA6kCjVZ0g&user_id=182941623"
        out = normalize_download_uri(raw)
        self.assertNotIn(" ", out)
        self.assertIn("PM%20Pack%20-%20Panam%20Poses", out)
        self.assertIn("expires=1795795459", out)
        self.assertIn("md5=MjoUEIDww0q9uA6kCjVZ0g", out)

    def test_normalize_does_not_double_encode(self):
        raw = "https://example.com/a%20b.zip?x=1%2F2"
        self.assertEqual(normalize_download_uri(raw), raw)

    def test_normalize_relative_url(self):
        out = normalize_download_uri("/3333/4022/PM Pack.zip")
        self.assertTrue(out.startswith("https://www.nexusmods.com/"))
        self.assertNotIn(" ", out)

    def test_normalize_empty(self):
        self.assertEqual(normalize_download_uri(""), "")

    # ---------- 实际下载 ----------
    def test_fetch_fails_on_raw_url_but_works_after_normalize(self):
        raw = f"http://127.0.0.1:{self.port}/files/{FILE_NAME}"
        part = os.path.join(self.tmp, "raw.part")
        with self.assertRaises(Exception) as ctx:
            self.manager._fetch(raw, part, self.dl_id, len(FILE_BODY))
        self.assertIn("control characters", str(ctx.exception).lower()
                      + str(ctx.exception))

        part2 = os.path.join(self.tmp, "ok.part")
        self.manager._fetch(normalize_download_uri(raw), part2, self.dl_id, len(FILE_BODY))
        with open(part2, "rb") as f:
            self.assertEqual(f.read(), FILE_BODY)

    def test_mirror_fallback(self):
        part = os.path.join(self.tmp, "mirror.part")
        links = [
            {"name": "坏镜像", "uri": f"http://127.0.0.1:{self.port}/files/not-exist.zip"},
            {"name": "好镜像", "uri": f"http://127.0.0.1:{self.port}/files/{FILE_NAME}"},
        ]
        used = self.manager._download_from_mirrors(links, part, self.dl_id, len(FILE_BODY))
        self.assertIn("PM%20Pack", used)
        with open(part, "rb") as f:
            self.assertEqual(f.read(), FILE_BODY)

    def test_all_mirrors_fail(self):
        part = os.path.join(self.tmp, "fail.part")
        links = [{"name": "a", "uri": f"http://127.0.0.1:{self.port}/files/none1.zip"},
                 {"name": "b", "uri": f"http://127.0.0.1:{self.port}/files/none2.zip"}]
        with self.assertRaises(Exception):
            self.manager._download_from_mirrors(links, part, self.dl_id, 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
