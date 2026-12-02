"""部署执行：备份 → 原子复制 → journal/manifest 落盘；失败回滚；卸载还原。

安全约定：
- 覆盖前一定备份到 backups/<install_id>/
- 逐文件写 journal，进程被杀后下次启动按 journal 精确回滚
- 若目标文件已属于另一个已安装 mod：部署时"接管"（清掉对方的 manifest 行），
  卸载时只删自己的文件，绝不动别人现在的文件
- 卸载任一步失败就停止，并保留 manifest 与备份，绝不先删备份
"""
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone

from core import logging_setup, paths

log = logging_setup.get("deploy")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: str, blocksize: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(blocksize), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: str, data: dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def manifest_path(install_id: int) -> str:
    return os.path.join(paths.manifests_dir(), f"{install_id}.json")


def journal_path(install_id: int) -> str:
    return os.path.join(paths.manifests_dir(), f"{install_id}.journal")


def _prune_empty_dirs(folder: str, stop_root: str):
    stop = os.path.abspath(stop_root)
    cur = os.path.abspath(folder)
    while cur.startswith(stop + os.sep):
        try:
            if os.listdir(cur):
                return
            os.rmdir(cur)
        except OSError:
            return
        cur = os.path.dirname(cur)


def deploy(db, install_id: int, plan, game_path: str, progress=None) -> dict:
    backup_root = os.path.join(paths.backups_dir(), str(install_id))
    rows, written = [], []
    manifest = {"install_id": install_id, "game_path": game_path, "status": "deploying",
                "created_at": _now(), "files": []}
    _write_json(manifest_path(install_id), manifest)
    jpath = journal_path(install_id)
    journal = open(jpath, "w", encoding="utf-8")

    try:
        total = len(plan.items)
        for idx, item in enumerate(plan.items):
            dst = item["dst_abs"]
            os.makedirs(os.path.dirname(dst), exist_ok=True)

            backup_path = ""
            owner = db.manifest_owner(dst)
            safe = item["dst_rel"].replace("/", "__")
            if owner and owner != install_id:
                # 目标已属于另一个 mod：继承它的"更早的备份"（通常是游戏原文件），
                # 然后接管所有权。这样卸载本 mod 时能一路还原到游戏原始文件。
                owner_row = db.get_manifest_row(dst) or {}
                inherited = owner_row.get("backup_path") or ""
                if inherited and os.path.isfile(inherited):
                    backup_path = os.path.join(backup_root, safe)
                    os.makedirs(os.path.dirname(backup_path), exist_ok=True)
                    shutil.copy2(inherited, backup_path)
                    db.add_backup(install_id, dst, backup_path)
                log.warning("接管 install=%s 对 %s 的所有权", owner, item["dst_rel"])
                db.release_manifest_target(dst, install_id)
            elif os.path.isfile(dst):
                # 目标是游戏原文件：备份后覆盖
                backup_path = os.path.join(backup_root, safe)
                os.makedirs(os.path.dirname(backup_path), exist_ok=True)
                shutil.copy2(dst, backup_path)
                db.add_backup(install_id, dst, backup_path)

            tmp = dst + ".cpmgr.tmp"
            shutil.copyfile(item["src"], tmp)
            try:
                shutil.copystat(item["src"], tmp)
            except OSError:
                pass
            os.replace(tmp, dst)
            written.append(dst)

            journal.write(json.dumps({"dst": dst, "backup": backup_path,
                                      "rel": item["dst_rel"]}, ensure_ascii=False) + "\n")
            journal.flush()

            rows.append({"rel_path": item["dst_rel"], "target_path": dst,
                         "size": item["size"], "sha256": sha256_file(dst),
                         "backup_path": backup_path})
            if progress:
                progress(idx + 1, total, item["dst_rel"])

        journal.close()
        # 提交顺序：先把 DB 清单/状态落定，再写 manifest 的 deployed 标记。
        # 这样即使在两步之间崩溃，recover_pending 也不会误回滚已完成部署。
        db.add_manifest(install_id, rows)
        db.update_install(install_id, status="deployed", deployed_at=_now(),
                          files_count=len(rows), bytes=plan.total_bytes,
                          game_path=game_path)
        manifest["status"] = "deployed"
        manifest["finished_at"] = _now()
        manifest["files"] = rows
        _write_json(manifest_path(install_id), manifest)
        try:
            os.remove(jpath)
        except OSError:
            pass
        log.info("部署完成 install=%s files=%s bytes=%s", install_id, len(rows),
                 plan.total_bytes)
        return {"files": len(rows), "bytes": plan.total_bytes}
    except Exception as e:
        log.exception("部署失败 install=%s：%s", install_id, e)
        try:
            journal.close()
        except OSError:
            pass
        _rollback(db, install_id, written, rows, game_path)
        manifest["status"] = "failed"
        manifest["error"] = str(e)
        _write_json(manifest_path(install_id), manifest)
        db.update_install(install_id, status="failed")
        raise


