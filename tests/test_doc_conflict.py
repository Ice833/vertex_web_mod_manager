"""根目录说明文档收纳到 mod-docs/<mod名>/；相同文件自动跳过。"""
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


class DocConflictTest(unittest.TestCase):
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

    def install_zip(self, mod_id, entries, name=None):
        self.add_mod(mod_id, name or f"mod{mod_id}")
        archive = os.path.join(self.tmp, f"mod{mod_id}.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        dl = self.db.new_download(mod_id, mod_id * 10, "auto")
        self.db.update_download(dl, status="done", path=archive)
        analysis = self.service.analyze_downloads([dl])
        self.service.deploy_install(analysis["install_id"])
        return analysis

    def test_root_docs_go_into_mod_docs_folder(self):
        self.install_zip(9103, {"ACM.txt": b"MOD A CODES",
                                "archive/pc/mod/a.archive": b"A"}, name="Mod A")
        first = os.path.join(self.game_path, "mod-docs", "Mod A", "ACM.txt")
        self.assertTrue(os.path.isfile(first))
        self.assertFalse(os.path.isfile(os.path.join(self.game_path, "ACM.txt")),
                         "根目录不应再放说明文档")

        self.install_zip(9104, {"ACM.txt": b"MOD B CODES",
                                "archive/pc/mod/b.archive": b"B"},
                         name="Mod B Suit")
        second = os.path.join(self.game_path, "mod-docs", "Mod B Suit", "ACM.txt")
        self.assertTrue(os.path.isfile(second))
        self.assertFalse(os.path.isfile(os.path.join(self.game_path, "ACM.txt")))
        with open(first, "rb") as f:
            self.assertEqual(f.read(), b"MOD A CODES")
        with open(second, "rb") as f:
            self.assertEqual(f.read(), b"MOD B CODES")

    def test_identical_non_root_file_is_skipped(self):
        self.install_zip(9101, {"r6/tweaks/docs/notes.txt": b"SAME DOC",
                                "archive/pc/mod/a.archive": b"A"})
        analysis = self.install_zip(9102, {"r6/tweaks/docs/notes.txt": b"SAME DOC",
                                           "archive/pc/mod/b.archive": b"B"})
        plan = analysis["plan"]
        self.assertEqual(plan["files"], 1, "相同的说明文件应被跳过")
        self.assertTrue(any("内容相同" in w for w in plan["warnings"]))
        rows = [r["target_path"] for r in self.db.list_manifest(analysis["install_id"])]
        self.assertFalse(any(p.endswith("notes.txt") for p in rows),
                         "相同文件不应写进 manifest")

    def test_game_asset_conflict_still_reported(self):
        self.install_zip(9105, {"archive/pc/mod/shared.archive": b"OLD"})
        analysis = self.install_zip(9106, {"archive/pc/mod/shared.archive": b"NEW"})
        conflicts = analysis["plan"]["conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["dst_rel"], "archive/pc/mod/shared.archive")
        self.assertEqual(conflicts[0]["kind"], "mod")


if __name__ == "__main__":
    unittest.main(verbosity=2)
