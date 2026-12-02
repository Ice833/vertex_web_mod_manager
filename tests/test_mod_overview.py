"""统一模组总览 + 批量操作 测试。"""
import os
import shutil
import sys
import unittest
import uuid
import zipfile

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.service import Service  # noqa: E402


def gql_file(file_id, category="MAIN", primary=1):
    return {"fileId": file_id, "name": f"file{file_id}", "category": category,
            "size": 10, "sizeInBytes": "10240", "version": "1.0",
            "date": 1700000000, "primary": primary, "detectedFileExtension": "zip"}


class FakeClient:
    def __init__(self, files_by_mod):
        self.files_by_mod = files_by_mod

    def mod_files_batch(self, mod_ids, game_id=None, chunk=40, progress=None):
        return {int(m): list(self.files_by_mod.get(int(m), [])) for m in mod_ids}

    def mod_files_graphql(self, mod_id, game_id=None):
        return list(self.files_by_mod.get(int(mod_id), []))

    def batch_mod_details(self, mod_ids, game_id=None):
        found, missing = {}, []
        for mid in mod_ids:
            if int(mid) in self.files_by_mod:
                found[int(mid)] = {"modId": int(mid), "name": f"mod{mid}",
                                   "author": "t", "category": "Miscellaneous",
                                   "version": "1.0", "downloads": 1, "endorsements": 0,
                                   "adultContent": False, "summary": "",
                                   "updatedAt": "2026-01-01T00:00:00Z",
                                   "uploader": {"name": "t"}}
            else:
                missing.append(int(mid))
        return found, missing


