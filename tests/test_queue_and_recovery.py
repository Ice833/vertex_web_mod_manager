"""队列调度与崩溃恢复测试。"""
import json
import os
import sys
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.downloads import DownloadManager  # noqa: E402
from core.install import deploy as deploy_mod  # noqa: E402


class FakeService:
    def __init__(self, db):
        self.db = db
        self.client = None
        self.account = None

    def download_concurrency(self):
        return 4


class QueueTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))

    def tearDown(self):
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_authorizing_job_does_not_block_queue(self):
        first = self.db.new_download(107, 168615, "auto")
        second = self.db.new_download(790, 1, "auto")
        self.db.update_download(first, status="authorizing")
        svc = FakeService(self.db)
        svc.account = {"is_premium": True}          # Premium：排队任务可直接抢占
        manager = DownloadManager(svc)
        job = manager._claim_job()
        self.assertIsNotNone(job)
        self.assertEqual(job["id"], second, "等待授权的任务不应阻塞后面排队的任务")

    def test_free_account_queued_jobs_become_authorizing(self):
        """免费账号：worker 扫到 queued 任务会把它转成「等待网页授权」。"""
        job_id = self.db.new_download(790, 1, "auto")
        manager = DownloadManager(FakeService(self.db))
        self.assertIsNone(manager._claim_job())
        self.assertEqual(self.db.get_download(job_id)["status"], "authorizing")

    def test_stale_authorizing_job_times_out(self):
        job_id = self.db.new_download(107, 168615, "auto")
        self.db.update_download(job_id, status="authorizing")
        self.db._exec("UPDATE download SET updated_at=? WHERE id=?",
                      ("2020-01-01T00:00:00+00:00", job_id))
        manager = DownloadManager(FakeService(self.db))
        self.assertIsNone(manager._claim_job())
        row = self.db.get_download(job_id)
        self.assertEqual(row["status"], "failed")
        self.assertIn("超时", row["error"])

    def test_authorized_jobs_take_priority(self):
        old_queued = self.db.new_download(1, 1, "auto")
        authorized = self.db.new_download(2, 2, "auto")
        self.db.update_download(authorized, status="authorized",
                                auth_key="k", auth_expires=9999999999)
        manager = DownloadManager(FakeService(self.db))
        job = manager._claim_job()
        self.assertEqual(job["id"], authorized, "已授权的任务应优先，避免授权过期")

    def test_retry_resumes_part_by_default(self):
        job_id = self.db.new_download(3, 3, "auto")
        part = os.path.join(paths.downloads_dir(), "m3-f3.part")
        with open(part, "wb") as f:
            f.write(b"half-downloaded")
        self.db.update_download(job_id, status="failed", error="网络中断，已自动重试 6 次仍失败",
                                auth_key="k", auth_expires=123)
        manager = DownloadManager(FakeService(self.db))
        manager.retry(job_id)
        self.assertTrue(os.path.exists(part), "网络中断重试应保留残片继续续传")
        row = self.db.get_download(job_id)
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["auth_key"], "")

    def test_retry_discards_corrupt_part(self):
        job_id = self.db.new_download(4, 4, "auto")
        part = os.path.join(paths.downloads_dir(), "m4-f4.part")
        with open(part, "wb") as f:
            f.write(b"corrupt")
        self.db.update_download(job_id, status="failed", error="压缩包校验失败：bad-crc")
        manager = DownloadManager(FakeService(self.db))
        manager.retry(job_id)
        self.assertFalse(os.path.exists(part), "坏包必须丢弃残片重下")

    def test_nxm_matches_queued_job(self):
        job_id = self.db.new_download(107, 168615, "auto")   # 还没轮到下载，仍在 queued
        manager = DownloadManager(FakeService(self.db))
        result = manager.handle_nxm(
            "nxm://cyberpunk2077/mods/107/files/168615?key=K&expires=9999999999&user_id=1")
        self.assertEqual(result["download_id"], job_id)
        self.assertEqual(self.db.get_download(job_id)["status"], "authorized")

    def test_claim_is_atomic(self):
        """4 个 worker 抢同一个任务，只能有一个成功。"""
        job_id = self.db.new_download(9, 900, "auto")
        results = [self.db.claim_download(job_id) for _ in range(4)]
        self.assertEqual(results.count(True), 1, "同一个任务不能被重复抢占")

    def test_worker_pool_starts_and_concurrency_configurable(self):
        manager = DownloadManager(FakeService(self.db))
        self.assertEqual(manager.set_concurrency(9), 6, "上限 6")
        self.assertEqual(manager.set_concurrency(0), 1, "下限 1")
        manager.start()
        try:
            self.assertEqual(len(manager._threads), 6, "线程池固定 6 个槽位")
            self.assertEqual(manager.concurrency, 4, "启动时从设置读取默认并发")
        finally:
            manager.stop()


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.game = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.game, "r6", "scripts"))
        self.original = os.path.join(self.game, "r6", "scripts", "keep.reds")
        with open(self.original, "w", encoding="utf-8") as f:
            f.write("original")
        self.db = DB(os.path.join(self.tmp, "app.db"))

    def tearDown(self):
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_recover_pending_rolls_back_partial_deploy(self):
        # 模拟：部署写到一半进程被杀
        target = os.path.join(self.game, "r6", "scripts", "new.reds")
        with open(target, "w", encoding="utf-8") as f:
            f.write("half-written")
        backup_dir = os.path.join(paths.backups_dir(), "77")
        os.makedirs(backup_dir, exist_ok=True)
        backup = os.path.join(backup_dir, "r6__scripts__keep.reds")
        import shutil
        shutil.copy2(self.original, backup)          # 备份的是原始内容
        with open(self.original, "w", encoding="utf-8") as f:
            f.write("modded")                        # 原文件已被 mod 覆盖

        install_id = self.db.new_install(107, 1, "crash-mod", "1.0", "legacy",
                                         self.tmp, self.game)
        self.db.update_install(install_id, status="deploying")

        journal = os.path.join(paths.manifests_dir(), f"{install_id}.journal")
        with open(journal, "w", encoding="utf-8") as f:
            f.write(json.dumps({"dst": target, "backup": "",
                                "rel": "r6/scripts/new.reds"}) + "\n")
            f.write(json.dumps({"dst": self.original, "backup": backup,
                                "rel": "r6/scripts/keep.reds"}) + "\n")
        manifest = os.path.join(paths.manifests_dir(), f"{install_id}.json")
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump({"install_id": install_id, "game_path": self.game,
                       "status": "deploying", "files": []}, f)

        recovered = deploy_mod.recover_pending(self.db, self.game)
        self.assertEqual(recovered, [install_id])
        self.assertFalse(os.path.exists(target), "半途写入的文件应被删除")
        with open(self.original, encoding="utf-8") as f:
            self.assertEqual(f.read(), "original", "被覆盖的原文件应还原")
        self.assertEqual(self.db.get_install(install_id)["status"], "rolled_back")
        self.assertFalse(os.path.exists(manifest))


if __name__ == "__main__":
    unittest.main(verbosity=2)
