"""前置依赖检查 / 一键装前置 / 按 mod ID 安装 测试。"""
import os
import sys
import unittest
import uuid

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import game, paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.nexus.client import NexusClient, NexusError  # noqa: E402
from core.service import Service  # noqa: E402

# 模拟依赖关系：
#   6015 Hyst Atelier Store -> 必需 2987 Virtual Atelier、4198 ArchiveXL
#                            -> 可选 10038 Browser Extension
#   2987 Virtual Atelier    -> 必需 4885 Mod Settings、4198 ArchiveXL
MODS = {
    6015: {"name": "Hyst Atelier Store", "version": "1.30",
           "reqs": [
               {"mod_id": 2987, "name": "Virtual Atelier", "notes": ""},
               {"mod_id": 4198, "name": "ArchiveXL", "notes": "Latest version required"},
               {"mod_id": 10038, "name": "Browser Extension", "notes": "Optional"},
           ]},
    2987: {"name": "Virtual Atelier", "version": "1.6.4",
           "reqs": [
               {"mod_id": 4885, "name": "Mod Settings", "notes": "Latest version required"},
               {"mod_id": 4198, "name": "ArchiveXL", "notes": ""},
           ]},
    4885: {"name": "Mod Settings", "version": "0.2.36", "reqs": []},
    4198: {"name": "ArchiveXL", "version": "1.28.13", "reqs": []},
    10038: {"name": "Browser Extension", "version": "1.1", "reqs": []},
}


def gql_file(file_id, name="main", size_bytes=1024, category="MAIN"):
    return {"fileId": file_id, "name": name, "category": category,
            "size": size_bytes // 1024, "sizeInBytes": str(size_bytes),
            "version": "1.0", "date": 1700000000, "primary": 1,
            "detectedFileExtension": "zip"}


class FakeClient:
    def __init__(self):
        self.requirement_calls = 0

    def _node(self, mid):
        info = MODS[mid]
        return {"modId": mid, "name": info["name"], "author": "tester",
                "category": "Miscellaneous", "version": info["version"],
                "downloads": 1, "endorsements": 0, "adultContent": False,
                "summary": "", "updatedAt": "2026-11-01T00:00:00Z",
                "uploader": {"name": "tester"}}

    def batch_mod_details(self, mod_ids, game_id=None):
        found, missing = {}, []
        for mid in mod_ids:
            if int(mid) in MODS:
                found[int(mid)] = self._node(int(mid))
            else:
                missing.append(int(mid))
        return found, missing

    def mod_files_graphql(self, mod_id, game_id=None):
        if int(mod_id) not in MODS:
            return []
        return [gql_file(int(mod_id) * 10 + 1, f"{MODS[int(mod_id)]['name']} main", 4096)]

    def mod_requirements(self, mod_ids, game_id=None, chunk=40, progress=None):
        self.requirement_calls += 1
        out = {}
        for mid in mod_ids:
            out[int(mid)] = list(MODS.get(int(mid), {}).get("reqs", []))
            if progress:
                progress(1, len(list(mod_ids)), "fake deps")
        return out


class FlakyClient(FakeClient):
    """某些 mod 的依赖拉取一直失败（模拟网络错误）。"""

    def __init__(self, fail_ids):
        super().__init__()
        self.fail_ids = set(fail_ids)

    def mod_requirements(self, mod_ids, game_id=None, chunk=40, progress=None):
        ids = [int(i) for i in mod_ids]
        if ids and all(i in self.fail_ids for i in ids):
            raise NexusError("NETWORK", "模拟网络失败")
        return super().mod_requirements(mod_ids, game_id, chunk, progress)


class DependencyTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        game.clear_core_cache()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        self.game_path = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.game_path, "bin", "x64"), exist_ok=True)
        self.db = DB(os.path.join(self.tmp, "app.db"))
        self.service = Service(self.db)
        self.service.client = FakeClient()
        self.service.account = {"is_premium": False}
        self.service.game = {"path": self.game_path, "exists": True,
                             "version": "2.5", "writable": True, "redmod": False}
        # 模拟"手动装过的 Framework"：ArchiveXL 目录存在
        axl = os.path.join(self.game_path, "red4ext", "plugins", "ArchiveXL")
        os.makedirs(axl, exist_ok=True)
        with open(os.path.join(axl, "ArchiveXL.dll"), "wb") as f:
            f.write(b"MZ")

    def tearDown(self):
        self.service.downloads.stop()
        self.db.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mark_db_installed(self, mod_id):
        iid = self.db.new_install(mod_id, mod_id * 10, "x", "1.0", "legacy",
                                  self.tmp, self.game_path)
        self.db.update_install(iid, status="deployed")

    # ---------- 核心框架识别 ----------
    def test_core_framework_detection(self):
        self.assertTrue(game.core_mod_installed(4198, self.game_path), "ArchiveXL 应识别为已装")
        self.assertFalse(game.core_mod_installed(2987, self.game_path), "Virtual Atelier 未装")
        os.makedirs(os.path.join(self.game_path, "r6", "scripts", "VirtualAtelier"))
        game.clear_core_cache()
        self.assertTrue(game.core_mod_installed(2987, self.game_path),
                        "有 VirtualAtelier 目录时应识别为已装")

    # ---------- 依赖报告 ----------
    def test_dependency_report(self):
        report = self.service.dependency_report([6015])
        required = {e["mod_id"]: e for e in report["required"]}
        optional = {e["mod_id"]: e for e in report["optional"]}
        installed = {e["mod_id"] for e in report["installed"]}
        self.assertEqual(required[2987]["status"], "missing")
        self.assertIn(10038, optional)
        self.assertIn(4198, installed, "手动安装的 ArchiveXL 不应被报缺失")
        self.assertEqual(report["missing_names"], ["Virtual Atelier"])

    def test_dependency_report_marks_queued(self):
        dl = self.db.new_download(2987, 29871, "auto")
        self.assertIsNotNone(dl)
        report = self.service.dependency_report([6015])
        required = {e["mod_id"]: e for e in report["required"]}
        self.assertEqual(required[2987]["status"], "queued")

    def test_dependency_report_db_installed(self):
        self.mark_db_installed(2987)
        report = self.service.dependency_report([6015])
        self.assertEqual(report["missing_required"], 0)
        installed = {e["mod_id"] for e in report["installed"]}
        self.assertIn(2987, installed)

    def test_requirements_are_cached(self):
        self.service.dependency_report([6015])
        calls = self.service.client.requirement_calls
        self.service.dependency_report([6015])
        self.assertEqual(self.service.client.requirement_calls, calls,
                         "第二次检查应命中本地缓存")
        self.assertTrue(self.db.has_requirement_scan(6015))

    # ---------- 一键装前置 ----------
    def test_failed_requirement_fetch_is_not_cached(self):
        """网络失败不能缓存成"无依赖"，否则会漏装前置。"""
        self.service.client = FlakyClient([2987])
        self.service.dependency_report([2987])
        self.assertFalse(self.db.has_requirement_scan(2987),
                         "拉取失败不应写扫描标记")
        # 网络恢复后重试应能拿到依赖
        self.service.client = FakeClient()
        report = self.service.dependency_report([2987])
        self.assertTrue(self.db.has_requirement_scan(2987))
        self.assertEqual({e["mod_id"] for e in report["required"]}, {4885})

    def test_install_dependencies_transitive(self):
        result = self.service.install_dependencies([6015], include_optional=False)
        added = {e["mod_id"] for e in result["added"]}
        # 递归：6015 -> 2987 -> 4885；4198 已装所以不加
        self.assertEqual(added, {2987, 4885},
                         "应递归加入 Virtual Atelier 及其前置 Mod Settings")
        self.assertNotIn(4198, added, "已装的核心框架不应重复加入")

    def test_install_dependencies_includes_transitive_missing(self):
        # 让 2987 的依赖 4885 也被需求：6015 -> 2987 -> 4885
        result = self.service.install_dependencies([2987], include_optional=False)
        added = {e["mod_id"] for e in result["added"]}
        self.assertEqual(added, {4885}, "应递归加入 Virtual Atelier 的前置 Mod Settings")

    def test_install_dependencies_optional(self):
        result = self.service.install_dependencies([6015], include_optional=True)
        added = {e["mod_id"] for e in result["added"]}
        self.assertIn(10038, added, "勾选可选时应包含 Browser Extension")
        self.assertIn(2987, added)

    def test_install_dependencies_skips_installed(self):
        self.mark_db_installed(2987)
        self.mark_db_installed(4885)
        result = self.service.install_dependencies([6015])
        added = {e["mod_id"] for e in result["added"]}
        self.assertNotIn(2987, added)
        self.assertNotIn(4885, added)

    # ---------- 按 ID 安装 ----------
    def test_install_mods_by_id(self):
        result = self.service.install_mods_by_id([2987])
        self.assertEqual(len(result["added"]), 1)
        self.assertEqual(result["added"][0]["name"], "Virtual Atelier")
        job = self.db.get_download(result["added"][0]["download_id"])
        self.assertEqual(job["mod_id"], 2987)
        self.assertEqual(job["status"], "queued")

    def test_install_mods_by_id_unknown(self):
        result = self.service.install_mods_by_id([999999])
        self.assertEqual(result["added"], [])
        self.assertEqual(len(result["skipped"]), 1)
        self.assertIn("不存在", result["skipped"][0]["reason"])

    def test_install_mods_by_id_dedupes(self):
        first = self.service.install_mods_by_id([2987])
        second = self.service.install_mods_by_id([2987])
        self.assertEqual(len(first["added"]), 1)
        self.assertEqual(second["added"], [])
        self.assertIn("队列", second["skipped"][0]["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
