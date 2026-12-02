"""下载引擎：Premium 直下 + 免费账号 nxm 网页授权 + Range 断点续传。

并发：默认 4 个 worker（可在设置里 1–6 调整）。任务用原子 SQL 抢占，
不会重复下载；已授权任务优先，避免 15 分钟授权过期。
"""
import http.client
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime

from core import logging_setup, paths
from core.nexus import client as nx

log = logging_setup.get("downloads")
CHUNK = 1 << 16
AUTH_TIMEOUT_SECONDS = 15 * 60
MAX_WORKERS = 6
# 单次下载允许的自动续传次数（CDN 的 TLS EOF / 连接重置通常 1-2 次就恢复）
MAX_FETCH_ATTEMPTS = 6

# URL 规范化时保留的字符（% 必须保留，否则二次编码会破坏已有转义）
_SAFE_PATH = "/%:@&=+$,;~()!*'[]-._"
_SAFE_QUERY = "=&%:@+$,;~()!*'/[]-._?"


def normalize_download_uri(uri: str) -> str:
    """把 Nexus 返回的下载地址规范化成 urllib 能接受的形式。

    Nexus 的 CDN 地址里会带未经编码的原始文件名（如 "PM Pack - Panam Poses.zip"），
    其中的空格等字符会让 urllib/http.client 抛
    "URL can't contain control characters"。
    """
    raw = (uri or "").strip()
    if not raw:
        return ""
    parts = urllib.parse.urlsplit(raw)
    if not parts.scheme:
        # 极少数镜像给的是相对地址，补成绝对地址
        raw = "https://www.nexusmods.com" + (raw if raw.startswith("/") else "/" + raw)
        parts = urllib.parse.urlsplit(raw)
    path = urllib.parse.quote(parts.path, safe=_SAFE_PATH)
    query = urllib.parse.quote(parts.query, safe=_SAFE_QUERY)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query,
                                    parts.fragment))


class DownloadError(Exception):
    pass


class _Canceled(Exception):
    pass


def parse_nxm(url: str) -> dict:
    raw = (url or "").strip()
    if not raw.lower().startswith("nxm://"):
        raise ValueError("不是 nxm:// 链接")
    body = raw[len("nxm://"):]
    path, _, query = body.partition("?")
    parts = [p for p in path.split("/") if p]
    if len(parts) < 5 or parts[1] != "mods" or parts[3] != "files":
        raise ValueError("无法识别的 nxm 链接格式")
    q = urllib.parse.parse_qs(query)

    def _int(name: str, default: int = 0) -> int:
        try:
            return int((q.get(name) or [default])[0])
        except (TypeError, ValueError):
            return default

    return {"game": parts[0], "mod_id": int(parts[2]), "file_id": int(parts[4]),
            "key": (q.get("key") or [""])[0], "expires": _int("expires"),
            "user_id": _int("user_id")}


def safe_filename(name: str, fallback: str) -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or fallback


def _age_seconds(iso: str) -> float:
    try:
        dt = datetime.fromisoformat(iso)
        return (datetime.now(dt.tzinfo) - dt).total_seconds()
    except Exception:
        return 0.0


