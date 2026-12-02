"""批量入队 / 并发下载 / 队列清理 的测试。"""
import os
import sys
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.nexus.client import NexusClient  # noqa: E402
from core.service import Service  # noqa: E402


def gql_file(file_id, category="MAIN", name=None, size_bytes=1024, primary=0, date=1600000000):
    return {"fileId": file_id, "name": name or f"file{file_id}", "category": category,
            "size": size_bytes // 1024, "sizeInBytes": str(size_bytes),
            "version": "1.0", "date": date, "primary": primary,
            "detectedFileExtension": "zip"}


class FakeClient:
    """假的 Nexus 客户端：只模拟批量取文件。"""

    def __init__(self, files_by_mod):
        self.files_by_mod = files_by_mod
        self.batch_calls = 0

    def mod_files_batch(self, mod_ids, game_id=None, chunk=40, progress=None):
        self.batch_calls += 1
        out = {}
        for mid in mod_ids:
            out[int(mid)] = self.files_by_mod.get(int(mid), [])
        if progress:
            progress(len(out), len(out), "fake")
        return out

    def mod_files_graphql(self, mod_id, game_id=None):
        return self.files_by_mod.get(int(mod_id), [])

    def mod_files(self, mod_id, game=None):
        return []


class BatchFeaturesTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.service = Service(self.db)
        self.files = {
            101: [gql_file(1001, "ARCHIVED"), gql_file(1002, "MAIN", size_bytes=2048)],
            102: [],
            103: [gql_file(1031, "MAIN", "Main A", 4096), gql_file(1032, "OPTIONAL")],
        }
        self.client = FakeClient(self.files)
        self.service.client = self.client
        self.service.account = {"is_premium": False}

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 纯函数 ----------
    def test_pick_main_file_prefers_main(self):
        files = [{"file_id": 1, "category_name": "ARCHIVED", "is_primary": 0,
                  "uploaded_time": "2024-01-01"},
                 {"file_id": 2, "category_name": "MAIN", "is_primary": 0,
                  "uploaded_time": "2023-01-01"}]
        self.assertEqual(NexusClient.pick_main_file(files)["file_id"], 2)

    def test_pick_main_file_prefers_primary(self):
        files = [{"file_id": 1, "category_name": "MAIN", "is_primary": 0,
                  "uploaded_time": "2024-01-01"},
                 {"file_id": 2, "category_name": "OLD_VERSION", "is_primary": 1,
                  "uploaded_time": "2023-01-01"}]
        self.assertEqual(NexusClient.pick_main_file(files)["file_id"], 2)

    def test_pick_main_file_same_category_newest(self):
        files = [{"file_id": 1, "category_name": "MAIN", "is_primary": 0,
                  "uploaded_time": "2023-01-01"},
                 {"file_id": 2, "category_name": "MAIN", "is_primary": 0,
                  "uploaded_time": "2025-06-01"}]
        self.assertEqual(NexusClient.pick_main_file(files)["file_id"], 2)

    def test_normalize_file(self):
        row = NexusClient.normalize_file(7, gql_file(77, "MAIN", "Cool", 3 * 1024 * 1024))
        self.assertEqual(row["file_id"], 77)
        self.assertEqual(row["category_name"], "MAIN")
        self.assertEqual(row["size_kb"], 3072.0)
        self.assertEqual(row["file_name"], "Cool.zip")
        self.assertTrue(row["uploaded_time"].startswith("2020-09-13"))

    # ---------- 批量入队 ----------
    def test_batch_enqueue_adds_and_skips(self):
        result = self.service.enqueue_downloads_batch([101, 102, 103])
        self.assertEqual(len(result["added"]), 2)
        self.assertEqual([s["mod_id"] for s in result["skipped"]], [102])
        # 入队的是各 mod 的主文件
        jobs = {j["mod_id"]: j["file_id"] for j in self.db.list_downloads()}
        self.assertEqual(jobs[101], 1002)
        self.assertEqual(jobs[103], 1031)

    def test_batch_enqueue_is_idempotent(self):
        self.service.enqueue_downloads_batch([101, 103])
        again = self.service.enqueue_downloads_batch([101, 103])
        self.assertEqual(len(again["added"]), 0)
        self.assertEqual(len(again["skipped"]), 2)
        self.assertTrue(all("已经在下载队列中" in s["reason"] for s in again["skipped"]))

    def test_batch_enqueue_reuses_cache(self):
        self.service.enqueue_downloads_batch([101, 103])
        calls_after_first = self.client.batch_calls
        # 清空队列后再入队：文件列表应走缓存，不再请求 Nexus
        self.db._exec("DELETE FROM download")
        self.service.enqueue_downloads_batch([101, 103])
        self.assertEqual(self.client.batch_calls, calls_after_first,
                         "第二次入队不应再请求文件列表")

    def test_batch_enqueue_reports_progress(self):
        seen = []

        def progress(current, total, message):
            seen.append((current, total, message))

        self.service.enqueue_downloads_batch([101, 102, 103], progress=progress)
        self.assertTrue(seen)
        self.assertTrue(any("队列" in (s[2] or "") for s in seen))

    # ---------- 队列清理 ----------
    def test_prune_removes_installed_done_records(self):
        dl_id = self.db.new_download(101, 1002, "auto")
        self.db.update_download(dl_id, status="done", path="x.zip")
        iid = self.db.new_install(101, 1002, "m", "1.0", "legacy", self.tmp, self.tmp)
        self.db.update_install(iid, status="deployed")
        removed = self.db.prune_downloads()
        self.assertEqual(removed, 1)
        self.assertIsNone(self.db.get_download(dl_id))

    def test_prune_keeps_recent_failures_and_drops_old(self):
        recent = self.db.new_download(102, 1, "auto")
        old = self.db.new_download(102, 2, "auto")
        self.db.update_download(recent, status="failed")
        self.db.update_download(old, status="failed")
        self.db._exec("UPDATE download SET updated_at=? WHERE id=?",
                      ("2020-01-01T00:00:00+00:00", old))
        removed = self.db.prune_downloads(keep_hours=24)
        self.assertEqual(removed, 1)
        self.assertIsNotNone(self.db.get_download(recent))
        self.assertIsNone(self.db.get_download(old))

    def test_prune_keep_done_clears_all_done(self):
        dl_id = self.db.new_download(103, 3, "auto")
        self.db.update_download(dl_id, status="done", path="y.zip")
        removed = self.db.prune_downloads(keep_done=True)
        self.assertEqual(removed, 1)
        self.assertIsNone(self.db.get_download(dl_id))

    def test_batch_action_remove_and_retry(self):
        a = self.db.new_download(101, 1, "auto")
        b = self.db.new_download(102, 2, "auto")
        self.db.update_download(a, status="failed", error="x")
        self.service.batch_action("retry", [a])
        self.assertEqual(self.db.get_download(a)["status"], "queued")
        self.assertEqual(self.service.batch_action("remove", [a, b])["affected"], 2)
        self.assertIsNone(self.db.get_download(a))

    def test_concurrency_setting_persists(self):
        self.assertEqual(self.service.set_download_concurrency(4), 4)
        self.assertEqual(self.service.download_concurrency(), 4)
        self.assertEqual(self.service.downloads.concurrency, 4)
        self.assertEqual(self.service.set_download_concurrency(99), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
