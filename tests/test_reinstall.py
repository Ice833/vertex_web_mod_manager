"""卸载后从本地压缩包重新安装 / 卸载失败重试 测试。"""
import os
import shutil
import sys
import unittest
import uuid
import zipfile
from unittest import mock

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.service import Service  # noqa: E402
from core.install import deploy as deploy_mod  # noqa: E402


class ReinstallTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.game_path = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.game_path, "bin", "x64"), exist_ok=True)
        with open(os.path.join(self.game_path, "bin", "x64", "Cyberpunk2077.exe"), "wb") as f:
            f.write(b"MZ")
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.service = Service(self.db)
        self.service.game = {"path": self.game_path, "exists": True,
                             "version": "2.5", "writable": True, "redmod": False}
        self.dl_dir = paths.downloads_dir()
        os.makedirs(self.dl_dir, exist_ok=True)

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_zip(self, name, entries):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    def add_mod(self, mod_id, name="m"):
        self.db.upsert_mod({"mod_id": mod_id, "name": name, "author": "t",
                            "category": "Clothing", "version": "1.0",
                            "downloads": 1, "endorsements": 0, "adult": False,
                            "summary": "", "url": "",
                            "updated_at": "2026-01-01T00:00:00Z"})

    def test_analyze_records_archives_and_reinstall_works(self):
        self.add_mod(7001, "Reinstall Mod")
        archive = self.make_zip("a.zip", {"archive/pc/mod/r.archive": b"R"})
        dl = self.db.new_download(7001, 70010, "auto")
        self.db.update_download(dl, status="done", path=archive)

        analysis = self.service.analyze_downloads([dl])
        iid = analysis["install_id"]
        self.assertEqual(self.db.list_install_archives(iid), [archive])
        self.service.deploy_install(iid)
        game_file = os.path.join(self.game_path, "archive", "pc", "mod", "r.archive")
        self.assertTrue(os.path.isfile(game_file))

        result = deploy_mod.uninstall(self.db, iid)
        self.assertEqual(result.get("partial"), None)
        self.assertFalse(os.path.isfile(game_file))
        self.assertIsNone(self.db.get_download(dl), "部署后下载记录已清")

        # 卸载后再「重新安装」应直接用本地压缩包
        again = self.service.reinstall_mod(7001)
        self.assertTrue(os.path.isfile(game_file))
        self.assertGreater(again.get("files", 0), 0)
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertTrue(rows[7001]["install"]["installed"])

    def test_reinstall_falls_back_to_download_dir_prefix(self):
        """老安装没有 install_archive 记录时，按 "<mod_id>-" 前缀扫描下载目录。"""
        self.add_mod(7002, "Legacy Mod")
        legacy_zip = os.path.join(self.dl_dir, "7002-8801-legacy_mod.zip")
        with zipfile.ZipFile(legacy_zip, "w") as zf:
            zf.writestr("archive/pc/mod/legacy.archive", b"L")
        self.db.new_install(7002, 8801, "Legacy Mod", "1.0", "legacy",
                            self.tmp, self.game_path)
        # 把状态改成 removed，模拟"装过又卸了"
        inst = list(self.db.list_installs())[-1]
        self.db.update_install(inst["id"], status="removed")

        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertTrue(rows[7002]["reinstall_available"])
        result = self.service.reinstall_mod(7002)
        self.assertTrue(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "legacy.archive")))
        self.assertGreater(result.get("files", 0), 0)

    def test_reinstall_without_local_archive_raises(self):
        self.add_mod(7003, "No Archive")
        with self.assertRaises(ValueError) as ctx:
            self.service.reinstall_mod(7003)
        self.assertIn("重新下载", str(ctx.exception))

    def test_overview_marks_reinstall_available(self):
        self.add_mod(7004, "A")
        self.add_mod(7005, "B")
        self.db.apply_tracked([7004, 7005])
        archive = self.make_zip("b.zip", {"archive/pc/mod/x.archive": b"X"})
        iid = self.db.new_install(7004, 1, "A", "1.0", "legacy", self.tmp, self.game_path)
        self.db.add_install_archives(iid, [archive])
        self.db.update_install(iid, status="removed")
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertTrue(rows[7004]["reinstall_available"])
        self.assertFalse(rows[7005]["reinstall_available"])

    def test_uninstall_retries_uninstall_failed_install(self):
        self.add_mod(7006, "Broken Uninstall")
        archive = self.make_zip("c.zip", {"archive/pc/mod/c.archive": b"C"})
        dl = self.db.new_download(7006, 70060, "auto")
        self.db.update_download(dl, status="done", path=archive)
        analysis = self.service.analyze_downloads([dl])
        iid = analysis["install_id"]
        self.service.deploy_install(iid)
        # 模拟上次卸载失败：状态置为 uninstall_failed，文件仍在
        self.db.update_install(iid, status="uninstall_failed")
        result = self.service.batch_mod_action("uninstall", [7006])
        self.assertEqual(result["details"][0]["status"], "done")
        self.assertFalse(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "c.archive")))
        inst = [i for i in self.db.list_installs() if i["id"] == iid][0]
        self.assertEqual(inst["status"], "removed")

    def test_reinstall_with_variants_requires_skip(self):
        self.add_mod(7008, "Variant legacy")
        archive = self.make_zip("v.zip", {
            "PACK/BIG BREAST + BIG BOOTY/archive/pc/mod/x.archive": b"B",
            "PACK/BIG BREAST ONLY/archive/pc/mod/x.archive": b"O",
        })
        iid = self.db.new_install(7008, 1, "Variant legacy", "1.0", "legacy",
                                  self.tmp, self.game_path)
        self.db.add_install_archives(iid, [archive])
        self.db.update_install(iid, status="removed")
        result = self.service.reinstall_mod(7008)
        self.assertTrue(result.get("needs_variant"))
        self.assertIn("BIG BREAST ONLY", result["variants"])

        done = self.service.reinstall_mod(
            7008, skip_variants=["BIG BREAST + BIG BOOTY"])
        self.assertTrue(done.get("files"))
        with open(os.path.join(self.game_path, "archive", "pc", "mod", "x.archive"),
                  "rb") as f:
            self.assertEqual(f.read(), b"O")

    def test_uninstall_locked_file_reported_as_partial(self):
        self.add_mod(7007, "Locked")
        archive = self.make_zip("d.zip", {"archive/pc/mod/d.archive": b"D"})
        dl = self.db.new_download(7007, 70070, "auto")
        self.db.update_download(dl, status="done", path=archive)
        analysis = self.service.analyze_downloads([dl])
        iid = analysis["install_id"]
        self.service.deploy_install(iid)
        with mock.patch.object(deploy_mod, "uninstall",
                               return_value={"partial": True, "removed": 0,
                                             "message": "文件被占用，请先关闭游戏"}):
            result = self.service.batch_mod_action("uninstall", [7007])
        self.assertEqual(result["details"][0]["status"], "partial")
        self.assertIn("关闭游戏", result["errors"][0]["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