class DownloadManager:
    def __init__(self, service):
        self.svc = service
        self.db = service.db
        self.concurrency = 4
        self._stop = threading.Event()
        self._threads = []
        self._cancel = set()
        self._cancel_lock = threading.Lock()

    # ---------- 生命周期 ----------
    def start(self):
        if self._threads:
            return
        try:
            self.concurrency = max(1, min(MAX_WORKERS,
                                          int(self.svc.download_concurrency() or 4)))
        except (TypeError, ValueError):
            self.concurrency = 4
        for index in range(MAX_WORKERS):
            t = threading.Thread(target=self._worker_loop, args=(index,),
                                 name=f"dl-worker-{index}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("下载 worker 启动：并发=%s（线程池 %s）", self.concurrency, MAX_WORKERS)

    def stop(self):
        self._stop.set()

    def set_concurrency(self, value: int):
        self.concurrency = max(1, min(MAX_WORKERS, int(value or 1)))
        log.info("下载并发调整为 %s", self.concurrency)
        return self.concurrency

    # ---------- worker ----------
    def _worker_loop(self, index: int):
        while not self._stop.is_set():
            try:
                if index >= self.concurrency:
                    time.sleep(0.35)
                    continue
                job = self._claim_job()
                if job is None:
                    time.sleep(0.3)
                    continue
                self._process(job)
            except Exception:
                log.exception("下载 worker #%s 异常", index)
                time.sleep(0.8)

    def _claim_job(self):
        """挑一个任务并原子抢占；已授权（快过期）的优先。"""
        jobs = self.db.pending_downloads()
        now = time.time()
        premium = bool((self.svc.account or {}).get("is_premium"))
        for job in jobs:
            status = job["status"]
            if status == "authorized":
                expires = int(job.get("auth_expires") or 0)
                if expires and now > expires:
                    self.db.update_download(job["id"], status="failed",
                                            error="网页下载授权已过期，请重新发起下载")
                    continue
                if self.db.claim_download(job["id"], ("authorized", "queued")):
                    return self.db.get_download(job["id"])
            elif status == "queued":
                if not premium and not job.get("auth_key"):
                    self.db.update_download(job["id"], status="authorizing", error="")
                    continue
                if self.db.claim_download(job["id"], ("queued",)):
                    return self.db.get_download(job["id"])
            elif status == "authorizing":
                if _age_seconds(job.get("updated_at") or "") > AUTH_TIMEOUT_SECONDS:
                    self.db.update_download(
                        job["id"], status="failed",
                        error="等待网页授权超时（15 分钟），请重新发起下载")
        return None

    # ---------- 路径 ----------
    def _part_path(self, job) -> str:
        return os.path.join(paths.downloads_dir(),
                            f"m{job['mod_id']}-f{job['file_id']}.part")

    # ---------- 单个任务 ----------
    def _process(self, job):
        dl_id = job["id"]
        with self._cancel_lock:
            if dl_id in self._cancel:
                self._cancel.discard(dl_id)
                return
        client = self.svc.client
        if client is None:
            self.db.update_download(dl_id, status="failed", error="尚未配置 API key")
            return

        premium = bool((self.svc.account or {}).get("is_premium"))
        nxm_key = job.get("auth_key") or ""
        expires = int(job.get("auth_expires") or 0)

        if not premium and not nxm_key:
            self.db.update_download(dl_id, status="authorizing", error="")
            return
        if nxm_key and expires and time.time() > expires:
            self.db.update_download(dl_id, status="failed",
                                    error="网页下载授权已过期，请重新发起下载")
            return

        file_row = self.db.get_file(job["file_id"])
        if not file_row:
            try:
                raw = client.mod_files(job["mod_id"])
                self.db.upsert_files(job["mod_id"], raw)
                file_row = self.db.get_file(job["file_id"])
            except nx.NexusError as e:
                self.db.update_download(dl_id, status="failed", error=e.message)
                return
        if not file_row:
            self.db.update_download(dl_id, status="failed",
                                    error="Nexus 上找不到这个文件（可能已删除）")
            return

        expected = int(float(file_row.get("size_kb") or 0) * 1024)
        self.db.update_download(dl_id, status="downloading", error="",
                                bytes_total=expected or int(job.get("bytes_total") or 0))
        try:
            links = client.download_links(job["mod_id"], job["file_id"],
                                          nxm_key=nxm_key or None,
                                          expires=expires or None)
        except nx.NexusError as e:
            self.db.update_download(dl_id, status="failed", error=e.message)
            return

        target_name = safe_filename(file_row.get("file_name"),
                                    f"{job['mod_id']}-{job['file_id']}.zip")
        final_path = os.path.join(paths.downloads_dir(),
                                  f"{job['mod_id']}-{job['file_id']}-{target_name}")
        part_path = self._part_path(job)
        try:
            self._download_from_mirrors(links, part_path, dl_id, expected)
        except _Canceled:
            self.db.update_download(dl_id, status="canceled", error="已取消")
            self._remove_part(part_path)
            return
        except Exception as e:
            self.db.update_download(dl_id, status="failed", error=f"下载失败：{e}")
            return

        size = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        if expected and size and abs(size - expected) > max(1024, expected * 0.05):
            self._remove_part(part_path)
            self.db.update_download(dl_id, status="failed", bytes_done=size,
                                    error=f"文件大小异常（{size} 字节，预期约 {expected}）")
            return
        try:
            with zipfile.ZipFile(part_path) as zf:
                bad = zf.testzip()
                if bad:
                    raise DownloadError(f"压缩包校验失败：{bad}")
        except zipfile.BadZipFile:
            pass
        except DownloadError as e:
            self._remove_part(part_path)
            self.db.update_download(dl_id, status="failed", error=str(e))
            return

        try:
            os.replace(part_path, final_path)
        except OSError as e:
            self.db.update_download(dl_id, status="failed", error=f"保存失败：{e}")
            return
        self.db.update_download(dl_id, status="done", path=final_path,
                                bytes_done=size, bytes_total=size, error="")
        log.info("下载完成 job=%s → %s", dl_id, final_path)

    @staticmethod
    def _remove_part(path: str):
        try:
            os.remove(path)
        except OSError:
            pass

    def _download_from_mirrors(self, links, part_path: str, dl_id: int,
                               expected: int) -> str:
        """依次尝试 Nexus 给的多个 CDN 镜像；每个地址先做 URL 规范化。"""
        last_error = None
        for index, link in enumerate(links or []):
            uri = normalize_download_uri(link.get("uri") or "")
            if not uri:
                continue
            try:
                self._fetch(uri, part_path, dl_id, expected)
                return uri
            except _Canceled:
                raise
            except Exception as e:  # noqa: BLE001 换下一个镜像
                last_error = e
                log.warning("镜像 %s 下载失败（%s），尝试下一个",
                            link.get("name") or f"#{index + 1}", e)
        raise last_error or DownloadError("Nexus 没有返回可用的下载镜像")

    def _fetch(self, uri: str, part_path: str, dl_id: int, expected: int,
               allow_retry: bool = True):
        """带自动重试/续传的下载：CDN 常见的 TLS EOF、连接重置都靠续传恢复。"""
        last_error = None
        for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
            try:
                self._fetch_once(uri, part_path, dl_id, expected)
                try:
                    self.db.update_download(dl_id, error="")
                except Exception:  # noqa: BLE001
                    pass
                return
            except _Canceled:
                raise
            except (http.client.InvalidURL, ValueError) as e:
                # 地址本身不合法（如未编码的空格），重试没有意义
                raise DownloadError(f"下载地址无效：{e}") from None
            except urllib.error.HTTPError as e:
                if e.code == 416:
                    # 残片和服务端对不上：丢掉重下（只给一次机会）
                    self._remove_part(part_path)
                    if attempt == 1 and allow_retry:
                        last_error = DownloadError("HTTP 416")
                    else:
                        raise DownloadError("下载残片校验失败（HTTP 416），请重试") from None
                elif e.code in (408, 425, 429, 500, 502, 503, 504) \
                        and attempt < MAX_FETCH_ATTEMPTS:
                    last_error = DownloadError(f"HTTP {e.code}")
                else:
                    # 4xx 之类重试没用，直接交给镜像回退
                    raise DownloadError(f"下载服务器返回 HTTP {e.code}") from None
            except Exception as e:  # noqa: BLE001 网络类异常统一重试
                last_error = DownloadError(str(e) or e.__class__.__name__)
                if attempt >= MAX_FETCH_ATTEMPTS:
                    break
            with self._cancel_lock:
                if dl_id in self._cancel:
                    raise _Canceled()
            wait = min(20.0, 1.5 * (2 ** (attempt - 1))) + random.uniform(0, 1.2)
            log.warning("下载中断（第 %s 次尝试）：%s，%.1fs 后续传", attempt,
                        last_error, wait)
            try:
                self.db.update_download(
                    dl_id, error=f"网络中断，正在自动续传（第 {attempt} 次重试）…")
            except Exception:  # noqa: BLE001
                pass
            time.sleep(wait)
        raise DownloadError(
            f"网络中断，已自动重试 {MAX_FETCH_ATTEMPTS} 次仍失败：{last_error}")

    def _fetch_once(self, uri: str, part_path: str, dl_id: int, expected: int):
        offset = os.path.getsize(part_path) if os.path.exists(part_path) else 0
        headers = {"User-Agent": nx.UA, "Accept": "*/*"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(uri, headers=headers)
        resp = urllib.request.urlopen(req, timeout=90)
        with resp:
            status = getattr(resp, "status", 200)
            if offset and status == 206:
                content_range = resp.headers.get("Content-Range") or ""
                match = re.match(r"bytes\s+(\d+)-", content_range)
                if match and int(match.group(1)) != offset:
                    log.warning("断点位置不一致（服务端 %s，本地 %s），从头下载",
                                match.group(1), offset)
                    offset = 0
            elif offset:
                offset = 0
            content_length = int(resp.headers.get("Content-Length") or 0)
            total = offset + content_length if content_length else (expected or 0)
            mode = "ab" if offset else "wb"
            last_report = 0.0
            with open(part_path, mode) as f:
                while True:
                    with self._cancel_lock:
                        if dl_id in self._cancel:
                            raise _Canceled()
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    offset += len(chunk)
                    now = time.time()
                    if now - last_report > 0.3:
                        self.db.update_download(dl_id, bytes_done=offset,
                                                bytes_total=total or offset)
                        last_report = now
            self.db.update_download(dl_id, bytes_done=offset,
                                    bytes_total=total or offset)
        # 服务端提前断开（读到的字节数不足）也要当作中断重试
        if total and offset < total:
            raise DownloadError(f"连接提前中断（{offset}/{total} 字节）")

    # ---------- 外部动作 ----------
    def handle_nxm(self, url: str) -> dict:
        info = parse_nxm(url)
        if info["game"].lower() != paths.GAME_DOMAIN:
            raise ValueError("这个 nxm 链接不是 Cyberpunk 2077 的 mod")
        if not info["key"]:
            raise ValueError("nxm 链接里没有授权 key，请从 Nexus 页面重新点下载")
        job = self.db.find_auth_job(info["mod_id"], info["file_id"])
        if not job:
            raise ValueError("当前没有对应的下载任务。"
                             "请先在管理器里点「下载」再回到浏览器点授权。")
        self.db.update_download(job["id"], status="authorized",
                                auth_key=info["key"], auth_expires=info["expires"],
                                error="")
        log.info("收到 nxm 授权 mod=%s file=%s", info["mod_id"], info["file_id"])
        return {"download_id": job["id"], "mod_id": info["mod_id"],
                "file_id": info["file_id"]}

    def retry(self, dl_id: int, from_scratch: bool | None = None):
        """重新排队。默认保留 .part 续传；只有确认是坏包/大小异常时才从头下。"""
        job = self.db.get_download(dl_id)
        if not job:
            raise ValueError("下载任务不存在")
        if from_scratch is None:
            error = job.get("error") or ""
            from_scratch = any(key in error for key in
                               ("校验失败", "大小异常", "416", "压缩包损坏"))
        if from_scratch:
            self._remove_part(self._part_path(job))
        self.db.update_download(dl_id, status="queued", error="",
                                auth_key="", auth_expires=0,
                                bytes_done=0, path="")

    def cancel(self, dl_id: int):
        job = self.db.get_download(dl_id)
        with self._cancel_lock:
            self._cancel.add(dl_id)
        if job:
            self._remove_part(self._part_path(job))
        self.db.update_download(dl_id, status="canceled", error="已取消")

    def delete_record(self, dl_id: int):
        job = self.db.get_download(dl_id)
        if job:
            self._remove_part(self._part_path(job))
        self.db.delete_download(dl_id)