class ModOverviewTest(unittest.TestCase):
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

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_mod(self, mod_id, name, version="1.0", tracked=True):
        self.db.upsert_mod({"mod_id": mod_id, "name": name, "author": "作者",
                            "category": "Clothing", "version": version,
                            "downloads": 10, "endorsements": 1,
                            "adult": False, "summary": "", "url": "",
                            "updated_at": "2026-01-01T00:00:00Z"})
        if tracked:
            current = list(self.db.get_tracked_ids()) + [mod_id]
            self.db.apply_tracked(current)

    def add_deployed_install(self, mod_id, version="1.0"):
        iid = self.db.new_install(mod_id, mod_id * 10, "m", version, "legacy",
                                  self.tmp, self.game_path)
        self.db.update_install(iid, status="deployed", files_count=3,
                               deployed_at="2026-01-01T00:00:00Z")
        return iid

    def make_zip(self, name, entries):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    # ---------- 总览 ----------
    def test_overview_states_and_counts(self):
        self.add_mod(1, "未下载的mod")
        self.add_mod(2, "下载中的mod")
        self.add_mod(3, "待安装的mod")
        self.add_mod(4, "已安装的mod")
        dl = self.db.new_download(2, 20, "auto")
        self.db.update_download(dl, status="downloading", bytes_done=5, bytes_total=10)
        z = self.make_zip("a.zip", {"archive/pc/mod/a.archive": b"A"})
        dl2 = self.db.new_download(3, 30, "auto")
        self.db.update_download(dl2, status="done", path=z)
        self.add_deployed_install(4, version="0.9")
        self.db.apply_tracked([1, 2, 3, 4, 5])   # 5 只有追踪、没有详情 → hidden

        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertEqual(rows[1]["state"], "not_downloaded")
        self.assertEqual(rows[2]["state"], "downloading")
        self.assertEqual(rows[2]["downloads"]["active"], 1)
        self.assertEqual(rows[3]["state"], "ready_install")
        self.assertEqual(rows[3]["downloads"]["done"], 1)
        self.assertEqual(rows[4]["state"], "installed")
        self.assertEqual(rows[4]["install"]["installed_version"], "0.9")
        self.assertTrue(rows[4]["update_available"], "已装 0.9，最新 1.0")
        self.assertEqual(rows[4]["install"]["files_count"], 3)
        self.assertEqual(rows[5]["state"], "hidden")
        # 快捷三分类
        self.assertEqual(rows[1]["bucket"], "not_installed")
        self.assertEqual(rows[2]["bucket"], "not_installed")
        self.assertEqual(rows[3]["bucket"], "downloaded")
        self.assertEqual(rows[4]["bucket"], "installed")

    def test_overview_batch_download(self):
        self.add_mod(11, "mod11")
        self.service.client = FakeClient({11: [gql_file(1101), gql_file(1102, "OPTIONAL", primary=0)]})
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertEqual(rows[11]["state"], "not_downloaded")
        result = self.service.batch_mod_action("download", [11])
        self.assertEqual(len(result["added"]), 1, "默认下载主文件")
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertEqual(rows[11]["downloads"]["active"], 1)

    def test_batch_install_deploys_and_cleans_downloads(self):
        self.add_mod(21, "mod21")
        z = self.make_zip("b.zip", {"archive/pc/mod/b.archive": b"B"})
        dl = self.db.new_download(21, 210, "auto")
        self.db.update_download(dl, status="done", path=z)
        result = self.service.batch_mod_action("install", [21])
        self.assertEqual(len(result["details"]), 1)
        self.assertEqual(result["details"][0]["status"], "done")
        self.assertTrue(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "b.archive")))
        self.assertIsNone(self.db.get_download(dl), "装完应清掉下载记录")
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertTrue(rows[21]["install"]["installed"])

    def test_batch_install_skips_without_done_downloads(self):
        self.add_mod(22, "mod22")
        result = self.service.batch_mod_action("install", [22])
        self.assertEqual(result["details"][0]["status"], "skip")

    def test_batch_uninstall_removes_installed(self):
        self.add_mod(23, "mod23")
        z = self.make_zip("c.zip", {"archive/pc/mod/c.archive": b"C"})
        dl = self.db.new_download(23, 230, "auto")
        self.db.update_download(dl, status="done", path=z)
        self.service.batch_mod_action("install", [23])
        result = self.service.batch_mod_action("uninstall", [23])
        self.assertEqual(result["details"][0]["status"], "done")
        self.assertFalse(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "c.archive")))
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertFalse(rows[23]["install"]["installed"])

    def test_batch_clean_downloads(self):
        self.add_mod(24, "mod24")
        dl1 = self.db.new_download(24, 240, "auto")
        dl2 = self.db.new_download(24, 241, "auto")
        self.db.update_download(dl2, status="failed", error="x")
        result = self.service.batch_mod_action("clean-downloads", [24])
        self.assertEqual(result["removed"], 2)
        self.assertIsNone(self.db.get_download(dl1))

    def test_overview_detects_missing_files(self):
        """总览页会轻量检查 manifest 文件是否还在磁盘上。"""
        self.add_mod(31, "mod31")
        iid = self.db.new_install(31, 310, "m", "1.0", "legacy", self.tmp, self.game_path)
        self.db.update_install(iid, status="deployed", files_count=2)
        existing = os.path.join(self.game_path, "r6", "scripts", "ok.reds")
        os.makedirs(os.path.dirname(existing), exist_ok=True)
        with open(existing, "wb") as f:
            f.write(b"x")
        missing = os.path.join(self.game_path, "archive", "pc", "mod", "gone.archive")
        self.db.add_manifest(iid, [
            {"rel_path": "r6/scripts/ok.reds", "target_path": existing,
             "size": 1, "sha256": "x", "backup_path": ""},
            {"rel_path": "archive/pc/mod/gone.archive", "target_path": missing,
             "size": 1, "sha256": "y", "backup_path": ""},
        ])
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertEqual(rows[31]["state"], "incomplete")
        self.assertEqual(rows[31]["install"]["missing_files"], 1)
        self.assertEqual(rows[31]["install"]["checked_files"], 2)

        os.makedirs(os.path.dirname(missing), exist_ok=True)
        with open(missing, "wb") as f:
            f.write(b"y")
        rows = {r["mod_id"]: r for r in self.service.mod_overview()}
        self.assertEqual(rows[31]["state"], "installed")
        self.assertEqual(rows[31]["install"]["missing_files"], 0)

    def test_batch_action_requires_selection(self):
        with self.assertRaises(ValueError):
            self.service.batch_mod_action("download", [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
