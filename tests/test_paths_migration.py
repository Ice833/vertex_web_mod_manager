"""数据目录选择与 Store Python 迁移测试。"""
import os
import shutil
import sys
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)

from core import paths  # noqa: E402
from core.db import DB  # noqa: E402


class PathSelectionTest(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in
                      ("CPMGR_HOME", "CPMGR_FORCE_PACKAGED")}

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_home_override_wins(self):
        os.environ["CPMGR_HOME"] = r"C:\tmp\cpmgr-test-home"
        os.environ.pop("CPMGR_FORCE_PACKAGED", None)
        self.assertEqual(paths.data_root(), r"C:\tmp\cpmgr-test-home")

    def test_packaged_python_uses_project_data_dir(self):
        os.environ.pop("CPMGR_HOME", None)
        os.environ["CPMGR_FORCE_PACKAGED"] = "1"
        root = paths.data_root()
        self.assertEqual(os.path.normcase(root),
                         os.path.normcase(os.path.join(paths.project_dir(), "data")))
        self.assertNotIn("appdata", root.lower(),
                         "Store Python 下不能再用 %LOCALAPPDATA%（会被重定向）")

    def test_non_packaged_uses_localappdata(self):
        os.environ.pop("CPMGR_HOME", None)
        os.environ.pop("CPMGR_FORCE_PACKAGED", None)
        old_bind = paths.is_packaged_python
        old_project = paths.project_dir
        # 用一个没有 data\app.db 的项目目录模拟"普通 Python 首次运行"
        fake_project = os.path.join(PROJ, "tests", "_fake_project_" + uuid.uuid4().hex[:6])
        os.makedirs(fake_project, exist_ok=True)
        paths.is_packaged_python = lambda: False
        paths.project_dir = lambda: fake_project
        try:
            root = paths.data_root()
        finally:
            paths.is_packaged_python = old_bind
            paths.project_dir = old_project
            shutil.rmtree(fake_project, ignore_errors=True)
        self.assertTrue(root.endswith(paths.APP_NAME))
        self.assertIn("appdata", root.lower())

    def test_keeps_using_project_data_when_present(self):
        """曾经用 Store Python 建过项目 data\\，换回普通 Python 也应继续沿用。"""
        os.environ.pop("CPMGR_HOME", None)
        os.environ.pop("CPMGR_FORCE_PACKAGED", None)
        fake_project = os.path.join(PROJ, "tests", "_fake_project_" + uuid.uuid4().hex[:6])
        os.makedirs(os.path.join(fake_project, "data"), exist_ok=True)
        with open(os.path.join(fake_project, "data", "app.db"), "wb") as f:
            f.write(b"")
        old_bind = paths.is_packaged_python
        old_project = paths.project_dir
        paths.is_packaged_python = lambda: False
        paths.project_dir = lambda: fake_project
        try:
            root = paths.data_root()
        finally:
            paths.is_packaged_python = old_bind
            paths.project_dir = old_project
            shutil.rmtree(fake_project, ignore_errors=True)
        self.assertEqual(os.path.normcase(root),
                         os.path.normcase(os.path.join(fake_project, "data")))


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.legacy = os.path.join(self.tmp, "legacy", paths.APP_NAME)
        self.target = os.path.join(self.tmp, "project", "data")
        os.makedirs(os.path.join(self.legacy, "downloads"), exist_ok=True)
        os.makedirs(os.path.join(self.legacy, "logs"), exist_ok=True)
        self.archive = os.path.join(self.legacy, "downloads", "1-2-test.zip")
        with open(self.archive, "wb") as f:
            f.write(b"PK\x03\x04data")

        # 造一个带旧绝对路径的数据库
        db = DB(os.path.join(self.legacy, "app.db"))
        dl = db.new_download(4392, 44747, "auto")
        db.update_download(dl, status="done",
                           path=os.path.join(self.legacy, "downloads", "1-2-test.zip"))
        iid = db.new_install(1, 2, "m", "1.0", "legacy",
                             os.path.join(self.legacy, "staging", "dl1"),
                             r"C:\Program Files (x86)\Steam\...\Cyberpunk 2077")
        db.add_backup(iid, "C:/game/x.archive",
                      os.path.join(self.legacy, "backups", "1", "x.archive"))
        db.add_manifest(iid, [{"rel_path": "r6/scripts/a.reds",
                               "target_path": r"C:\game\r6\scripts\a.reds",
                               "size": 1, "sha256": "x",
                               "backup_path": os.path.join(self.legacy, "backups", "1", "a.reds")}])
        db.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_migrate_moves_data_and_rewrites_db_paths(self):
        result = paths.migrate_legacy(self.legacy, self.target)
        self.assertTrue(result["migrated"])
        self.assertEqual(result["mode"], "move")
        self.assertTrue(os.path.isfile(os.path.join(self.target, "downloads", "1-2-test.zip")))
        self.assertTrue(os.path.isfile(os.path.join(self.target, ".migrated")))
        self.assertFalse(os.path.isdir(self.legacy), "全部搬成功后旧目录应移除")

        db = DB(os.path.join(self.target, "app.db"))
        try:
            job = db.get_download(1)
            self.assertTrue(job["path"].startswith(self.target), job["path"])
            self.assertNotIn(self.legacy, job["path"])
            inst = db.get_install(1)
            self.assertTrue(inst["staging_path"].startswith(self.target))
            # 游戏目录路径不能被改写
            self.assertTrue(inst["game_path"].lower().startswith("c:\\program files"))
            rows = db.list_manifest(1)
            self.assertTrue(rows[0]["backup_path"].startswith(self.target))
            self.assertEqual(rows[0]["target_path"], r"C:\game\r6\scripts\a.reds")
        finally:
            db.close()

    def test_migrate_falls_back_to_copy_and_keeps_legacy_on_failure(self):
        """rename 失败时复制；复制也失败的项目保留在原处，不丢数据。"""
        import core.paths as paths_mod
        original_move = paths_mod._move_path
        original_copytree = shutil.copytree

        def fail_move(src, dst):
            if os.path.basename(src) == "downloads":
                raise OSError("simulated rename failure")
            return original_move(src, dst)

        def fail_copytree(src, dst, **kw):
            raise OSError("simulated copy failure")

        paths_mod._move_path = fail_move
        shutil.copytree = fail_copytree
        try:
            result = paths.migrate_legacy(self.legacy, self.target)
        finally:
            paths_mod._move_path = original_move
            shutil.copytree = original_copytree
        self.assertTrue(result["migrated"])
        self.assertEqual(result["mode"], "partial")
        self.assertTrue(any("downloads" in f for f in result["failed"]))
        self.assertTrue(os.path.isfile(os.path.join(self.target, "app.db")),
                        "小文件应已搬过去")
        self.assertTrue(os.path.isdir(self.legacy), "有失败项时旧目录必须保留")
        self.assertTrue(os.path.isfile(os.path.join(self.legacy, "downloads", "1-2-test.zip")))

    def test_migrate_skips_when_target_not_empty(self):
        os.makedirs(self.target, exist_ok=True)
        with open(os.path.join(self.target, "exists.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        result = paths.migrate_legacy(self.legacy, self.target)
        self.assertFalse(result["migrated"])
        self.assertEqual(result["reason"], "target-not-empty")

    def test_migrate_skips_without_legacy(self):
        result = paths.migrate_legacy(os.path.join(self.tmp, "nope"), self.target)
        self.assertFalse(result["migrated"])
        self.assertEqual(result["reason"], "no-legacy")

    def test_migrate_same_path(self):
        result = paths.migrate_legacy(self.target, self.target)
        self.assertFalse(result["migrated"])


class MigrateIfNeededTest(unittest.TestCase):
    """首次启动自动迁移（普通 Python 从 Store 包缓存接数据 / Store Python 搬到项目 data）。"""

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in
                      ("CPMGR_HOME", "CPMGR_FORCE_PACKAGED", "LOCALAPPDATA")}
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        os.environ.pop("CPMGR_HOME", None)
        self.old_project = paths.project_dir
        self.old_packaged = paths.is_packaged_python

    def tearDown(self):
        paths.project_dir = self.old_project
        paths.is_packaged_python = self.old_packaged
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_legacy(self, root):
        os.makedirs(os.path.join(root, "downloads"), exist_ok=True)
        db = DB(os.path.join(root, "app.db"))
        dl = db.new_download(1, 2, "auto")
        db.update_download(dl, status="done",
                           path=os.path.join(root, "downloads", "a.zip"))
        db.close()
        with open(os.path.join(root, "downloads", "a.zip"), "wb") as f:
            f.write(b"PK\x03\x04")

    def test_non_packaged_migrates_from_store_package_cache(self):
        local = os.path.join(self.tmp, "LocalAppData")
        os.makedirs(local)
        os.environ["LOCALAPPDATA"] = local
        os.environ.pop("CPMGR_FORCE_PACKAGED", None)
        pkg_root = os.path.join(
            local, "Packages",
            "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0",
            "LocalCache", "Local", paths.APP_NAME)
        self._make_legacy(pkg_root)
        fake_project = os.path.join(self.tmp, "proj")
        os.makedirs(fake_project)
        paths.project_dir = lambda: fake_project
        paths.is_packaged_python = lambda: False

        result = paths.migrate_if_needed()
        self.assertTrue(result.get("migrated"))
        target = os.path.join(local, paths.APP_NAME)
        self.assertTrue(os.path.isfile(os.path.join(target, "app.db")))
        self.assertTrue(os.path.isfile(os.path.join(target, "downloads", "a.zip")))
        self.assertIn("packages", result["legacy"].lower())

    def test_packaged_migrates_to_project_data(self):
        local = os.path.join(self.tmp, "LocalAppData")
        os.makedirs(local)
        os.environ["LOCALAPPDATA"] = local
        os.environ["CPMGR_FORCE_PACKAGED"] = "1"
        self._make_legacy(os.path.join(local, paths.APP_NAME))
        fake_project = os.path.join(self.tmp, "proj")
        os.makedirs(fake_project)
        paths.project_dir = lambda: fake_project

        result = paths.migrate_if_needed()
        self.assertTrue(result.get("migrated"))
        self.assertTrue(os.path.isfile(os.path.join(fake_project, "data", "app.db")))

    def test_skips_when_target_already_has_data(self):
        local = os.path.join(self.tmp, "LocalAppData")
        target = os.path.join(local, paths.APP_NAME)
        os.makedirs(target, exist_ok=True)
        with open(os.path.join(target, "app.db"), "wb") as f:
            f.write(b"")
        os.environ["LOCALAPPDATA"] = local
        os.environ.pop("CPMGR_FORCE_PACKAGED", None)
        paths.project_dir = lambda: os.path.join(self.tmp, "proj2")
        paths.is_packaged_python = lambda: False
        result = paths.migrate_if_needed()
        self.assertFalse(result.get("migrated"))
        self.assertEqual(result.get("reason"), "target-has-data")


if __name__ == "__main__":
    unittest.main(verbosity=2)