def _rollback(db, install_id: int, written: list, rows: list, game_path: str):
    for dst in reversed(written):
        try:
            if os.path.isfile(dst):
                os.remove(dst)
        except OSError:
            log.warning("回滚删除失败：%s", dst)
    for row in rows:
        backup = row.get("backup_path")
        if backup and os.path.isfile(backup):
            try:
                target = os.path.join(game_path, *row["rel_path"].split("/"))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(backup, target)
            except OSError:
                log.warning("回滚还原失败：%s", row["rel_path"])
    db.delete_manifest(install_id)
    try:
        os.remove(journal_path(install_id))
    except OSError:
        pass


def uninstall(db, install_id: int) -> dict:
    rows = db.list_manifest(install_id)
    game_row = db.get_install(install_id) or {}
    game_path = game_row.get("game_path") or ""
    removed, restored, errors, skipped = 0, 0, [], 0

    try:
        for row in reversed(rows):
            target = row["target_path"]
            owner = db.manifest_owner(target)
            if owner and owner != install_id:
                # 这个文件现在属于另一个 mod（对方安装时接管了），不能删
                skipped += 1
                db.delete_manifest_row(install_id, row["rel_path"])
                continue
            if os.path.isfile(target):
                os.remove(target)          # 失败会抛 OSError → 进 except 停下
                removed += 1
            db.delete_manifest_row(install_id, row["rel_path"])
            backup = row.get("backup_path") or ""
            if backup and os.path.isfile(backup):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(backup, target)
                restored += 1
            if game_path:
                _prune_empty_dirs(os.path.dirname(target), game_path)
    except OSError as e:
        log.warning("卸载中断 install=%s：%s", install_id, e)
        db.update_install(install_id, status="uninstall_failed")
        return {"removed": removed, "restored": restored,
                "errors": [str(e)], "skipped": skipped, "partial": True,
                "message": "部分文件删除失败（游戏可能正在运行或文件被占用），"
                           "已保留安装清单和备份，关闭游戏后重试即可"}

    db.delete_manifest(install_id)
    db.update_install(install_id, status="removed")
    # 全部成功后才清理备份
    shutil.rmtree(os.path.join(paths.backups_dir(), str(install_id)),
                  ignore_errors=True)
    for path in (manifest_path(install_id), journal_path(install_id)):
        try:
            os.remove(path)
        except OSError:
            pass
    log.info("卸载完成 install=%s 删除=%s 还原=%s 跳过=%s", install_id, removed,
             restored, skipped)
    return {"removed": removed, "restored": restored, "errors": [], "skipped": skipped}


def verify(db, install_id: int) -> list:
    """校验已部署文件是否与 manifest 一致。"""
    issues = []
    for row in db.list_manifest(install_id):
        target = row["target_path"]
        if not os.path.isfile(target):
            issues.append({"rel_path": row["rel_path"], "issue": "文件缺失"})
            continue
        if row.get("size") and os.path.getsize(target) != row["size"]:
            issues.append({"rel_path": row["rel_path"], "issue": "大小不一致"})
            continue
        if row.get("sha256") and sha256_file(target) != row["sha256"]:
            issues.append({"rel_path": row["rel_path"], "issue": "内容被修改"})
    return issues


def _rollback_from_journal(db, install_id: int, journal_file: str, game_path: str):
    entries = []
    try:
        with open(journal_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return
    for entry in reversed(entries):
        dst = entry.get("dst") or ""
        backup = entry.get("backup") or ""
        try:
            if dst and os.path.isfile(dst):
                os.remove(dst)
        except OSError:
            log.warning("中断恢复删除失败：%s", dst)
        if backup and os.path.isfile(backup):
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(backup, dst)
            except OSError:
                log.warning("中断恢复还原失败：%s", dst)
        if game_path:
            _prune_empty_dirs(os.path.dirname(dst), game_path)
    db.delete_manifest(install_id)


def recover_pending(db, game_path: str) -> list:
    """启动时回滚上次被中断的部署（manifest 仍为 deploying 的记录）。"""
    recovered = []
    mdir = paths.manifests_dir()
    try:
        names = os.listdir(mdir)
    except OSError:
        return recovered
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(mdir, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if data.get("status") != "deploying":
            continue
        install_id = int(data.get("install_id") or 0)
        inst = db.get_install(install_id) or {}
        if inst.get("status") == "deployed":
            # DB 已提交成功，只是 manifest 标记没写完，不是中断，补标记即可
            data["status"] = "deployed"
            try:
                _write_json(path, data)
            except OSError:
                pass
            continue
        log.warning("检测到中断的部署 install=%s，按 journal 回滚", install_id)
        _rollback_from_journal(db, install_id, journal_path(install_id),
                               data.get("game_path") or game_path)
        db.update_install(install_id, status="rolled_back")
        for p in (path, journal_path(install_id)):
            try:
                os.remove(p)
            except OSError:
                pass
        recovered.append(install_id)
    return recovered
