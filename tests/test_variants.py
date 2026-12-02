"""多套变体（同一批文件存在多个版本目录）的「跳过变体」安装测试。"""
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


class VariantTest(unittest.TestCase):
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

    def add_mod(self, mod_id, name):
        self.db.upsert_mod({"mod_id": mod_id, "name": name, "author": "t",
                            "category": "Clothing", "version": "1.0",
                            "downloads": 1, "endorsements": 0, "adult": False,
                            "summary": "", "url": "",
                            "updated_at": "2026-01-01T00:00:00Z"})

    def make_zip(self, name, entries):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    def done_download(self, mod_id, file_id, archive):
        dl = self.db.new_download(mod_id, file_id, "auto")
        self.db.update_download(dl, status="done", path=archive)
        return dl

    # ---------- 同名不同内容 → 必须跳过其中一套 ----------
    def test_variant_conflict_requires_skip_then_installs(self):
        self.add_mod(8010, "REFITS PACK")
        archive = self.make_zip("variants.zip", {
            "PACK 01/BIG BREAST + BIG BOOTY/archive/pc/mod/jacket.archive": b"BOOTY",
            "PACK 01/BIG BREAST ONLY/archive/pc/mod/jacket.archive": b"ONLY",
        })
        dl = self.done_download(8010, 80100, archive)
        result = self.service.analyze_downloads([dl])
        self.assertTrue(result.get("needs_variant"))
        self.assertIn("BIG BREAST ONLY", result["variants"])
        self.assertIn("BIG BREAST + BIG BOOTY", result["variants"])

        chosen = self.service.analyze_downloads(
            [dl], skip_variants=["BIG BREAST + BIG BOOTY"])
        self.assertFalse(chosen.get("needs_variant"))
        self.service.deploy_install(chosen["install_id"])
        target = os.path.join(self.game_path, "archive", "pc", "mod", "jacket.archive")
        self.assertTrue(os.path.isfile(target))
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"ONLY")

    # ---------- 重名文件内容相同 + 各自独有文件 → 不能静默混装 ----------
    def test_mixed_variant_detected_even_with_identical_shared_file(self):
        self.add_mod(8014, "MIXED PACK")
        archive = self.make_zip("mixed.zip", {
            "PACK/A/archive/pc/mod/shared.archive": b"X",
            "PACK/A/archive/pc/mod/a_only.archive": b"A",
            "PACK/B/archive/pc/mod/shared.archive": b"X",
            "PACK/B/archive/pc/mod/b_only.archive": b"B",
        })
        dl = self.done_download(8014, 80140, archive)
        result = self.service.analyze_downloads([dl])
        self.assertTrue(result.get("needs_variant"), "混装两套变体必须要求选择")
        self.assertIn("A", result["variants"])
        self.assertIn("B", result["variants"])

        chosen = self.service.analyze_downloads([dl], skip_variants=["B"])
        self.service.deploy_install(chosen["install_id"])
        mod_dir = os.path.join(self.game_path, "archive", "pc", "mod")
        self.assertTrue(os.path.isfile(os.path.join(mod_dir, "shared.archive")))
        self.assertTrue(os.path.isfile(os.path.join(mod_dir, "a_only.archive")))
        self.assertFalse(os.path.isfile(os.path.join(mod_dir, "b_only.archive")),
                         "被跳过的变体不应安装")

    # ---------- 批量安装返回 needs_variant → 按跳过列表安装 ----------
    def test_batch_install_reports_needs_variant_then_install_skips(self):
        self.add_mod(8011, "REFITS PACK 2")
        archive = self.make_zip("variants2.zip", {
            "PACK/BIG BREAST + BIG BOOTY/archive/pc/mod/dress.archive": b"B",
            "PACK/BIG BREAST ONLY/archive/pc/mod/dress.archive": b"O",
        })
        self.done_download(8011, 80110, archive)
        result = self.service.batch_mod_action("install", [8011])
        self.assertEqual(result["details"][0]["status"], "needs_variant")
        self.assertIn("BIG BREAST ONLY", result["details"][0]["variants"])

        deployed = self.service.install_mod_variants(8011, ["BIG BREAST ONLY"])
        self.assertTrue(deployed.get("files"))
        target = os.path.join(self.game_path, "archive", "pc", "mod", "dress.archive")
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"B")

    def test_invalid_skip_raises(self):
        self.add_mod(8012, "PACK 3")
        archive = self.make_zip("variants3.zip", {
            "PACK/A/archive/pc/mod/z.archive": b"A",
            "PACK/B/archive/pc/mod/z.archive": b"B",
        })
        self.done_download(8012, 80120, archive)
        with self.assertRaises(ValueError) as ctx:
            self.service.install_mod_variants(8012, ["不存在的变体"])
        self.assertIn("变体", str(ctx.exception))

    def test_identical_duplicates_are_deduped_automatically(self):
        self.add_mod(8013, "PACK 4")
        archive = self.make_zip("dup.zip", {
            "PACK/A/archive/pc/mod/same.archive": b"SAME",
            "PACK/B/archive/pc/mod/same.archive": b"SAME",
        })
        dl = self.done_download(8013, 80130, archive)
        result = self.service.analyze_downloads([dl])
        self.assertFalse(result.get("needs_variant"))
        self.assertTrue(any("去重" in w for w in result["plan"]["warnings"]))
        self.assertEqual(result["plan"]["files"], 1)
        self.service.deploy_install(result["install_id"])
        self.assertTrue(os.path.isfile(os.path.join(
            self.game_path, "archive", "pc", "mod", "same.archive")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
