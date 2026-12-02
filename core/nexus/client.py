"""Nexus Mods 官方 API 封装：REST v1 + GraphQL v2。

关键约束（已实测）：非 Premium 账号的 download_link 接口返回 403，
必须先用网页授权拿到的 nxm key/expires 才能换取真实下载地址。
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from core import logging_setup, paths

BASE = "https://api.nexusmods.com"
GRAPHQL_URL = "https://api.nexusmods.com/v2/graphql"
UA = "CP2077ModManager/0.1 (local tool)"

log = logging_setup.get("nexus")

# GraphQL 取文件的字段（一次请求可用别名批量查多个 mod）
GRAPHQL_FILE_FIELDS = ("fileId name category size sizeInBytes version date primary "
                       "detectedFileExtension")
FILE_CATEGORY_ORDER = {"MAIN": 0, "UPDATE": 1, "OPTIONAL": 2, "MISCELLANEOUS": 3,
                       "OLD_VERSION": 4, "ARCHIVED": 5, "REMOVED": 9}

# 错误类型
AUTH = "AUTH"
FORBIDDEN = "FORBIDDEN"
NEED_AUTHORIZATION = "NEED_AUTHORIZATION"
AUTH_INVALID = "AUTH_INVALID"
AUTH_EXPIRED = "AUTH_EXPIRED"
RATE_LIMITED = "RATE_LIMITED"
NOT_FOUND = "NOT_FOUND"
NETWORK = "NETWORK"
HTTP = "HTTP"

MOD_DETAIL_FIELDS = (
    "modId name author category status version downloads endorsements fileSize "
    "createdAt updatedAt adultContent supportsVortex directDownloadEnabled summary "
    "uploader { name }"
)


class NexusError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status
        self.detail = detail

    def to_dict(self) -> dict:
        return {"kind": self.kind, "message": self.message,
                "status": self.status, "detail": self.detail}


class NexusClient:
    def __init__(self, api_key: str):
        self.api_key = (api_key or "").strip()
        self.rate = {"hourly_limit": None, "hourly_remaining": None,
                     "daily_limit": None, "daily_remaining": None,
                     "reset": None}

    # ---------- 底层 ----------
    def _headers(self) -> dict:
        return {"apikey": self.api_key, "User-Agent": UA, "Accept": "application/json"}

    def _capture_rate(self, headers):
        if not headers:
            return
        self.rate["hourly_limit"] = headers.get("x-rl-hourly-limit", self.rate["hourly_limit"])
        self.rate["hourly_remaining"] = headers.get("x-rl-hourly-remaining",
                                                    self.rate["hourly_remaining"])
        self.rate["daily_limit"] = headers.get("x-rl-daily-limit", self.rate["daily_limit"])
        self.rate["daily_remaining"] = headers.get("x-rl-daily-remaining",
                                                   self.rate["daily_remaining"])
        self.rate["reset"] = headers.get("x-rl-hourly-reset", self.rate["reset"])

    def _open(self, url: str, method: str = "GET", body=None, timeout: int = 60):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers())
        if data is not None:
            req.add_header("Content-Type", "application/json")
        last_err = None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    self._capture_rate(resp.headers)
                    raw = resp.read().decode("utf-8", "replace")
                    try:
                        return json.loads(raw)
                    except json.JSONDecodeError:
                        return {"raw": raw}
            except urllib.error.HTTPError as e:
                self._capture_rate(e.headers)
                raw = e.read().decode("utf-8", "replace")
                raise self._http_error(e.code, raw) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = e
                if attempt < 3:
                    # 网络抖动（含 SSL EOF）时退避重试
                    time.sleep(1.5 * (attempt + 1))
        raise NexusError(NETWORK, f"网络错误（已重试 4 次）：{last_err}")

    def _http_error(self, code: int, raw: str) -> NexusError:
        detail = (raw or "").strip()[:400]
        low = detail.lower()
        if code == 401:
            return NexusError(AUTH, "API key 无效或已过期，请到 Nexus 账号设置重新生成", 401, detail)
        if code == 403:
            if "premium" in low:
                return NexusError(NEED_AUTHORIZATION,
                                  "免费账号无法通过 API 直接下载，需要先在网页上授权该文件",
                                  403, detail)
            return NexusError(FORBIDDEN, "Nexus 拒绝访问（403）", 403, detail)
        if code == 404:
            return NexusError(NOT_FOUND, "资源不存在或已被作者隐藏/删除", 404, detail)
        if code == 410:
            return NexusError(AUTH_EXPIRED, "网页下载授权已过期，请重新授权", 410, detail)
        if code == 429:
            return NexusError(RATE_LIMITED, "Nexus API 调用过于频繁，请稍后再试", 429, detail)
        return NexusError(HTTP, f"Nexus 返回 HTTP {code}", code, detail)

    # ---------- 账号 ----------
    def validate(self) -> dict:
        d = self._open(f"{BASE}/v1/users/validate.json")
        return {"user_id": d.get("user_id"), "name": d.get("name") or "",
                "is_premium": bool(d.get("is_premium")), "email": d.get("email") or ""}

    def tracked_mods(self) -> list:
        return self._open(f"{BASE}/v1/user/tracked_mods.json") or []

    # ---------- 游戏 / mod ----------
    def game_info(self, game: str = paths.GAME_DOMAIN) -> dict:
        return self._open(f"{BASE}/v1/games/{game}.json")

    def mod_info(self, mod_id: int, game: str = paths.GAME_DOMAIN) -> dict:
        return self._open(f"{BASE}/v1/games/{game}/mods/{mod_id}.json")

    def mod_files(self, mod_id: int, game: str = paths.GAME_DOMAIN) -> list:
        d = self._open(f"{BASE}/v1/games/{game}/mods/{mod_id}/files.json")
        return (d or {}).get("files") or [] if isinstance(d, dict) else (d or [])

    def graphql(self, query: str, variables: dict | None = None) -> dict:
        payload = {"query": query}
        if variables:
            payload["variables"] = variables
        d = self._open(GRAPHQL_URL, method="POST", body=payload)
        if isinstance(d, dict) and d.get("errors"):
            raise NexusError(HTTP, "GraphQL 查询失败", None,
                             json.dumps(d["errors"], ensure_ascii=False)[:300])
        return (d or {}).get("data") or {}

    def batch_mod_details(self, mod_ids, game_id: int = paths.GAME_ID):
        """用 GraphQL 别名批量取 mod 详情。返回 (found: dict, missing: list)。"""
        fields = MOD_DETAIL_FIELDS.replace("\n", " ")
        found, missing = {}, []
        ids = list(mod_ids)
        for i in range(0, len(ids), 40):
            part = ids[i:i + 40]
            parts = [
                f'm{j}: mods(count: 2, filter: {{ gameId: [{{value:"{game_id}"}}], '
                f'modId: [{{value:"{mid}"}}] }}) {{ nodes {{ {fields} }} }}'
                for j, mid in enumerate(part)
            ]
            data = self.graphql("query {\n" + "\n".join(parts) + "\n}")
            for j, mid in enumerate(part):
                nodes = (data.get(f"m{j}") or {}).get("nodes") or []
                if nodes:
                    found[int(mid)] = nodes[0]
                else:
                    missing.append(int(mid))
        return found, missing

    # ---------- 文件列表（GraphQL 批量，比 REST 快一个数量级） ----------
    def mod_files_graphql(self, mod_id: int, game_id: int = paths.GAME_ID) -> list:
        data = self.graphql(
            "query { modFiles(modId: %d, gameId: %d) { %s } }"
            % (int(mod_id), int(game_id), GRAPHQL_FILE_FIELDS))
        return data.get("modFiles") or []

    def mod_files_batch(self, mod_ids, game_id: int = paths.GAME_ID,
                        chunk: int = 40, progress=None) -> dict:
        """一次 GraphQL 请求批量取 40 个 mod 的文件列表。

        下架/隐藏的 mod 也会返回文件列表（实测不报错），因此批量调用很稳。
        返回 {mod_id: [graphql file dict]}。
        """
        out = {}
        ids = [int(i) for i in mod_ids]
        total = len(ids)
        done = 0
        for start in range(0, total, chunk):
            part = ids[start:start + chunk]
            parts = [
                f'm{j}: modFiles(modId: {mid}, gameId: {int(game_id)}) '
                f'{{ {GRAPHQL_FILE_FIELDS} }}'
                for j, mid in enumerate(part)
            ]
            data = self.graphql("query {\n" + "\n".join(parts) + "\n}")
            for j, mid in enumerate(part):
                out[mid] = data.get(f"m{j}") or []
                done += 1
                if progress:
                    progress(done, total, f"解析文件列表 {done}/{total}")
        return out

    @staticmethod
    def normalize_file(mod_id: int, raw: dict) -> dict:
        """GraphQL 文件 → 与 REST files.json 一致的行结构（供 mod_file 表使用）。"""
        size_bytes = 0
        try:
            size_bytes = int(raw.get("sizeInBytes") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        if not size_bytes:
            size_bytes = int(float(raw.get("size") or 0) * 1024)
        name = str(raw.get("name") or f"file {raw.get('fileId')}")
        ext = str(raw.get("detectedFileExtension") or "").lstrip(".")
        file_name = f"{name}.{ext}" if ext else name
        uploaded = ""
        try:
            ts = int(raw.get("date") or 0)
            if ts:
                uploaded = datetime.fromtimestamp(ts, timezone.utc).isoformat(
                    timespec="seconds")
        except (TypeError, ValueError, OSError):
            uploaded = ""
        return {
            "file_id": int(raw.get("fileId") or 0),
            "name": name,
            "category_name": str(raw.get("category") or ""),
            "file_name": file_name,
            "size_kb": round(size_bytes / 1024, 1),
            "uploaded_time": uploaded,
            "is_primary": 1 if raw.get("primary") else 0,
        }

    # ---------- 依赖关系 ----------
    def mod_requirements(self, mod_ids, game_id: int = paths.GAME_ID, chunk: int = 40,
                         progress=None) -> dict:
        """批量取 Nexus 上列出的前置依赖（可选/必需由 notes 判断）。

        返回 {mod_id: [{"mod_id","name","notes","url","optional"}]}
        """
        out = {}
        ids = [int(i) for i in mod_ids]
        total = len(ids)
        done = 0
        for start in range(0, total, chunk):
            part = ids[start:start + chunk]
            parts = []
            for j, mid in enumerate(part):
                parts.append(
                    f'm{j}: mods(count: 1, filter: {{ gameId: [{{value:"{int(game_id)}"}}], '
                    f'modId: [{{value:"{mid}"}}] }}) {{ nodes {{ modId name '
                    f'modRequirements {{ nexusRequirements {{ nodes '
                    f'{{ modId modName notes url }} }} }} }} }}')
            data = self.graphql("query {\n" + "\n".join(parts) + "\n}")
            for j, mid in enumerate(part):
                nodes = (data.get(f"m{j}") or {}).get("nodes") or []
                reqs = []
                if nodes:
                    req_block = (nodes[0].get("modRequirements") or {})
                    for node in (req_block.get("nexusRequirements") or {}).get("nodes") or []:
                        try:
                            rid = int(node.get("modId") or 0)
                        except (TypeError, ValueError):
                            rid = 0
                        notes = str(node.get("notes") or "")
                        reqs.append({
                            "mod_id": rid,
                            "name": str(node.get("modName") or ""),
                            "notes": notes,
                            "url": str(node.get("url") or ""),
                            "optional": "optional" in notes.lower(),
                        })
                out[mid] = reqs
                done += 1
                if progress:
                    progress(done, total, f"解析前置依赖 {done}/{total}")
        return out

    @staticmethod
    def pick_main_files(files: list) -> list:
        """挑出该 mod 需要下载的"主文件"（可能多个：分卷/本体+补丁）。

        规则：有 primary 标记 → 所有 primary；否则所有 MAIN 分类；
        再否则非归档/旧版；最后兜底全部。按上传时间倒序。
        兼容数据库归一化行（file_id/is_primary/uploaded_at）与 GraphQL 原始字典
        （fileId/primary/date）。
        """
        if not files:
            return []

        def file_id(f):
            raw = f.get("file_id")
            if raw is None:
                raw = f.get("fileId")
            try:
                return int(raw or 0)
            except (TypeError, ValueError):
                return 0

        def category(f):
            return str(f.get("category") or f.get("category_name") or "").upper()

        def is_primary(f):
            return bool(f.get("is_primary") or f.get("primary"))

        def uploaded_key(f):
            raw = (f.get("uploaded_at") or f.get("uploaded_time")
                   or f.get("date") or "")
            try:
                return (1, int(raw), "")
            except (TypeError, ValueError):
                return (0, 0, str(raw))

        primaries = [f for f in files if is_primary(f)]
        mains = [f for f in files if category(f) == "MAIN"]
        candidates = (primaries or mains
                      or [f for f in files
                          if category(f) not in ("REMOVED", "ARCHIVED", "OLD_VERSION")]
                      or list(files))
        seen, out = set(), []
        for f in sorted(candidates, key=uploaded_key, reverse=True):
            fid = file_id(f)
            if not fid or fid in seen:
                continue
            seen.add(fid)
            out.append(f)
        return out

    @staticmethod
    def pick_main_file(files: list):
        """兼容旧接口：只取推荐列表里的第一个。"""
        chosen = NexusClient.pick_main_files(files)
        return chosen[0] if chosen else None

    # ---------- 下载 ----------
    def download_links(self, mod_id: int, file_id: int,
                       game: str = paths.GAME_DOMAIN,
                       nxm_key: str | None = None,
                       expires: int | None = None) -> list:
        """返回所有下载镜像 [{uri, name}]（Nexus 通常给多个 CDN）。"""
        url = (f"{BASE}/v1/games/{game}/mods/{mod_id}/files/{file_id}/download_link.json")
        if nxm_key is not None and expires is not None:
            url += "?" + urllib.parse.urlencode({"key": nxm_key, "expires": expires})
        try:
            d = self._open(url)
        except NexusError as e:
            if nxm_key is None and e.status == 403:
                raise NexusError(NEED_AUTHORIZATION,
                                 "免费账号无法通过 API 直接下载，需要先在网页上授权该文件",
                                 403, e.detail) from None
            if nxm_key is not None and e.status in (400, 403):
                raise NexusError(AUTH_INVALID,
                                 "网页授权无效，请回到 Nexus 重新点一次「Mod manager download」",
                                 e.status, e.detail) from None
            raise
        if isinstance(d, list) and d:
            links = []
            for item in d:
                uri = item.get("URI") or item.get("uri") or ""
                if uri:
                    links.append({"uri": uri, "name": item.get("name") or ""})
            if links:
                return links
        raise NexusError(HTTP, "Nexus 未返回下载地址", None, str(d)[:200])

    def download_link(self, mod_id: int, file_id: int, game: str = paths.GAME_DOMAIN,
                      nxm_key: str | None = None, expires: int | None = None) -> dict:
        """兼容旧接口：只取第一个镜像。"""
        return self.download_links(mod_id, file_id, game, nxm_key, expires)[0]

    @staticmethod
    def web_file_url(mod_id: int, file_id: int, game: str = paths.GAME_DOMAIN) -> str:
        return (f"{paths.NEXUS_WEB}/{game}/mods/{mod_id}"
                f"?tab=files&file_id={file_id}&nmm=1")

    @staticmethod
    def web_mod_url(mod_id: int, game: str = paths.GAME_DOMAIN) -> str:
        return f"{paths.NEXUS_WEB}/{game}/mods/{mod_id}"
