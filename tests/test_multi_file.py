"""一个 mod 下载多个文件 / 合并安装 测试。"""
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
from core.nexus.client import NexusClient  # noqa: E402
from core.service import Service  # noqa: E402
from core.install import deploy as deploy_mod  # noqa: E402


def gql_file(file_id, category="MAIN", name=None, primary=0):
    return {"fileId": file_id, "name": name or f"file{file_id}", "category": category,
            "size": 10, "sizeInBytes": "10240", "version": "1.0",
            "date": 1700000000 + file_id, "primary": primary,
            "detectedFileExtension": "zip"}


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


class MultiFileTest(unittest.TestCase):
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
        self.service.account = {"is_premium": False}

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 文件推荐 ----------
    def test_pick_main_files_multiple_primaries(self):
        files = [gql_file(1, "MAIN", primary=1), gql_file(2, "MAIN", primary=1),
                 gql_file(3, "OPTIONAL")]
        chosen = NexusClient.pick_main_files(files)
        self.assertEqual([f["fileId"] for f in chosen], [2, 1])   # 按上传时间倒序

    def test_pick_main_files_all_main(self):
        files = [gql_file(1, "MAIN"), gql_file(2, "MAIN"), gql_file(3, "ARCHIVED")]
        chosen = NexusClient.pick_main_files(files)
        self.assertEqual({f["fileId"] for f in chosen}, {1, 2})

    def test_pick_main_files_fallback_skips_archived(self):
        files = [gql_file(1, "OPTIONAL"), gql_file(2, "OLD_VERSION")]
        chosen = NexusClient.pick_main_files(files)
        self.assertEqual([f["fileId"] for f in chosen], [1])

    # ---------- 批量入队多个文件 ----------
    def test_batch_enqueue_multiple_files(self):
        self.service.client = FakeClient({
            201: [gql_file(2001, "MAIN"), gql_file(2002, "MAIN"), gql_file(2003, "ARCHIVED")],
            202: [gql_file(2101, "MAIN")],
        })
        result = self.service.enqueue_downloads_batch([201, 202])
        self.assertEqual(len(result["added"]), 3, "201 的两个主文件 + 202 的一个")
        jobs = {j["file_id"] for j in self.db.list_downloads()}
        self.assertEqual(jobs, {2001, 2002, 2101})

    def test_batch_enqueue_dedupes_per_file(self):
        self.service.client = FakeClient({
            201: [gql_file(2001, "MAIN"), gql_file(2002, "MAIN")],
        })
        self.service.enqueue_downloads_batch([201])
        again = self.service.enqueue_downloads_batch([201])
        self.assertEqual(again["added"], [])
        self.assertEqual(again["skipped"][0]["mod_id"], 201)

    # ---------- 合并安装 ----------
    def _make_zip(self, name, entries):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    def _done_download(self, mod_id, file_id, archive_path):
        dl = self.db.new_download(mod_id, file_id, "auto")
        self.db.update_download(dl, status="done", path=archive_path)
        return dl

    def test_analyze_merges_multiple_files_into_one_install(self):
        z1 = self._make_zip("part1.zip", {"archive/pc/mod/a.archive": b"AAA"})
        z2 = self._make_zip("part2.zip", {"r6/tweaks/b.yaml": b"- x"})
        dl1 = self._done_download(301, 3001, z1)
        dl2 = self._done_download(301, 3002, z2)
        result = self.service.analyze_downloads([dl1, dl2])
        self.assertEqual(result["download_count"], 2)
        self.assertEqual(result["plan"]["files"], 2)
        iid = result["install_id"]
        self.assertEqual(set(self.db.list_install_downloads(iid)), {dl1, dl2})

        self.service.deploy_install(iid)
        self.assertTrue(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "a.archive")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.game_path, "r6", "tweaks", "b.yaml")))
        self.assertIsNone(self.db.get_download(dl1), "装完应清掉关联下载记录")
        self.assertIsNone(self.db.get_download(dl2))

        # 卸载应把两个文件都删掉
        deploy_mod.uninstall(self.db, iid)
        self.assertFalse(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "a.archive")))
        self.assertFalse(os.path.isfile(os.path.join(
            self.game_path, "r6", "tweaks", "b.yaml")))

    def test_analyze_rejects_mixed_mods(self):
        z1 = self._make_zip("m1.zip", {"archive/pc/mod/a.archive": b"A"})
        z2 = self._make_zip("m2.zip", {"archive/pc/mod/b.archive": b"B"})
        dl1 = self._done_download(401, 4001, z1)
        dl2 = self._done_download(402, 4002, z2)
        with self.assertRaises(ValueError) as ctx:
            self.service.analyze_downloads([dl1, dl2])
        self.assertIn("同一个 mod", str(ctx.exception))

    def test_batch_analyze_groups_by_mod(self):
        z1 = self._make_zip("g1.zip", {"archive/pc/mod/x.archive": b"X"})
        z2 = self._make_zip("g2.zip", {"r6/scripts/x.reds": b"// x"})
        dl1 = self._done_download(501, 5001, z1)
        dl2 = self._done_download(501, 5002, z2)
        z3 = self._make_zip("g3.zip", {"archive/pc/mod/y.archive": b"Y"})
        dl3 = self._done_download(502, 5003, z3)
        result = self.service.batch_analyze([dl1, dl2, dl3])
        self.assertEqual(len(result["results"]), 2, "501 应合并成一个安装")
        counts = {r["mod_id"]: r["download_count"] for r in result["results"]}
        self.assertEqual(counts[501], 2)
        self.assertEqual(counts[502], 1)

    def test_single_analyze_still_works(self):
        z1 = self._make_zip("s1.zip", {"archive/pc/mod/s.archive": b"S"})
        dl1 = self._done_download(601, 6001, z1)
        result = self.service.analyze_download(dl1)
        self.assertEqual(result["download_count"], 1)
        self.assertEqual(result["plan"]["files"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
