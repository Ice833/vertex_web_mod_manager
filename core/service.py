"""应用服务层：把设置、清单同步、下载、安装串起来（Web 层只做转发）。"""
import json
import os
import shutil
from datetime import datetime, timezone

from core import archive, game, logging_setup, nxm as nxm_mod, paths
from core.db import DB
from core.downloads import DownloadManager
from core.install import deploy as deploy_mod, detect, planner
from core.nexus import client as nx
from core.tasks import Tasks

log = logging_setup.get("service")
ACCOUNT_KEY = "account_json"


def _mod_from_node(node: dict) -> dict:
    uploader = node.get("uploader") or {}
    return {
        "mod_id": int(node.get("modId") or 0),
        "game": paths.GAME_DOMAIN,
        "name": node.get("name") or "",
        "author": node.get("author") or uploader.get("name") or "",
        "category": node.get("category") or "",
        "version": node.get("version") or "",
        "downloads": node.get("downloads") or 0,
        "endorsements": node.get("endorsements") or 0,
        "adult": bool(node.get("adultContent")),
        "summary": (node.get("summary") or "").strip(),
        "url": nx.NexusClient.web_mod_url(int(node.get("modId") or 0)),
        "updated_at": node.get("updatedAt") or "",
    }


class Service:
    def __init__(self, db: DB):
        self.db = db
        self.tasks = Tasks()
        self.client = None
        self.account = None
        self.game = None
        self.downloads = DownloadManager(self)
        self._load_state()
        self.db.reset_running_downloads()   # 上次异常退出残留的"下载中"复位
        self.db.prune_downloads()           # 自动清理旧的失败/已安装记录
        self.downloads.start()

    def _load_state(self):
        key = self.db.get_secret("api_key")
        if key:
            self.client = nx.NexusClient(key)
        raw = self.db.get_setting(ACCOUNT_KEY)
        if raw:
            try:
                self.account = json.loads(raw)
            except ValueError:
                self.account = None
        row = self.db.get_game()
        if row and row.get("path"):
            self.game = game.info(row["path"])
        # 恢复自定义下载目录
        configured = (self.db.get_setting("download_dir", "") or "").strip()
        paths.set_downloads_override(configured or None)

    # ---------- 状态 ----------
    def status(self) -> dict:
        return {
            "app": {"version": paths.APP_VERSION, "home": paths.app_dir()},
            "has_key": bool(self.client),
            "api_key_masked": ((self.db.get_secret("api_key") or "")[:6] + "…")
            if self.client else "",
            "account": self.account,
            "game": self.game,
            "rate": self.client.rate if self.client else None,
            # 只有注册表里的 handler 确实指向本程序才算"已注册"
            "nxm_registered": nxm_mod.is_ours(),
            "nxm_command": nxm_mod.current(),
            "download_concurrency": self.downloads.concurrency,
            "downloads_dir": paths.downloads_dir(),
            "default_downloads_dir": paths.default_downloads_dir(),
            "download_dir_custom": bool(self.db.get_setting("download_dir", "")),
            "downloads_free_bytes": self._free_bytes(paths.downloads_dir()),
        }

    @staticmethod
    def _free_bytes(path: str) -> int:
        try:
            return int(shutil.disk_usage(path).free)
        except OSError:
            return 0

    def client_or_raise(self) -> nx.NexusClient:
        if not self.client:
            raise nx.NexusError(nx.AUTH, "还没有配置 Nexus API key")
        return self.client

    # ---------- API key ----------
    def set_api_key(self, key: str) -> dict:
        key = (key or "").strip()
        if not key:
            raise ValueError("API key 不能为空")
        client = nx.NexusClient(key)
        account = client.validate()
        self.db.set_secret("api_key", key)
        self.db.set_setting(ACCOUNT_KEY, json.dumps(account, ensure_ascii=False))
        self.client, self.account = client, account
        log.info("API key 验证通过：%s (premium=%s)", account.get("name"),
                 account.get("is_premium"))
        return account

    def refresh_account(self) -> dict:
        account = self.client_or_raise().validate()
        self.db.set_setting(ACCOUNT_KEY, json.dumps(account, ensure_ascii=False))
        self.account = account
        return account

    # ---------- 游戏 ----------
    def list_game_candidates(self) -> list:
        return game.detect_candidates()

    def detect_game(self) -> dict:
        candidates = self.list_game_candidates()
        if not candidates:
            return {"candidates": [], "game": None}
        info = game.info(candidates[0]["path"])
        self._save_game(info)
        return {"candidates": candidates, "game": info}

    def set_game_path(self, path: str) -> dict:
        if not path:
            raise ValueError("游戏目录不能为空")
        info = game.info(os.path.normpath(path))
        if not info["exists"]:
            raise ValueError(r"该目录下没有 bin\x64\Cyberpunk2077.exe，请选择游戏根目录")
        self._save_game(info)
        return info

    def _save_game(self, info: dict):
        self.db.set_game(info["path"], info["version"], info["redmod"], info["writable"])
        self.game = info

    def game_path(self) -> str:
        if self.game and self.game.get("path"):
            return self.game["path"]
        row = self.db.get_game()
        return (row or {}).get("path") or ""

    # ---------- 追踪清单 ----------
    def sync_tracked(self, progress=None, refresh: bool = False) -> dict:
        client = self.client_or_raise()
        if progress:
            progress(0, 3, "读取 tracking centre…")
        tracked = client.tracked_mods()
        ids = sorted({int(t["mod_id"]) for t in tracked
                      if str(t.get("domain_name") or "").lower() == paths.GAME_DOMAIN})
        added, removed = self.db.apply_tracked(ids)

        known = {m["mod_id"] for m in self.db.get_mods()}
        to_fetch = ids if refresh else [i for i in ids if i not in known]
        if progress:
            progress(1, 3, f"共 {len(ids)} 个 mod，抓取 {len(to_fetch)} 个详情…")
        found, missing = ({}, [])
        if to_fetch:
            found, missing = client.batch_mod_details(to_fetch)
        for mid, node in found.items():
            self.db.upsert_mod(_mod_from_node(node))
        if progress:
            progress(3, 3, "完成")
        log.info("同步完成：总数=%s 新增=%s 取消=%s 详情=%s 隐藏=%s",
                 len(ids), len(added), len(removed), len(found), len(missing))
        return {"total": len(ids), "added": len(added), "removed": len(removed),
                "fetched": len(found), "hidden": missing, "rate": client.rate}

    def tracked_rows(self) -> list:
        mods = {m["mod_id"]: m for m in self.db.get_mods()}
        installs = {}
        for inst in self.db.list_installs():
            if inst["status"] == "deployed":
                installs[inst["mod_id"]] = inst
        rows = []
        for mid in sorted(self.db.get_tracked_ids()):
            mod = mods.get(mid)
            inst = installs.get(mid)
            if not mod:
                rows.append({
                    "mod_id": mid, "name": f"未获取到详情（#{mid}）", "author": "",
                    "category": "", "version": "", "downloads": 0, "endorsements": 0,
                    "adult": 0, "summary": "", "updated_at": "", "hidden": True,
                    "url": nx.NexusClient.web_mod_url(mid), "installed": bool(inst),
                    "installed_version": inst["version"] if inst else "",
                    "install_id": inst["id"] if inst else None,
                    "update_available": False})
                continue
            row = dict(mod)
            row["hidden"] = False
            row["installed"] = bool(inst)
            row["installed_version"] = inst["version"] if inst else ""
            row["install_id"] = inst["id"] if inst else None
            row["update_available"] = bool(
                inst and mod.get("version") and inst.get("version")
                and mod["version"] != inst["version"])
            rows.append(row)
        rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        return rows

    def mod_detail(self, mod_id: int, refresh: bool = False) -> dict:
        files = self.db.get_files(mod_id)
        if refresh or not files:
            try:
                raw = self.client_or_raise().mod_files_graphql(mod_id)
                rows = [nx.NexusClient.normalize_file(mod_id, f) for f in raw]
                rows = [r for r in rows if r.get("file_id")]
                if rows:
                    self.db.upsert_files(mod_id, rows)
            except nx.NexusError as e:
                if not files:
                    raise ValueError(f"无法获取该 mod 的文件列表：{e.message}") from None
            files = self.db.get_files(mod_id)
        return {"mod": self.db.get_mod(mod_id), "files": files,
                "url": nx.NexusClient.web_mod_url(mod_id)}

    # ---------- 下载 ----------
    def download_concurrency(self) -> int:
        try:
            return max(1, min(6, int(self.db.get_setting("download_concurrency", "4") or 4)))
        except (TypeError, ValueError):
            return 4

    def set_download_concurrency(self, value) -> int:
        try:
            v = max(1, min(6, int(value)))
        except (TypeError, ValueError):
            v = 4
        self.db.set_setting("download_concurrency", v)
        self.downloads.set_concurrency(v)
        return v

    def _ensure_files(self, mod_ids, progress=None) -> dict:
        """确保这些 mod 的文件列表已缓存：命中缓存直接用，缺失的用 GraphQL 批量抓。"""
        client = self.client_or_raise()
        cached, missing = {}, []
        for mid in mod_ids:
            files = self.db.get_files(mid)
            if files:
                cached[mid] = files
            else:
                missing.append(mid)
        if not missing:
            if progress:
                progress(1, 1, "文件列表已缓存")
            return cached

        batch = {}
        try:
            batch = client.mod_files_batch(missing, progress=progress)
        except nx.NexusError as e:
            log.warning("GraphQL 批量取文件失败（%s），降级为逐个 REST", e.message)
            for i, mid in enumerate(missing):
                try:
                    raw = client.mod_files(mid)
                    batch[mid] = [nx.NexusClient.normalize_file(mid, f) for f in raw]
                except nx.NexusError:
                    batch[mid] = []
                if progress:
                    progress(i + 1, len(missing), f"逐个解析 {i + 1}/{len(missing)}")

        for mid, items in batch.items():
            rows = []
            for f in items or []:
                row = f if "file_id" in f else nx.NexusClient.normalize_file(mid, f)
                if row.get("file_id"):
                    rows.append(row)
            if rows:
                self.db.upsert_files(mid, rows)
            cached[mid] = self.db.get_files(mid)
        return cached

    def enqueue_downloads(self, items: list) -> dict:
        self.client_or_raise()
        created, skipped = [], []
        for item in items or []:
            mod_id = int(item.get("mod_id") or 0)
            file_id = int(item.get("file_id") or 0)
            if not mod_id or not file_id:
                continue
            if self.db.find_active_download(mod_id, file_id):
                skipped.append({"mod_id": mod_id, "reason": "已经在下载队列中"})
                continue
            file_row = self.db.get_file(file_id)
            expected = int(float(file_row["size_kb"] or 0) * 1024) if file_row else 0
            created.append(self.db.new_download(mod_id, file_id,
                                                item.get("mode") or "auto", expected))
        return {"ids": created, "skipped": skipped}

    def enqueue_downloads_batch(self, mod_ids, progress=None) -> dict:
        """批量入队：GraphQL 批量解析文件（40 个/请求）→ 挑主文件 → 入队。

        单个 mod 失败只跳过它，不会让整批失败。
        """
        self.client_or_raise()
        mod_ids = [int(m) for m in (mod_ids or [])]
        total = len(mod_ids)
        added, skipped = [], []
        cache = self._ensure_files(
            mod_ids, progress=(lambda d, t, m: progress(d, t, m)) if progress else None)
        for i, mid in enumerate(mod_ids):
            if progress:
                progress(i + 1, total, f"加入下载队列 {i + 1}/{total}")
            files = cache.get(mid) or []
            chosen = nx.NexusClient.pick_main_files(files)
            if not chosen:
                skipped.append({"mod_id": mid,
                                "reason": "没有可下载文件（可能已下架）"})
                continue
            added_this = 0
            for item in chosen:
                file_id = int(item["file_id"])
                if self.db.find_active_download(mid, file_id):
                    continue
                expected = int(float(item.get("size_kb") or 0) * 1024)
                added.append(self.db.new_download(mid, file_id, "auto", expected))
                added_this += 1
            if added_this == 0:
                skipped.append({"mod_id": mid, "reason": "已经在下载队列中"})
        log.info("批量入队：总数=%s 新增=%s 跳过=%s", total, len(added), len(skipped))
        return {"added": added, "skipped": skipped, "total": total}

    def batch_action(self, action: str, ids) -> dict:
        ids = [int(i) for i in (ids or [])]
        done = 0
        for dl_id in ids:
            if action == "retry":
                self.downloads.retry(dl_id)
                done += 1
            elif action == "cancel":
                self.downloads.cancel(dl_id)
                done += 1
            elif action == "remove":
                self.downloads.delete_record(dl_id)
                done += 1
            else:
                raise ValueError(f"未知的批量操作：{action}")
        return {"affected": done}

    # ---------- 统一模组总览 ----------
    def mod_overview(self) -> list:
        """把「mod + 下载状态 + 安装状态」聚合成一行一个 mod。"""
        mods = {m["mod_id"]: m for m in self.db.get_mods()}
        tracked = self.db.get_tracked_ids()
        installs: dict = {}
        for inst in self.db.list_installs():
            installs.setdefault(inst["mod_id"], []).append(inst)
        downloads: dict = {}
        for job in self.db.list_downloads(limit=5000):
            downloads.setdefault(job["mod_id"], []).append(job)
        # 已安装文件做一次轻量磁盘检查（只查存在性，不做 sha256）
        targets_by_install: dict = {}
        for row in self.db.all_manifest_targets():
            targets_by_install.setdefault(row["install_id"], []).append(row["target_path"])
        # 可离线重装：安装记录里保存的压缩包还在，或下载目录里有 "<mod_id>-" 前缀的包
        archive_by_mod: dict = {}
        for inst in self.db.list_installs():
            for path in self.db.list_install_archives(inst["id"]):
                if path and os.path.isfile(path):
                    archive_by_mod[int(inst["mod_id"])] = True
        download_prefixes = set()
        try:
            for name in os.listdir(paths.downloads_dir()):
                head = name.split("-", 1)[0]
                if head.isdigit():
                    download_prefixes.add(int(head))
        except OSError:
            pass

        all_ids = set(tracked) | set(installs) | set(downloads)
        rows = []
        for mid in all_ids:
            mod = mods.get(mid) or {}
            inst_list = sorted(installs.get(mid, []), key=lambda i: i["id"], reverse=True)
            deployed = [i for i in inst_list if i["status"] == "deployed"]
            analyzed = [i for i in inst_list if i["status"] == "analyzed"]
            failed_inst = [i for i in inst_list
                           if i["status"] in ("failed", "uninstall_failed")]
            uninstall_failed = [i for i in inst_list
                                if i["status"] == "uninstall_failed"]
            dl_list = downloads.get(mid, [])
            by_status = {}
            for job in dl_list:
                by_status[job["status"]] = by_status.get(job["status"], 0) + 1
            active = sum(by_status.get(k, 0) for k in
                         ("queued", "authorizing", "authorized", "downloading"))
            done_ids = [j["id"] for j in dl_list if j["status"] == "done"]
            installed_version = deployed[0].get("version") or "" if deployed else ""
            latest = mod.get("version") or ""
            update_available = bool(
                deployed and latest and installed_version and latest != installed_version)
            checked_files = 0
            missing_files = 0
            for inst in deployed:
                for target in targets_by_install.get(inst["id"], []):
                    checked_files += 1
                    if not os.path.isfile(target):
                        missing_files += 1

            if not mod:
                state = "hidden"
            elif active:
                state = "authorizing" if by_status.get("authorizing") or \
                    by_status.get("authorized") else "downloading"
            elif done_ids and not deployed:
                state = "ready_install"
            elif deployed and missing_files:
                state = "incomplete"
            elif deployed:
                state = "installed"
            elif uninstall_failed:
                state = "uninstall_failed"
            elif by_status.get("failed"):
                state = "failed"
            else:
                state = "not_downloaded"

            # 三分类快捷筛选：已安装 / 已下载（待安装）/ 未安装
            if deployed:
                bucket = "installed"
            elif done_ids:
                bucket = "downloaded"
            else:
                bucket = "not_installed"

            rows.append({
                "mod_id": mid,
                "name": mod.get("name") or f"（详情缺失）#{mid}",
                "author": mod.get("author") or "",
                "category": mod.get("category") or "",
                "version": latest,
                "updated_at": mod.get("updated_at") or "",
                "url": mod.get("url") or nx.NexusClient.web_mod_url(mid),
                "adult": bool(mod.get("adult")),
                "hidden": not mod,
                "tracked": mid in tracked,
                "downloads": {
                    "active": active,
                    "queued": by_status.get("queued", 0),
                    "authorizing": by_status.get("authorizing", 0)
                    + by_status.get("authorized", 0),
                    "downloading": by_status.get("downloading", 0),
                    "done": len(done_ids),
                    "failed": by_status.get("failed", 0),
                    "canceled": by_status.get("canceled", 0),
                    "done_ids": done_ids,
                },
                "install": {
                    "installed": bool(deployed),
                    "install_ids": [i["id"] for i in deployed],
                    "installed_version": installed_version,
                    "install_type": deployed[0].get("install_type") or "" if deployed else "",
                    "files_count": deployed[0].get("files_count") or 0 if deployed else 0,
                    "pending": len(analyzed),
                    "failed": len(failed_inst),
                    "uninstall_failed": len(uninstall_failed),
                    "checked_files": checked_files,
                    "missing_files": missing_files,
                },
                "update_available": update_available,
                "state": state,
                "bucket": bucket,
                "reinstall_available": bool(
                    not deployed
                    and (int(mid) in archive_by_mod or int(mid) in download_prefixes)),
            })
        state_order = {"authorizing": 0, "downloading": 1, "ready_install": 2,
                       "installed": 3, "incomplete": 4, "uninstall_failed": 5,
                       "failed": 6, "not_downloaded": 7, "hidden": 8}
        rows.sort(key=lambda r: (state_order.get(r["state"], 9),
                                 r["updated_at"] or ""), reverse=False)
        return rows

    def batch_mod_action(self, action: str, mod_ids, progress=None,
                         skip_variants=None) -> dict:
        """在统一模组页做批量操作：download / install / uninstall / clean-downloads。"""
        ids = [int(i) for i in (mod_ids or [])]
        if not ids:
            raise ValueError("没有选中任何 mod")
        if action == "download":
            return self.enqueue_downloads_batch(ids, progress=progress)
        if action == "clean-downloads":
            removed = 0
            for mid in ids:
                for job in [j for j in self.db.list_downloads(limit=5000)
                            if j["mod_id"] == mid]:
                    self.downloads.delete_record(job["id"])
                    removed += 1
            return {"removed": removed}

        details, errors = [], []
        if action == "install":
            for index, mid in enumerate(ids):
                if progress:
                    progress(index + 1, max(1, len(ids)),
                             f"安装第 {index + 1}/{len(ids)} 个 mod…")
                done_ids = [j["id"] for j in self.db.list_downloads(limit=5000)
                            if j["mod_id"] == mid and j["status"] == "done"]
                if not done_ids:
                    details.append({"mod_id": mid, "status": "skip",
                                    "reason": "没有已下载完成、可安装的文件"})
                    continue
                try:
                    analysis = self.analyze_downloads(done_ids, skip_variants=skip_variants)
                    if analysis.get("needs_variant"):
                        details.append({"mod_id": mid, "status": "needs_variant",
                                        "name": analysis.get("name", ""),
                                        "variants": analysis.get("variants") or []})
                        continue
                    deploy_result = self.deploy_install(analysis["install_id"])
                    details.append({"mod_id": mid, "status": "done",
                                    "install_id": analysis["install_id"],
                                    "files": deploy_result.get("files", 0),
                                    "name": analysis.get("name", "")})
                except Exception as e:  # noqa: BLE001
                    errors.append({"mod_id": mid, "error": str(e)})
        elif action == "uninstall":
            for index, mid in enumerate(ids):
                if progress:
                    progress(index + 1, max(1, len(ids)),
                             f"卸载第 {index + 1}/{len(ids)} 个 mod…")
                targets = [i for i in self.db.list_installs()
                           if i["mod_id"] == mid
                           and i["status"] in ("deployed", "uninstall_failed")]
                if not targets:
                    details.append({"mod_id": mid, "status": "skip",
                                    "reason": "没有已安装的记录"})
                    continue
                for inst in targets:
                    try:
                        result = deploy_mod.uninstall(self.db, inst["id"])
                        if result.get("partial"):
                            details.append({"mod_id": mid, "status": "partial",
                                            "install_id": inst["id"],
                                            "message": result.get("message", "")})
                            errors.append({"mod_id": mid, "install_id": inst["id"],
                                           "error": result.get("message", "卸载失败")})
                        else:
                            details.append({"mod_id": mid, "status": "done",
                                            "removed": result.get("removed", 0),
                                            "restored": result.get("restored", 0)})
                    except Exception as e:  # noqa: BLE001
                        errors.append({"mod_id": mid, "install_id": inst["id"],
                                       "error": str(e)})
        else:
            raise ValueError(f"未知的批量操作：{action}")
        return {"action": action, "details": details, "errors": errors}

    def prune_downloads(self, keep_hours: int = 24, keep_done: bool = False) -> dict:
        removed = self.db.prune_downloads(keep_hours=keep_hours, keep_done=keep_done)
        if removed:
            log.info("清理下载队列记录 %s 条", removed)
        return {"removed": removed}

    # ---------- 下载目录 ----------
    def download_dir(self) -> str:
        return paths.downloads_dir()

    def default_download_dir(self) -> str:
        return paths.default_downloads_dir()

    def set_download_dir(self, path: str, move_existing: bool = True,
                         progress=None) -> dict:
        """修改下载目录：可把已下载的压缩包一起搬过去（同盘改名，跨盘复制）。"""
        current = paths.downloads_dir()
        default = paths.default_downloads_dir()
        target = (path or "").strip().strip('"').strip("'")
        target = os.path.normpath(target) if target else default
        if not os.path.isabs(target):
            raise ValueError("请填写绝对路径（例如 D:\\NexusDownloads）")
        is_default = os.path.normcase(target) == os.path.normcase(default)
        if os.path.normcase(target) == os.path.normcase(current):
            return {"path": target, "moved": 0, "failed": [], "rewritten": 0,
                    "changed": False, "is_default": is_default}
        if self.db.count_active_downloads() > 0:
            raise ValueError("还有未完成的下载任务，请等它们完成或取消后再修改下载目录")
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            raise ValueError(f"无法创建目标目录：{e}") from None
        if not os.path.isdir(target):
            raise ValueError("目标路径不是一个目录")
        probe = os.path.join(target, ".cpmgr_write_test")
        try:
            with open(probe, "w", encoding="utf-8") as f:
                f.write("x")
            os.remove(probe)
        except OSError as e:
            raise ValueError(f"目标目录不可写：{e}") from None

        moved, failed = 0, []
        if move_existing and os.path.isdir(current):
            names = [n for n in os.listdir(current)
                     if os.path.isfile(os.path.join(current, n))]
            total = len(names)
            for i, name in enumerate(names):
                if progress:
                    progress(i + 1, max(1, total), f"移动已下载文件 {i + 1}/{total}")
                src = os.path.join(current, name)
                dst = os.path.join(target, name)
                try:
                    os.replace(src, dst)      # 同盘：瞬时
                    moved += 1
                except OSError:
                    try:                      # 跨盘：复制后删源
                        shutil.copy2(src, dst)
                        os.remove(src)
                        moved += 1
                    except OSError as e:      # noqa: BLE001
                        failed.append(f"{name}: {e}")

        self.db.set_setting("download_dir", "" if is_default else target)
        paths.set_downloads_override(None if is_default else target)
        rewritten = self.db.rewrite_paths(current, target) if moved else 0
        log.info("下载目录改为 %s（移动 %s 个文件，失败 %s，重写路径 %s）",
                 target, moved, len(failed), rewritten)
        return {"path": target, "moved": moved, "failed": failed,
                "rewritten": rewritten, "changed": True, "is_default": is_default}

    def open_dir(self, path: str = "") -> dict:
        """在资源管理器里打开数据/下载/游戏目录（只允许这几个）。"""
        target = os.path.normpath(path) if path else paths.downloads_dir()
        game_path = self.game_path()
        allowed = {os.path.normcase(paths.app_dir()),
                   os.path.normcase(paths.downloads_dir())}
        if game_path:
            allowed.add(os.path.normcase(game_path))
        if os.path.normcase(target) not in allowed:
            raise ValueError("只能打开管理器自己的数据/下载目录或游戏目录")
        if not os.path.isdir(target):
            raise ValueError("目录不存在")
        try:
            os.startfile(target)  # noqa: S606
        except (AttributeError, OSError) as e:
            raise ValueError(f"打开目录失败：{e}") from None
        return {"opened": target}

    # ---------- 前置依赖 ----------
    def _requirements(self, mod_ids, progress=None) -> dict:
        """确保这些 mod 的依赖信息已缓存（GraphQL 批量）。"""
        client = self.client_or_raise()
        mod_ids = [int(m) for m in mod_ids]
        missing = [m for m in mod_ids if not self.db.has_requirement_scan(m)]
        if missing:
            batch = {}
            failed = set()
            try:
                batch = client.mod_requirements(missing, progress=progress)
            except nx.NexusError as e:
                log.warning("批量取依赖失败（%s），降级逐个", e.message)
                for i, mid in enumerate(missing):
                    try:
                        batch[mid] = client.mod_requirements([mid]).get(mid, [])
                    except nx.NexusError:
                        batch[mid] = []
                        failed.add(mid)
                    if progress:
                        progress(i + 1, len(missing),
                                 f"逐个解析依赖 {i + 1}/{len(missing)}")
            for mid, reqs in batch.items():
                if mid in failed:
                    # 网络失败不要缓存成"无依赖"，下次还能重试
                    continue
                self.db.replace_requirements(mid, reqs)
        return {mid: self.db.get_requirements(mid) for mid in mod_ids}

    def _mod_installed(self, mod_id) -> bool:
        if self.db.is_mod_installed(mod_id):
            return True
        return game.core_mod_installed(int(mod_id), self.game_path())

    def dependency_report(self, mod_ids, progress=None) -> dict:
        """检查这些 mod 的前置依赖：缺哪些、哪些已装、哪些在队列里。"""
        self.client_or_raise()
        mod_ids = [int(m) for m in (mod_ids or [])]
        reqs = self._requirements(mod_ids, progress)
        seen = {}
        for mid in mod_ids:
            for req in reqs.get(mid, []):
                rid = int(req["req_mod_id"])
                if rid == mid or rid in seen:
                    continue
                seen[rid] = {"mod_id": rid,
                             "name": req.get("req_name") or f"#{rid}",
                             "notes": req.get("notes") or "",
                             "optional": bool(req.get("optional"))}
        required, optional, installed = [], [], []
        for rid, entry in seen.items():
            if self._mod_installed(rid):
                installed.append({**entry, "status": "installed"})
                continue
            active = self.db.find_active_download_by_mod(rid)
            item = {**entry, "status": "queued" if active else "missing"}
            (optional if entry["optional"] else required).append(item)
        missing_required = [e for e in required if e["status"] == "missing"]
        return {
            "checked": mod_ids,
            "required": required,
            "optional": optional,
            "installed": installed,
            "missing_required": len(missing_required),
            "missing_names": [e["name"] for e in missing_required],
            "game_path": self.game_path(),
            "installed_known": sorted(e["mod_id"] for e in installed),
        }

    def install_dependencies(self, mod_ids, include_optional: bool = False,
                             progress=None) -> dict:
        """把缺失的前置（含多级依赖）按 mod ID 解析并加入下载队列。"""
        self.client_or_raise()
        targets = [int(m) for m in (mod_ids or [])]
        frontier = list(targets)
        visited = set(targets)
        missing = {}
        depth = 0
        while frontier and depth < 3:
            reqs = self._requirements(frontier)
            nxt = []
            for mid in frontier:
                for req in reqs.get(mid, []):
                    rid = int(req["req_mod_id"])
                    if not rid or rid in visited:
                        continue
                    if bool(req.get("optional")) and not include_optional:
                        continue
                    visited.add(rid)
                    nxt.append(rid)
                    if not self._mod_installed(rid) \
                            and not self.db.find_active_download_by_mod(rid):
                        missing[rid] = req.get("req_name") or f"#{rid}"
            frontier = nxt
            depth += 1

        added, skipped = [], []
        todo = list(missing.items())
        for i, (rid, name) in enumerate(todo):
            if progress:
                progress(i + 1, max(1, len(todo)), f"加入前置 {i + 1}/{len(todo)}")
            try:
                mod = self._ensure_mod(rid)
                dl = self._enqueue_mod_by_id(rid)
                if dl:
                    added.append({"mod_id": rid, "download_id": dl,
                                  "name": mod.get("name") or name})
                else:
                    skipped.append({"mod_id": rid, "name": name,
                                    "reason": "已在下载队列中"})
            except Exception as e:  # noqa: BLE001 单个前置失败不影响其它
                skipped.append({"mod_id": rid, "name": name, "reason": str(e)})
        log.info("装前置：目标=%s 新增=%s 跳过=%s 深度=%s", targets, len(added),
                 len(skipped), depth)
        return {"added": added, "skipped": skipped, "total": len(todo),
                "targets": targets}

    # ---------- 按 mod ID 安装 ----------
    def _ensure_mod(self, mod_id) -> dict:
        mod_id = int(mod_id)
        mod = self.db.get_mod(mod_id)
        if not mod:
            found, _missing = self.client_or_raise().batch_mod_details([mod_id])
            if mod_id not in found:
                raise ValueError(f"mod {mod_id} 不存在或已下架")
            self.db.upsert_mod(_mod_from_node(found[mod_id]))
            mod = self.db.get_mod(mod_id)
        if not self.db.get_files(mod_id):
            raw = self.client_or_raise().mod_files_graphql(mod_id)
            rows = [nx.NexusClient.normalize_file(mod_id, f) for f in raw]
            rows = [r for r in rows if r.get("file_id")]
            if rows:
                self.db.upsert_files(mod_id, rows)
        return mod or {}

    def _enqueue_mod_by_id(self, mod_id):
        mod_id = int(mod_id)
        mod = self._ensure_mod(mod_id)
        files = self.db.get_files(mod_id)
        main = nx.NexusClient.pick_main_file(files)
        if not main:
            raise ValueError(f"mod {mod_id} 没有可下载的文件")
        file_id = int(main["file_id"])
        if self.db.find_active_download(mod_id, file_id):
            return None
        expected = int(float(main.get("size_kb") or 0) * 1024)
        return self.db.new_download(mod_id, file_id, "auto", expected)

    def install_mods_by_id(self, mod_ids, progress=None) -> dict:
        """按 Nexus mod ID 直接加入下载队列（不需要先 Track 它）。"""
        self.client_or_raise()
        ids = [int(x) for x in (mod_ids or [])]
        added, skipped = [], []
        for i, mid in enumerate(ids):
            if progress:
                progress(i + 1, max(1, len(ids)), f"解析 mod {mid}")
            try:
                mod = self._ensure_mod(mid)
                dl = self._enqueue_mod_by_id(mid)
                if dl:
                    added.append({"mod_id": mid, "download_id": dl,
                                  "name": mod.get("name") or f"#{mid}"})
                else:
                    skipped.append({"mod_id": mid, "reason": "已在下载队列中"})
            except Exception as e:  # noqa: BLE001
                skipped.append({"mod_id": mid, "reason": str(e)})
        return {"added": added, "skipped": skipped}

    def download_rows(self) -> list:
        rows = []
        now = datetime.now(timezone.utc)
        for job in self.db.list_downloads():
            mod = self.db.get_mod(job["mod_id"]) or {}
            file_row = self.db.get_file(job["file_id"]) or {}
            row = dict(job)
            row["mod_name"] = mod.get("name") or f"#{job['mod_id']}"
            row["file_name"] = file_row.get("file_name") or ""
            row["auth_url"] = (nx.NexusClient.web_file_url(job["mod_id"], job["file_id"])
                               if job["status"] == "authorizing" else "")
            left = 0
            if job["status"] == "authorizing" and job.get("updated_at"):
                try:
                    age = (now - datetime.fromisoformat(job["updated_at"])).total_seconds()
                    left = max(0, int(15 * 60 - age))
                except ValueError:
                    left = 0
            row["auth_seconds_left"] = left
            # 记录显示"已完成"但文件其实没了（被杀软/清理工具删除）→ 让 UI 提示重下
            if job["status"] == "done" and (
                    not row.get("path") or not os.path.isfile(row["path"])):
                row["file_missing"] = True
            else:
                row["file_missing"] = False
            rows.append(row)
        return rows

    def import_manual_file(self, path: str, mod_id=None, file_id=None) -> dict:
        if not path or not os.path.isfile(path):
            raise ValueError("文件不存在")
        mod_id, file_id = int(mod_id or 0), int(file_id or 0)
        file_row = self.db.get_file(file_id) if file_id else None
        expected = int(float(file_row["size_kb"] or 0) * 1024) if file_row else 0
        dl_id = self.db.new_download(mod_id, file_id, "manual", expected)
        self.db.update_download(dl_id, status="done", path=os.path.abspath(path))
        return {"download_id": dl_id}

    # ---------- 安装 ----------
    def analyze_download(self, download_id: int, progress=None,
                         skip_variants=None) -> dict:
        """单文件分析（兼容旧接口）。"""
        return self.analyze_downloads([download_id], progress=progress,
                                      skip_variants=skip_variants)

    def analyze_downloads(self, download_ids, progress=None,
                          skip_variants=None) -> dict:
        """把一个 mod 的多个下载文件解压到同一暂存目录，合并成**一次安装**。

        适合「本体 + 补丁」「分卷」这类需要下载多个文件的 mod。
        """
        ids = [int(i) for i in (download_ids or []) if i]
        if not ids:
            raise ValueError("没有指定下载文件")
        jobs = []
        for dl_id in ids:
            job = self.db.get_download(dl_id)
            if not job:
                raise ValueError(f"下载任务 {dl_id} 不存在")
            if job["status"] != "done":
                raise ValueError(f"下载任务 {dl_id} 还没有下载完成")
            archive_path = job.get("path") or ""
            if not archive_path or not os.path.isfile(archive_path):
                self.db.update_download(
                    dl_id, status="failed",
                    error="下载的压缩包已不存在（可能被杀毒软件隔离或手动删除），请重试下载")
                raise ValueError(
                    f"下载的压缩包已不存在（任务 {dl_id}）。可能被杀毒软件隔离、磁盘清理或手动删除。\n"
                    "已在下载队列里标记为失败，点「重试」即可重新下载。")
            if os.path.getsize(archive_path) <= 0:
                self.db.update_download(dl_id, status="failed",
                                        error="下载的压缩包是空文件，请重新下载")
                raise ValueError(f"下载的压缩包是空文件（任务 {dl_id}），请按「重试」重新下载。")
            jobs.append(job)

        mod_ids = {int(j["mod_id"]) for j in jobs}
        if len(mod_ids) > 1:
            raise ValueError("只能把同一个 mod 的多个文件合并安装")
        mod_id = mod_ids.pop()
        result = self._analyze_archives(
            mod_id, jobs[0]["file_id"], [j["path"] for j in jobs],
            progress=progress, skip_variants=skip_variants)
        if result.get("needs_variant"):
            result.update({"download_ids": ids, "download_count": len(jobs)})
            return result
        self.db.add_install_downloads(result["install_id"], ids)
        result.update({"download_ids": ids, "download_count": len(jobs)})
        return result

    @staticmethod
    def _variant_candidates(duplicates) -> list:
        """从冲突的源路径里推断「变体」候选名，例如 BIG BREAST ONLY / BIG BREAST + BIG BOOTY。"""
        paths = []
        for dup in duplicates or []:
            for src in dup.get("sources") or []:
                parts = [p for p in str(src).replace("\\", "/").split("/") if p]
                if parts:
                    paths.append(parts)
        if len(paths) < 2:
            return []
        maxlen = max(len(p) for p in paths)
        diffs = {}
        for i in range(maxlen):
            vals = {p[i] for p in paths if i < len(p)}
            if len(vals) > 1:
                diffs[i] = sorted(vals)
        exts = (".archive", ".xl", ".yaml", ".yml", ".json", ".csv", ".txt",
                ".ini", ".reds", ".lua", ".mesh", ".ent", ".app")
        for i in sorted(diffs):
            vals = diffs[i]
            if all(not v.lower().endswith(exts) for v in vals):
                return vals
        return []

    _LEGAL_TOPS = {"archive", "bin", "r6", "red4ext", "mods", "engine", "tools"}

    def _variant_names(self, detected) -> list:
        """找出「同一批文件名出现在多个目录、且各目录还有独有文件」的目录名。

        这类目录基本就是变体（例如 BIG BREAST ONLY / BIG BREAST + BIG BOOTY /
        BIG BREAST - VANILLA BUTT）。只有完全重复、没有任何独有文件的目录
        （例如同一个包被复制到两个文件夹）不会被当成变体。
        """
        parents: dict = {}
        for item in detected.mapping:
            parts = [p for p in str(item.get("src") or "").replace("\\", "/").split("/") if p]
            index = next((i for i, p in enumerate(parts)
                          if p.lower() in self._LEGAL_TOPS), None)
            if index is None or index == 0:
                continue
            parent = parts[index - 1]
            parents.setdefault(parent, set()).add(parts[-1].lower())
        if len(parents) < 2:
            return []
        names = list(parents)
        variant = set()
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                first, second = parents[names[i]], parents[names[j]]
                if not (first & second):
                    continue
                if (first - second) or (second - first):
                    variant.add(names[i])
                    variant.add(names[j])
        return sorted(variant)

    def _exclude_variant_dirs(self, staging: str, names) -> int:
        """把未选中的变体目录移出暂存目录（移到同级的 excluded-* 目录，不删除）。"""
        names = {n for n in (names or []) if n}
        if not names:
            return 0
        excluded_root = os.path.join(
            os.path.dirname(os.path.abspath(staging)),
            "excluded-" + os.path.basename(os.path.abspath(staging)))
        moved = 0
        for root, dirs, _files in os.walk(staging, topdown=True):
            keep = []
            for name in dirs:
                if name in names:
                    src_dir = os.path.join(root, name)
                    dst_dir = os.path.join(excluded_root, f"{moved:03d}-{name}")
                    os.makedirs(os.path.dirname(dst_dir), exist_ok=True)
                    shutil.move(src_dir, dst_dir)
                    moved += 1
                else:
                    keep.append(name)
            dirs[:] = keep
        return moved

    def _analyze_archives(self, mod_id: int, file_id: int, archive_paths,
                          progress=None, skip_variants=None) -> dict:
        """把若干本地压缩包解压到同一暂存目录 → 识别 → 计划 → 生成安装记录。

        如果检测到多套变体（同一目标对应多份文件，或不同目录包含各自的独有文件），
        返回 ``{"needs_variant": True, "variants": [...]}``，由前端让用户勾选要
        **跳过**的变体目录，再带 ``skip_variants`` 重新分析。
        """
        sources = [p for p in (archive_paths or []) if p]
        if not sources:
            raise ValueError("没有可用的压缩包")
        for src in sources:
            if not os.path.isfile(src):
                raise ValueError(f"压缩包已不存在：{src}\n请重新下载后再安装。")
            if os.path.getsize(src) <= 0:
                raise ValueError(f"压缩包是空文件：{src}\n请重新下载后再安装。")
        game_path = self.game_path()
        if not game_path:
            raise ValueError("请先在设置里指定游戏目录")

        mod = self.db.get_mod(int(mod_id)) or {}
        file_row = self.db.get_file(int(file_id)) or {}
        staging = os.path.join(paths.staging_dir(), f"mod-{int(mod_id)}")
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)

        total = len(sources) + 2
        for index, src in enumerate(sources):
            if progress:
                progress(index, total,
                         f"解压第 {index + 1}/{len(sources)} 个文件…")
            archive.extract(src, staging)
        name = mod.get("name") or file_row.get("name") or f"mod {int(mod_id)}"
        if progress:
            progress(len(sources), total, "识别目录结构…")
        detected = detect.detect(staging)
        if progress:
            progress(len(sources) + 1, total, "生成部署计划…")
        skips = [str(v) for v in (skip_variants or []) if v]
        detected_variants = self._variant_names(detected)
        if detected_variants and not skips:
            return {"needs_variant": True, "mod_id": int(mod_id), "name": name,
                    "variants": detected_variants, "duplicates": [],
                    "archive_paths": sources, "archive_count": len(sources)}
        if skips:
            self._exclude_variant_dirs(staging, skips)
            detected = detect.detect(staging)
        try:
            plan = planner.build(staging, detected, game_path, self.db,
                                 doc_folder=name)
        except planner.PlanDuplicateError as e:
            variants = self._variant_candidates(e.duplicates) or self._variant_names(detected)
            return {"needs_variant": True, "mod_id": int(mod_id), "name": name,
                    "variants": variants, "duplicates": e.duplicates,
                    "archive_paths": sources, "archive_count": len(sources)}

        install_id = self.db.new_install(
            int(mod_id), int(file_id) or 0, name, mod.get("version") or "",
            detected.kind, staging, game_path)
        self.db.update_install(install_id, files_count=plan.files,
                               bytes=plan.total_bytes)
        self.db.add_install_archives(install_id, sources)
        if progress:
            progress(total, total, "完成")
        return {"install_id": install_id, "mod_id": int(mod_id), "name": name,
                "archive_paths": sources, "archive_count": len(sources),
                "detected": detected.to_dict(), "plan": plan.to_dict(),
                "game": self.game}


    def _local_archives(self, mod_id: int) -> list:
        """找该 mod 本地还留着的压缩包（装过/下过都算），用于离线重装。"""
        found = []
        for inst in self.db.list_installs():
            if int(inst["mod_id"]) != int(mod_id):
                continue
            for p in self.db.list_install_archives(inst["id"]):
                if p and os.path.isfile(p) and p not in found:
                    found.append(p)
        if found:
            return found
        # 旧安装没记录路径时，按 Nexus 文件名前缀 "<mod_id>-" 在下载目录里找
        prefix = f"{int(mod_id)}-"
        for folder in (paths.downloads_dir(),):
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                if not name.startswith(prefix):
                    continue
                if name.lower().rsplit(".", 1)[-1] not in ("zip", "7z", "rar"):
                    continue
                path = os.path.join(folder, name)
                if os.path.isfile(path) and path not in found:
                    found.append(path)
        return found

    def reinstall_mod(self, mod_id: int, skip_variants=None, progress=None) -> dict:
        """用本地残留的压缩包直接重装（不需要重新下载）；支持先跳过变体。"""
        mod_id = int(mod_id)
        sources = self._local_archives(mod_id)
        if not sources:
            raise ValueError(
                "找不到这个 mod 的本地压缩包（下载目录里也没有）。\n"
                "请在「模组」页重新下载后再安装。")
        history = [i for i in self.db.list_installs()
                   if int(i["mod_id"]) == mod_id]
        file_id = int(history[-1]["file_id"]) if history else 0
        analysis = self._analyze_archives(
            mod_id, file_id, sources, progress=progress,
            skip_variants=skip_variants)
        if analysis.get("needs_variant"):
            return analysis
        result = self.deploy_install(analysis["install_id"], progress=progress)
        result.update({"name": analysis.get("name", ""),
                       "install_id": analysis["install_id"]})
        return result

    def install_mod_variants(self, mod_id: int, skip_variants, progress=None) -> dict:
        """多套变体的 mod：跳过用户勾选的变体后安装其余（复用已下载的压缩包）。"""
        mod_id = int(mod_id)
        skips = [str(v) for v in (skip_variants or []) if v]
        if not skips:
            raise ValueError("没有指定要跳过的变体")
        done_ids = [j["id"] for j in self.db.list_downloads(limit=5000)
                    if j["mod_id"] == mod_id and j["status"] == "done"]
        if not done_ids:
            raise ValueError("没有已下载完成、可安装的文件")
        analysis = self.analyze_downloads(done_ids, progress=progress,
                                          skip_variants=skips)
        if analysis.get("needs_variant"):
            options = "、".join(analysis.get("variants") or []) or "（未识别）"
            raise ValueError(f"还有变体冲突，请再选择要跳过的变体：{options}")
        result = self.deploy_install(analysis["install_id"], progress=progress)
        result.update({"name": analysis.get("name", ""),
                       "install_id": analysis["install_id"]})
        return result

    def deploy_install(self, install_id: int, progress=None) -> dict:
        inst = self.db.get_install(install_id)
        if not inst:
            raise ValueError("安装记录不存在")
        game_path = self.game_path() or inst.get("game_path") or ""
        if not game_path:
            raise ValueError("请先设置游戏目录")
        detected = detect.detect(inst["staging_path"])
        plan = planner.build(inst["staging_path"], detected, game_path, self.db,
                             doc_folder=inst.get("name") or "")
        result = deploy_mod.deploy(self.db, install_id, plan, game_path, progress=progress)
        result.update({"install_id": install_id, "detected": detected.to_dict(),
                       "plan": plan.to_dict()})
        # 装完就把关联的下载记录清掉（多文件合并安装时包括全部文件）
        linked = self.db.list_install_downloads(install_id)
        if linked:
            self.db.delete_downloads(linked)
            self.db.clear_install_downloads(install_id)
        self.db.prune_downloads()
        return result

    def batch_analyze(self, download_ids, progress=None, skip_variants=None) -> dict:
        """批量分析：同一个 mod 的多个文件会自动合并成一次安装。"""
        ids = [int(i) for i in (download_ids or [])]
        groups, order = {}, []
        for dl_id in ids:
            job = self.db.get_download(dl_id)
            if not job:
                continue
            mid = int(job["mod_id"])
            if mid not in groups:
                groups[mid] = []
                order.append(mid)
            groups[mid].append(dl_id)

        results, errors, variant_needed = [], [], []
        total = len(order)
        for i, mid in enumerate(order):
            if progress:
                progress(i + 1, max(1, total), f"分析第 {i + 1}/{total} 个 mod…")
            try:
                analysis = self.analyze_downloads(groups[mid],
                                                  skip_variants=skip_variants)
                if analysis.get("needs_variant"):
                    variant_needed.append(analysis)
                else:
                    results.append(analysis)
            except Exception as e:  # noqa: BLE001 单个失败不影响其它
                errors.append({"mod_id": mid, "download_ids": groups[mid],
                               "error": str(e)})
        return {"results": results, "errors": errors,
                "variant_needed": variant_needed}

    def batch_deploy(self, install_ids, progress=None) -> dict:
        install_ids = [int(i) for i in (install_ids or [])]
        deployed, errors = [], []
        total = len(install_ids)
        for i, install_id in enumerate(install_ids):
            if progress:
                progress(i + 1, total, f"写入游戏目录 {i + 1}/{total}")
            try:
                result = self.deploy_install(install_id)
                deployed.append({"install_id": install_id, **result})
            except Exception as e:  # noqa: BLE001
                errors.append({"install_id": install_id, "error": str(e)})
        return {"deployed": deployed, "errors": errors}

    def install_rows(self) -> list:
        rows = []
        for inst in self.db.list_installs():
            if inst.get("status") == "removed":
                continue
            row = dict(inst)
            row["manifest_count"] = (len(self.db.list_manifest(inst["id"]))
                                     if inst["status"] == "deployed" else 0)
            mod = self.db.get_mod(inst["mod_id"]) or {}
            row["mod_name"] = mod.get("name") or inst.get("name") or ""
            row["url"] = nx.NexusClient.web_mod_url(inst["mod_id"])
            rows.append(row)
        return rows

    def uninstall_install(self, install_id: int) -> dict:
        return deploy_mod.uninstall(self.db, install_id)

    def verify_install(self, install_id: int) -> dict:
        return {"issues": deploy_mod.verify(self.db, install_id)}
