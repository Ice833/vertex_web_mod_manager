"""安装引擎全流程测试（在 workspace 内伪造的游戏目录上运行）。

覆盖：legacy 识别 / 散文件归位 / 多余外套剥离 / REDmod / 冲突备份还原 /
路径穿越拦截 / 校验检测改动 / 失败回滚。
"""
import os
import shutil
import sys
import unittest
import uuid
import zipfile

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_home")

from core import archive, paths  # noqa: E402
from core.db import DB  # noqa: E402
from core.install import deploy as deploy_mod, detect, planner  # noqa: E402


def file_hash(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root):
    out = {}
    for base, _dirs, names in os.walk(root):
        for name in names:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out[rel] = file_hash(full)
    return out


class PipelineTest(unittest.TestCase):
    def setUp(self):
        paths.ensure()
        self.tmp = os.path.join(PROJ, "tests", "run_" + uuid.uuid4().hex[:8])
        os.makedirs(self.tmp, exist_ok=True)
        self.game = os.path.join(self.tmp, "game")
        os.makedirs(os.path.join(self.game, "bin", "x64"))
        with open(os.path.join(self.game, "bin", "x64", "Cyberpunk2077.exe"), "wb") as f:
            f.write(b"MZfake-exe")
        os.makedirs(os.path.join(self.game, "engine", "config", "platform", "pc"))
        self.orig_ini = os.path.join(self.game, "engine", "config", "platform", "pc",
                                     "inputContexts.xml")
        with open(self.orig_ini, "w", encoding="utf-8") as f:
            f.write("<original/>")
        self.before = snapshot(self.game)
        self.db = DB(os.path.join(self.tmp, "app.db"))

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 工具 ----------
    def staging(self, name, files: dict) -> str:
        root = os.path.join(self.tmp, "staging", name)
        for rel, data in files.items():
            path = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return root

    def do_install(self, staging, mod_id=1):
        det = detect.detect(staging)
        plan = planner.build(staging, det, self.game, self.db)
        iid = self.db.new_install(mod_id, 1, "test-mod", "1.0", det.kind, staging, self.game)
        result = deploy_mod.deploy(self.db, iid, plan, self.game)
        return det, plan, iid, result

    # ---------- 识别 ----------
    def test_legacy_archive_layout(self):
        st = self.staging("legacy", {"archive/pc/mod/MySuit.archive": b"ARCH1"})
        det = detect.detect(st)
        self.assertEqual(det.kind, "legacy")
        self.assertEqual(det.mapping[0]["dst"], "archive/pc/mod/MySuit.archive")

    def test_wrapper_dir_is_stripped(self):
        st = self.staging("wrapped", {"CoolMod/bin/x64/global.ini": b"[x]"})
        det = detect.detect(st)
        self.assertEqual(det.kind, "legacy")
        self.assertEqual(det.strip, 1)
        self.assertEqual(det.mapping[0]["dst"], "bin/x64/global.ini")

    def test_scattered_files_get_placed(self):
        st = self.staging("scatter", {"SomeMod.archive": b"A", "my.script.reds": b"R"})
        det = detect.detect(st)
        self.assertEqual(det.kind, "legacy")
        dsts = sorted(m["dst"] for m in det.mapping)
        self.assertEqual(dsts, ["archive/pc/mod/SomeMod.archive", "r6/scripts/my.script.reds"])

    def test_cet_lua_mod(self):
        st = self.staging("cet", {
            "bin/x64/plugins/cyber_engine_tweaks/mods/MyCETMod/init.lua": b"-- lua",
        })
        det = detect.detect(st)
        self.assertEqual(det.kind, "legacy")
        self.assertEqual(det.mapping[0]["dst"],
                         "bin/x64/plugins/cyber_engine_tweaks/mods/MyCETMod/init.lua")

    def test_redmod_format(self):
        st = self.staging("redmod", {
            "CoolRedmod/info.json": b'{"name":"CoolRedmod","version":"1.0"}',
            "CoolRedmod/archives/cool.archive": b"RED",
        })
        det = detect.detect(st)
        self.assertEqual(det.kind, "redmod")
        self.assertEqual(det.redmod_name, "CoolRedmod")
        self.assertTrue(any(m["dst"] == "mods/CoolRedmod/info.json" for m in det.mapping))

    # ---------- 安装 / 卸载 ----------
    def test_install_then_uninstall_restores_exactly(self):
        st = self.staging("plain", {
            "archive/pc/mod/a.archive": b"AAA",
            "r6/scripts/a.reds": b"REDS",
        })
        det, plan, iid, result = self.do_install(st)
        self.assertEqual(result["files"], 2)
        self.assertTrue(os.path.isfile(os.path.join(self.game, "archive", "pc", "mod", "a.archive")))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "r6", "scripts", "a.reds")))

        deploy_mod.uninstall(self.db, iid)
        self.assertEqual(snapshot(self.game), self.before,
                         "卸载后游戏目录应与安装前完全一致")

    def test_conflict_backup_and_restore(self):
        new_content = "<modded/>"
        st = self.staging("conflict", {
            "engine/config/platform/pc/inputContexts.xml": new_content,
        })
        det, plan, iid, _ = self.do_install(st)
        self.assertEqual(plan.conflicts[0]["kind"], "game")
        with open(self.orig_ini, encoding="utf-8") as f:
            self.assertEqual(f.read(), new_content)

        deploy_mod.uninstall(self.db, iid)
        with open(self.orig_ini, encoding="utf-8") as f:
            self.assertEqual(f.read(), "<original/>")
        self.assertEqual(snapshot(self.game), self.before)

    def test_second_install_sees_mod_conflict_owner(self):
        st1 = self.staging("a", {"archive/pc/mod/shared.archive": b"A"})
        _, _, iid1, _ = self.do_install(st1, mod_id=11)
        st2 = self.staging("b", {"archive/pc/mod/shared.archive": b"B"})
        det2 = detect.detect(st2)
        plan2 = planner.build(st2, det2, self.game, self.db)
        self.assertEqual(plan2.conflicts[0]["kind"], "mod")
        self.assertEqual(plan2.conflicts[0]["owner_install"], iid1)

    def test_verify_detects_tampering(self):
        st = self.staging("verify", {"archive/pc/mod/v.archive": b"VVV"})
        _, _, iid, _ = self.do_install(st)
        self.assertEqual(deploy_mod.verify(self.db, iid), [])
        target = os.path.join(self.game, "archive", "pc", "mod", "v.archive")
        with open(target, "wb") as f:
            f.write(b"TAMPERED-LONGER-CONTENT")
        issues = deploy_mod.verify(self.db, iid)
        self.assertEqual(len(issues), 1)
        self.assertIn(issues[0]["issue"], ("内容被修改", "大小不一致"))

    def test_rollback_on_deploy_failure(self):
        st = self.staging("fail", {
            "archive/pc/mod/one.archive": b"ONE",
            "archive/pc/mod/two.archive": b"TWO",
        })
        det = detect.detect(st)
        plan = planner.build(st, det, self.game, self.db)
        # 人为制造第二项失败：在目标位置放一个目录
        os.makedirs(os.path.join(self.game, "archive", "pc", "mod", "two.archive"))
        iid = self.db.new_install(1, 1, "fail-mod", "1.0", det.kind, st, self.game)
        with self.assertRaises(Exception):
            deploy_mod.deploy(self.db, iid, plan, self.game)
        # 第一项应已回滚
        self.assertFalse(os.path.isfile(os.path.join(self.game, "archive", "pc", "mod", "one.archive")))
        self.assertEqual(self.db.get_install(iid)["status"], "failed")
        shutil.rmtree(os.path.join(self.game, "archive", "pc", "mod", "two.archive"))

    # ---------- 安全 ----------
    def test_zip_path_traversal_blocked(self):
        zip_path = os.path.join(self.tmp, "evil.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("../../evil.txt", "pwned")
        dest = os.path.join(self.tmp, "unz")
        with self.assertRaises(archive.ArchiveError):
            archive.extract(zip_path, dest)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))

    def test_planner_rejects_unsafe_target(self):
        class Fake:
            mapping = [{"src": "x", "dst": "../../outside.txt"}]
        with self.assertRaises(planner.PlanError):
            planner.build(self.tmp, Fake(), self.game, self.db)

    def test_zip_extract_preserves_structure(self):
        zip_path = os.path.join(self.tmp, "ok.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("archive/pc/mod/x.archive", "content")
            zf.writestr("readme.txt", "hi")
        dest = os.path.join(self.tmp, "ok_unz")
        count = archive.extract(zip_path, dest)
        self.assertEqual(count, 2)
        self.assertTrue(os.path.isfile(os.path.join(dest, "archive", "pc", "mod", "x.archive")))

    def test_zip_drive_relative_traversal_blocked(self):
        """C:../escaped.txt 这类「盘符+点点」条目也必须拦住。"""
        zip_path = os.path.join(self.tmp, "evil2.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("C:../escaped.txt", "pwned")
        dest = os.path.join(self.tmp, "unz2")
        with self.assertRaises(archive.ArchiveError):
            archive.extract(zip_path, dest)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escaped.txt")))
        self.assertFalse(os.path.exists(os.path.join(dest, "escaped.txt")))

    def test_uninstall_failure_keeps_backup_and_manifest(self):
        """卸载失败时不能先删备份/mark removed（否则原文件永久丢失）。"""
        target_dir = os.path.join(self.game, "r6", "scripts")
        os.makedirs(target_dir, exist_ok=True)
        target = os.path.join(target_dir, "conflict.reds")
        with open(target, "w", encoding="utf-8") as f:
            f.write("ORIGINAL")
        st = self.staging("ro", {"r6/scripts/conflict.reds": b"MODDED"})
        _, _, iid, _ = self.do_install(st)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "MODDED")

        os.chmod(target, 0o444)       # 只读 → 删除会失败
        try:
            result = deploy_mod.uninstall(self.db, iid)
            self.assertTrue(result.get("partial"), "应报告部分失败")
            self.assertEqual(self.db.get_install(iid)["status"], "uninstall_failed")
            self.assertEqual(len(self.db.list_manifest(iid)), 1, "清单必须保留")
            self.assertEqual(len(self.db.list_backups(iid)), 1, "备份必须保留")
        finally:
            os.chmod(target, 0o666)

        # 恢复权限后重试应成功并还原原文件
        result2 = deploy_mod.uninstall(self.db, iid)
        self.assertFalse(result2.get("partial"))
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL")
        self.assertEqual(self.db.get_install(iid)["status"], "removed")

    def test_cross_mod_uninstall_does_not_delete_other_mod_files(self):
        st_a = self.staging("a2", {"archive/pc/mod/shared2.archive": b"AAA"})
        _, _, iid_a, _ = self.do_install(st_a, mod_id=101)
        st_b = self.staging("b2", {"archive/pc/mod/shared2.archive": b"BBB"})
        _, _, iid_b, _ = self.do_install(st_b, mod_id=102)

        shared = os.path.join(self.game, "archive", "pc", "mod", "shared2.archive")
        with open(shared, "rb") as f:
            self.assertEqual(f.read(), b"BBB")

        # 卸载 A 不能删掉属于 B 的文件
        result_a = deploy_mod.uninstall(self.db, iid_a)
        self.assertTrue(os.path.isfile(shared), "B 的文件被 A 的卸载删掉了")
        with open(shared, "rb") as f:
            self.assertEqual(f.read(), b"BBB")
        self.assertGreaterEqual(result_a.get("skipped", 0), 0)

        # 卸载 B 才真正删除
        deploy_mod.uninstall(self.db, iid_b)
        self.assertFalse(os.path.isfile(shared))

    def test_empty_plan_is_rejected(self):
        st = self.staging("docs", {"readme.md": b"# hi", "preview.png": b"png"})
        det = detect.detect(st)
        self.assertEqual(det.kind, "manual")
        with self.assertRaises(planner.PlanError):
            planner.build(st, det, self.game, self.db)

    def test_detect_ignores_readme_ratio(self):
        st = self.staging("cet2", {
            "bin/x64/plugins/cyber_engine_tweaks/mods/X/init.lua": b"-- x",
            "README.md": b"# readme",
            "screenshots/1.png": b"png",
        })
        det = detect.detect(st)
        self.assertEqual(det.kind, "legacy", det.evidence)
        dsts = [m["dst"] for m in det.mapping]
        self.assertIn("bin/x64/plugins/cyber_engine_tweaks/mods/X/init.lua", dsts)

    def test_scattered_lua_keeps_subpath(self):
        st = self.staging("lua", {"MyLuaMod/lib/util.lua": b"-- util",
                                  "MyLuaMod/init.lua": b"-- init"})
        det = detect.detect(st)
        dsts = sorted(m["dst"] for m in det.mapping)
        self.assertEqual(dsts, [
            "bin/x64/plugins/cyber_engine_tweaks/mods/MyLuaMod/init.lua",
            "bin/x64/plugins/cyber_engine_tweaks/mods/MyLuaMod/lib/util.lua",
        ])

    def test_redmod_root_info_uses_info_name(self):
        st = self.staging("redmod_root", {
            "info.json": b'{"name":"CoolRootMod","version":"2.0"}',
            "archives/cool.archive": b"R",
        })
        det = detect.detect(st)
        self.assertEqual(det.kind, "redmod")
        self.assertEqual(det.redmod_name, "CoolRootMod")
        self.assertTrue(any(m["dst"].startswith("mods/CoolRootMod/") for m in det.mapping))


if __name__ == "__main__":
    unittest.main(verbosity=2)
