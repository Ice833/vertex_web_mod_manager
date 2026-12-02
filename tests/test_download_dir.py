"""自定义下载目录 测试。"""
import os
import shutil
import sys
import uuid
import unittest

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.service import Service  # noqa: E402


class DownloadDirTest(unittest.TestCase):
    def setUp(self):
        self.saved_home = os.environ.get("CPMGR_HOME")
        self.home = os.path.join(PROJ, "tests", "run_dl_" + uuid.uuid4().hex[:8])
        os.makedirs(self.home, exist_ok=True)
        os.environ["CPMGR_HOME"] = self.home
        paths.set_downloads_override(None)
        self.db = DB(os.path.join(self.home, "app.db"))
        self.service = Service(self.db)

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        paths.set_downloads_override(None)
        if self.saved_home is None:
            os.environ.pop("CPMGR_HOME", None)
        else:
            os.environ["CPMGR_HOME"] = self.saved_home
        shutil.rmtree(self.home, ignore_errors=True)

    # ---------- 默认值 ----------
    def test_default_download_dir(self):
        self.assertEqual(os.path.normcase(paths.downloads_dir()),
                         os.path.normcase(paths.default_downloads_dir()))
        self.assertTrue(paths.downloads_dir().startswith(self.home))
        status = self.service.status()
        self.assertTrue(status["downloads_dir"])
        self.assertFalse(status["download_dir_custom"])
        self.assertGreater(status["downloads_free_bytes"], 0)

    # ---------- 修改 / 迁移 ----------
    def test_change_dir_moves_files_and_updates_db(self):
        old_dir = paths.downloads_dir()
        archive = os.path.join(old_dir, "123-456-test.zip")
        with open(archive, "wb") as f:
            f.write(b"PK\x03\x04data")
        dl = self.db.new_download(123, 456, "auto")
        self.db.update_download(dl, status="done", path=archive)

        new_dir = os.path.join(self.home, "custom-downloads")
        result = self.service.set_download_dir(new_dir)
        self.assertTrue(result["changed"])
        self.assertEqual(result["moved"], 1)
        self.assertEqual(result["failed"], [])
        self.assertTrue(os.path.isfile(os.path.join(new_dir, "123-456-test.zip")))
        self.assertFalse(os.path.isfile(archive))
        self.assertEqual(os.path.normcase(paths.downloads_dir()), os.path.normcase(new_dir))
        job = self.db.get_download(dl)
        self.assertTrue(job["path"].startswith(new_dir), job["path"])

    def test_setting_persists_across_restart(self):
        new_dir = os.path.join(self.home, "persist-dl")
        self.service.set_download_dir(new_dir)
        self.service.downloads.stop()
        self.db.close()

        self.db = DB(os.path.join(self.home, "app.db"))
        self.service = Service(self.db)
        self.assertEqual(os.path.normcase(paths.downloads_dir()), os.path.normcase(new_dir))
        self.assertTrue(self.service.status()["download_dir_custom"])

    def test_reset_to_default(self):
        custom = os.path.join(self.home, "custom2")
        self.service.set_download_dir(custom)
        result = self.service.set_download_dir("")
        self.assertTrue(result["is_default"])
        self.assertEqual(os.path.normcase(paths.downloads_dir()),
                         os.path.normcase(paths.default_downloads_dir()))
        self.assertFalse(self.db.get_setting("download_dir", ""))

    # ---------- 校验 ----------
    def test_reject_relative_path(self):
        with self.assertRaises(ValueError):
            self.service.set_download_dir("relative\\dir")

    def test_reject_when_downloads_active(self):
        self.db.new_download(1, 2, "auto")   # status=queued
        with self.assertRaises(ValueError) as ctx:
            self.service.set_download_dir(os.path.join(self.home, "another"))
        self.assertIn("未完成", str(ctx.exception))

    def test_reject_target_is_file(self):
        target = os.path.join(self.home, "not-a-dir.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("x")
        with self.assertRaises(ValueError):
            self.service.set_download_dir(target)

    def test_open_dir_only_allows_known_dirs(self):
        outside = os.path.join(self.home, "outside")
        os.makedirs(outside, exist_ok=True)
        with self.assertRaises(ValueError):
            self.service.open_dir(outside)


if __name__ == "__main__":
    unittest.main(verbosity=2)
