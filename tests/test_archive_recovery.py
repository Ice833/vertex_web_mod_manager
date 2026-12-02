"""解压健壮性 / 压缩包丢失恢复 测试。"""
import os
import shutil
import subprocess
import sys
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import archive, paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.service import Service  # noqa: E402


class ArchiveRecoveryTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.service = Service(self.db)
        self.game_path = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.game_path, "bin", "x64"), exist_ok=True)
        self.service.game = {"path": self.game_path, "exists": True,
                             "version": "2.5", "writable": True, "redmod": False}

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_download(self, path, status="done"):
        dl_id = self.db.new_download(4392, 44747, "auto")
        self.db.update_download(dl_id, status=status, path=path)
        return dl_id

    # ---------- 压缩包丢失 ----------
    def test_analyze_missing_archive_marks_failed(self):
        missing = os.path.join(self.tmp, "gone.7z")
        dl_id = self.make_download(missing)
        with self.assertRaises(ValueError) as ctx:
            self.service.analyze_download(dl_id)
        self.assertIn("不存在", str(ctx.exception))
        row = self.db.get_download(dl_id)
        self.assertEqual(row["status"], "failed", "应标记失败以便一键重试")
        self.assertIn("不存在", row["error"])

    def test_analyze_empty_archive_marks_failed(self):
        empty = os.path.join(self.tmp, "empty.7z")
        open(empty, "wb").close()
        dl_id = self.make_download(empty)
        with self.assertRaises(ValueError) as ctx:
            self.service.analyze_download(dl_id)
        self.assertIn("空文件", str(ctx.exception))
        self.assertEqual(self.db.get_download(dl_id)["status"], "failed")

    def test_download_rows_flags_missing_file(self):
        missing = os.path.join(self.tmp, "missing.7z")
        existing = os.path.join(self.tmp, "exists.7z")
        with open(existing, "wb") as f:
            f.write(b"7z\xbc\xaf\x27\x1c")
        self.make_download(missing)
        self.make_download(existing)
        rows = {r["path"]: r for r in self.service.download_rows()}
        self.assertTrue(rows[missing]["file_missing"])
        self.assertFalse(rows[existing]["file_missing"])

    # ---------- 解压入口 ----------
    def test_extract_missing_file(self):
        with self.assertRaises(archive.ArchiveError) as ctx:
            archive.extract(os.path.join(self.tmp, "nope.7z"), os.path.join(self.tmp, "out"))
        self.assertIn("不存在", str(ctx.exception))

    def test_extract_zero_byte(self):
        empty = os.path.join(self.tmp, "zero.7z")
        open(empty, "wb").close()
        with self.assertRaises(archive.ArchiveError) as ctx:
            archive.extract(empty, os.path.join(self.tmp, "out"))
        self.assertIn("空文件", str(ctx.exception))

    def test_extract_zip_ok(self):
        import zipfile
        zpath = os.path.join(self.tmp, "ok.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("r6/scripts/a.reds", "// hi")
        dest = os.path.join(self.tmp, "unz")
        count = archive.extract(zpath, dest)
        self.assertEqual(count, 1)
        self.assertTrue(os.path.isfile(os.path.join(dest, "r6", "scripts", "a.reds")))

    @unittest.skipUnless(archive.find_7zip(), "本机没有 7-Zip，跳过 7z 用例")
    def test_extract_7z_with_spaces_in_names(self):
        """复现现场：文件名/目标路径都带空格时也能正常解压。"""
        seven = archive.find_7zip()
        src = os.path.join(self.tmp, "src dir")
        os.makedirs(src, exist_ok=True)
        with open(os.path.join(src, "readme.txt"), "w", encoding="utf-8") as f:
            f.write("hello")
        archive_path = os.path.join(
            self.tmp, "4392-44747-1.62 Transparency fix-4392-1-0-1685006703.7z")
        subprocess.run([seven, "a", "-t7z", archive_path,
                        os.path.join(src, "readme.txt")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        self.assertTrue(os.path.isfile(archive_path))
        dest = os.path.join(self.tmp, "out dir with space")
        count = archive.extract(archive_path, dest)
        self.assertEqual(count, 1)
        self.assertTrue(os.path.isfile(os.path.join(dest, "readme.txt")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
