"""SQLite 持久层：设置、追踪清单、mod 缓存、下载队列、安装清单。"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from core import paths, secrets

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT,
    is_secret INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mod(
    mod_id INTEGER PRIMARY KEY,
    game TEXT,
    name TEXT,
    author TEXT,
    category TEXT,
    version TEXT,
    downloads INTEGER DEFAULT 0,
    endorsements INTEGER DEFAULT 0,
    adult INTEGER DEFAULT 0,
    summary TEXT,
    url TEXT,
    updated_at TEXT,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS tracked(
    mod_id INTEGER PRIMARY KEY,
    game TEXT,
    tracked_at TEXT
);
CREATE TABLE IF NOT EXISTS mod_file(
    file_id INTEGER PRIMARY KEY,
    mod_id INTEGER,
    name TEXT,
    category TEXT,
    file_name TEXT,
    size_kb REAL DEFAULT 0,
    uploaded_at TEXT,
    is_primary INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS download(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id INTEGER,
    file_id INTEGER,
    mode TEXT,
    status TEXT,
    bytes_total INTEGER DEFAULT 0,
    bytes_done INTEGER DEFAULT 0,
    path TEXT,
    auth_key TEXT,
    auth_expires INTEGER,
    expected_size INTEGER DEFAULT 0,
    error TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS install(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id INTEGER,
    file_id INTEGER,
    name TEXT,
    version TEXT,
    install_type TEXT,
    staging_path TEXT,
    status TEXT,
    deployed_at TEXT,
    files_count INTEGER DEFAULT 0,
    bytes INTEGER DEFAULT 0,
    game_path TEXT
);
CREATE TABLE IF NOT EXISTS manifest(
    install_id INTEGER,
    rel_path TEXT,
    target_path TEXT,
    target_key TEXT,
    size INTEGER,
    sha256 TEXT,
    backup_path TEXT
);
CREATE TABLE IF NOT EXISTS backup(
    install_id INTEGER,
    target_path TEXT,
    backup_path TEXT
);
CREATE TABLE IF NOT EXISTS game(
    id INTEGER PRIMARY KEY,
    path TEXT,
    version TEXT,
    redmod INTEGER DEFAULT 0,
    writable INTEGER DEFAULT 0,
    detected_at TEXT
);
CREATE TABLE IF NOT EXISTS mod_requirement(
    mod_id INTEGER,
    req_mod_id INTEGER,
    req_name TEXT,
    notes TEXT,
    optional INTEGER DEFAULT 0,
    fetched_at TEXT,
    PRIMARY KEY(mod_id, req_mod_id)
);
CREATE TABLE IF NOT EXISTS requirement_scan(
    mod_id INTEGER PRIMARY KEY,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS install_download(
    install_id INTEGER,
    download_id INTEGER,
    PRIMARY KEY(install_id, download_id)
);
CREATE TABLE IF NOT EXISTS install_archive(
    install_id INTEGER,
    path TEXT,
    PRIMARY KEY(install_id, path)
);
CREATE INDEX IF NOT EXISTS idx_manifest_target ON manifest(target_key);
CREATE INDEX IF NOT EXISTS idx_download_status ON download(status);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str | None = None):
        self.path = path or paths.db_path()
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _migrate(self):
        """给老库补 target_key 列（target_path 保留原始大小写用于还原）。"""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(manifest)").fetchall()}
        if "target_key" not in cols:
            self.conn.execute("ALTER TABLE manifest ADD COLUMN target_key TEXT")
        rows = self.conn.execute(
            "SELECT rowid, target_path FROM manifest WHERE target_key IS NULL").fetchall()
        for rowid, target_path in rows:
            self.conn.execute("UPDATE manifest SET target_key=? WHERE rowid=?",
                              (os.path.normcase(target_path or ""), rowid))
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_manifest_target ON manifest(target_key)")

    # ---------- 基础 ----------
    def _rows(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _one(self, sql, params=()):
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    def _exec(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid

    def _exec_many(self, sql, seq):
        with self._lock:
            self.conn.executemany(sql, seq)
            self.conn.commit()

    def close(self):
        with self._lock:
            self.conn.close()

    # ---------- 设置 ----------
    def get_setting(self, key: str, default=None):
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value):
        self._exec(
            "INSERT INTO settings(key,value,is_secret) VALUES(?,?,0) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, is_secret=0",
            (key, "" if value is None else str(value)))

    def delete_setting(self, key: str):
        self._exec("DELETE FROM settings WHERE key=?", (key,))

    def get_secret(self, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        return secrets.decrypt_text(row["value"]) if row else default

    def set_secret(self, key: str, value: str):
        self._exec(
            "INSERT INTO settings(key,value,is_secret) VALUES(?,?,1) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, is_secret=1",
            (key, secrets.encrypt_text(value)))

    # ---------- mod 缓存 ----------
    def upsert_mod(self, m: dict):
        self._exec(
            "INSERT INTO mod(mod_id,game,name,author,category,version,downloads,endorsements,"
            "adult,summary,url,updated_at,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(mod_id) DO UPDATE SET game=excluded.game,name=excluded.name,"
            "author=excluded.author,category=excluded.category,version=excluded.version,"
            "downloads=excluded.downloads,endorsements=excluded.endorsements,adult=excluded.adult,"
            "summary=excluded.summary,url=excluded.url,updated_at=excluded.updated_at,"
            "fetched_at=excluded.fetched_at",
            (m.get("mod_id"), m.get("game", paths.GAME_DOMAIN), m.get("name") or "",
             m.get("author") or "", m.get("category") or "", m.get("version") or "",
             int(m.get("downloads") or 0), int(m.get("endorsements") or 0),
             1 if m.get("adult") else 0, m.get("summary") or "", m.get("url") or "",
             m.get("updated_at") or "", utcnow()))

    def get_mods(self) -> list:
        return self._rows("SELECT * FROM mod ORDER BY updated_at DESC")

    def get_mod(self, mod_id):
        return self._one("SELECT * FROM mod WHERE mod_id=?", (mod_id,))

    def get_tracked_ids(self) -> set:
        return {r["mod_id"] for r in self._rows("SELECT mod_id FROM tracked")}

    def apply_tracked(self, mod_ids) -> tuple:
        old = self.get_tracked_ids()
        new = set(int(i) for i in mod_ids)
        added, removed = sorted(new - old), sorted(old - new)
        now = utcnow()
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO tracked(mod_id,game,tracked_at) VALUES(?,?,?)",
                [(i, paths.GAME_DOMAIN, now) for i in new])
            if removed:
                self.conn.executemany(
                    "DELETE FROM tracked WHERE mod_id=?", [(i,) for i in removed])
            self.conn.commit()
        return added, removed

    # ---------- mod 文件 ----------
    def upsert_files(self, mod_id: int, files: list):
        rows = [(f.get("file_id"), mod_id, f.get("name") or "", f.get("category_name") or "",
                 f.get("file_name") or "", float(f.get("size_kb") or 0),
                 f.get("uploaded_time") or "", 1 if f.get("is_primary") else 0)
                for f in files if f.get("file_id")]
        if rows:
            self._exec_many(
                "INSERT OR REPLACE INTO mod_file(file_id,mod_id,name,category,file_name,"
                "size_kb,uploaded_at,is_primary) VALUES(?,?,?,?,?,?,?,?)", rows)

    def get_files(self, mod_id: int) -> list:
        return self._rows(
            "SELECT * FROM mod_file WHERE mod_id=? ORDER BY uploaded_at DESC", (mod_id,))

    def get_file(self, file_id):
        return self._one("SELECT * FROM mod_file WHERE file_id=?", (file_id,))

    # ---------- 下载 ----------
    def new_download(self, mod_id: int, file_id: int, mode: str, expected_size: int = 0) -> int:
        now = utcnow()
        return self._exec(
            "INSERT INTO download(mod_id,file_id,mode,status,bytes_total,bytes_done,"
            "expected_size,created_at,updated_at) VALUES(?,?,?, 'queued',0,0,?,?,?)",
            (mod_id, file_id, mode, int(expected_size), now, now))

    def update_download(self, dl_id: int, **kw):
        if not kw:
            return
        kw["updated_at"] = utcnow()
        cols = ", ".join(f"{k}=?" for k in kw)
        self._exec(f"UPDATE download SET {cols} WHERE id=?", list(kw.values()) + [dl_id])

    def get_download(self, dl_id):
        return self._one("SELECT * FROM download WHERE id=?", (dl_id,))

    def list_downloads(self, limit: int = 200) -> list:
        return self._rows("SELECT * FROM download ORDER BY id DESC LIMIT ?", (limit,))

    def pending_downloads(self) -> list:
        return self._rows(
            "SELECT * FROM download WHERE status IN ('queued','authorizing','authorized') "
            "ORDER BY id")

    def find_auth_job(self, mod_id: int, file_id: int):
        """找可以接收网页授权的任务：等待授权中的，或还没开始下载的排队任务。"""
        return self._one(
            "SELECT * FROM download WHERE mod_id=? AND file_id=? "
            "AND status IN ('authorizing','queued') ORDER BY "
            "CASE status WHEN 'authorizing' THEN 0 ELSE 1 END, id DESC",
            (mod_id, file_id))

    def reset_running_downloads(self):
        """程序异常退出后，残留的 downloading 状态复位。"""
        self._exec("UPDATE download SET status='queued', error='' WHERE status IN "
                   "('downloading','verifying')")

    def claim_download(self, dl_id: int, statuses=("queued", "authorized")) -> bool:
        """原子抢占一个下载任务（多 worker 并发安全：靠 rowcount 判断）。"""
        marks = ",".join("?" for _ in statuses)
        with self._lock:
            cur = self.conn.execute(
                f"UPDATE download SET status='downloading', updated_at=? "
                f"WHERE id=? AND status IN ({marks})",
                (utcnow(), dl_id, *statuses))
            self.conn.commit()
            return cur.rowcount == 1

    def find_active_download(self, mod_id: int, file_id: int):
        """同一个 mod/file 是否已经在队列里（避免重复入队）。"""
        return self._one(
            "SELECT * FROM download WHERE mod_id=? AND file_id=? AND status IN "
            "('queued','authorizing','authorized','downloading') ORDER BY id DESC",
            (mod_id, file_id))

    def delete_download(self, dl_id: int):
        self._exec("DELETE FROM download WHERE id=?", (dl_id,))

    def delete_downloads(self, ids) -> int:
        ids = [int(i) for i in ids]
        if not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        with self._lock:
            cur = self.conn.execute(f"DELETE FROM download WHERE id IN ({marks})", ids)
            self.conn.commit()
            return cur.rowcount

    def prune_downloads(self, keep_hours: int = 24, keep_done: bool = False) -> int:
        """自动清理队列记录，免去每次手动清。

        - 失败 / 取消 的记录：超过 keep_hours 小时后删除
        - 已完成且对应 mod 已经成功安装的：删除
        - keep_done=True 时连已完成的记录一起删（用于"一键清理"）
        """
        removed = 0
        with self._lock:
            if keep_done:
                cur = self.conn.execute("DELETE FROM download WHERE status='done'")
                removed += cur.rowcount
            cur = self.conn.execute(
                "DELETE FROM download WHERE status='done' AND EXISTS ("
                " SELECT 1 FROM install i WHERE i.mod_id=download.mod_id "
                " AND i.file_id=download.file_id AND i.status='deployed')")
            removed += cur.rowcount
            cur = self.conn.execute(
                "DELETE FROM download WHERE status IN ('failed','canceled') "
                "AND updated_at < ?",
                ((datetime.now(timezone.utc)
                  - timedelta(hours=keep_hours)).isoformat(timespec="seconds"),))
            removed += cur.rowcount
            self.conn.commit()
        return removed

    # ---------- 安装 ----------
    def new_install(self, mod_id, file_id, name, version, install_type, staging_path,
                    game_path) -> int:
        return self._exec(
            "INSERT INTO install(mod_id,file_id,name,version,install_type,staging_path,"
            "status,deployed_at,files_count,bytes,game_path) "
            "VALUES(?,?,?,?,?,?, 'analyzed', '', 0, 0, ?)",
            (mod_id, file_id, name or "", version or "", install_type or "",
             staging_path or "", game_path or ""))

    def update_install(self, install_id: int, **kw):
        if not kw:
            return
        cols = ", ".join(f"{k}=?" for k in kw)
        self._exec(f"UPDATE install SET {cols} WHERE id=?",
                   list(kw.values()) + [install_id])

    def get_install(self, install_id):
        return self._one("SELECT * FROM install WHERE id=?", (install_id,))

    def list_installs(self) -> list:
        return self._rows("SELECT * FROM install ORDER BY id DESC")

    def find_install_by_mod(self, mod_id: int):
        return self._one(
            "SELECT * FROM install WHERE mod_id=? AND status='deployed' "
            "ORDER BY id DESC", (mod_id,))

    # ---------- manifest / backup ----------
    def add_manifest(self, install_id: int, rows: list):
        if not rows:
            return
        self._exec_many(
            "INSERT INTO manifest(install_id,rel_path,target_path,target_key,size,"
            "sha256,backup_path) VALUES(?,?,?,?,?,?,?)",
            [(install_id, r["rel_path"], r["target_path"],
              os.path.normcase(r["target_path"]),
              int(r.get("size") or 0), r.get("sha256") or "",
              r.get("backup_path") or "") for r in rows])

    def list_manifest(self, install_id: int) -> list:
        return self._rows("SELECT * FROM manifest WHERE install_id=?", (install_id,))

    def all_manifest_targets(self) -> list:
        """所有安装登记的目标文件（用于总览页做轻量磁盘一致性检查）。"""
        return self._rows("SELECT install_id, target_path FROM manifest")

    def manifest_owner(self, target_path: str):
        row = self._one("SELECT install_id FROM manifest WHERE target_key=?",
                        (os.path.normcase(target_path),))
        return row["install_id"] if row else None

    def get_manifest_row(self, target_path: str):
        return self._one("SELECT * FROM manifest WHERE target_key=?",
                         (os.path.normcase(target_path),))

    def delete_manifest(self, install_id: int):
        self._exec("DELETE FROM manifest WHERE install_id=?", (install_id,))

    def delete_manifest_row(self, install_id: int, rel_path: str):
        self._exec("DELETE FROM manifest WHERE install_id=? AND rel_path=?",
                   (install_id, rel_path))

    def release_manifest_target(self, target_path: str, except_install_id: int) -> list:
        """把某个目标文件的所有权从其它安装上解除（新安装接管时调用）。"""
        key = os.path.normcase(target_path)
        rows = self._rows("SELECT install_id FROM manifest WHERE target_key=? "
                          "AND install_id<>?", (key, except_install_id))
        if rows:
            self._exec("DELETE FROM manifest WHERE target_key=? AND install_id<>?",
                       (key, except_install_id))
        return [r["install_id"] for r in rows]

    def add_backup(self, install_id: int, target_path: str, backup_path: str):
        self._exec(
            "INSERT INTO backup(install_id,target_path,backup_path) VALUES(?,?,?)",
            (install_id, os.path.normcase(target_path), backup_path))

    def list_backups(self, install_id: int) -> list:
        return self._rows("SELECT * FROM backup WHERE install_id=?", (install_id,))

    # ---------- 前置依赖 ----------
    @staticmethod
    def _is_optional_req(req: dict) -> bool:
        return bool(req.get("optional")) or "optional" in str(req.get("notes") or "").lower()

    def replace_requirements(self, mod_id: int, reqs: list):
        now = utcnow()
        rows = []
        for req in reqs or []:
            rid = int(req.get("mod_id") or 0)
            if not rid or rid == int(mod_id):
                continue
            rows.append((int(mod_id), rid, req.get("name") or "", req.get("notes") or "",
                         1 if self._is_optional_req(req) else 0, now))
        with self._lock:
            self.conn.execute("DELETE FROM mod_requirement WHERE mod_id=?", (int(mod_id),))
            if rows:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO mod_requirement(mod_id,req_mod_id,req_name,"
                    "notes,optional,fetched_at) VALUES(?,?,?,?,?,?)", rows)
            self.conn.execute(
                "INSERT OR REPLACE INTO requirement_scan(mod_id,fetched_at) VALUES(?,?)",
                (int(mod_id), now))
            self.conn.commit()

    def get_requirements(self, mod_id) -> list:
        return self._rows(
            "SELECT * FROM mod_requirement WHERE mod_id=? ORDER BY optional, req_name",
            (int(mod_id),))

    def has_requirement_scan(self, mod_id) -> bool:
        return self._one("SELECT 1 AS x FROM requirement_scan WHERE mod_id=?",
                         (int(mod_id),)) is not None

    def is_mod_installed(self, mod_id) -> bool:
        return self._one("SELECT 1 AS x FROM install WHERE mod_id=? AND status='deployed'",
                         (int(mod_id),)) is not None

    def find_active_download_by_mod(self, mod_id):
        return self._one(
            "SELECT * FROM download WHERE mod_id=? AND status IN "
            "('queued','authorizing','authorized','downloading') ORDER BY id DESC",
            (int(mod_id),))

    def count_active_downloads(self) -> int:
        row = self._one(
            "SELECT COUNT(*) AS c FROM download WHERE status IN "
            "('queued','authorizing','authorized','downloading')")
        return int(row["c"]) if row else 0

    # ---------- 安装 ↔ 下载记录（同一个 mod 的多个文件合并成一次安装） ----------
    def add_install_downloads(self, install_id: int, download_ids) -> int:
        rows = [(int(install_id), int(d)) for d in (download_ids or []) if d]
        if rows:
            self._exec_many(
                "INSERT OR REPLACE INTO install_download(install_id,download_id) "
                "VALUES(?,?)", rows)
        return len(rows)

    def list_install_downloads(self, install_id: int) -> list:
        return [r["download_id"] for r in
                self._rows("SELECT download_id FROM install_download WHERE install_id=?",
                           (int(install_id),))]

    def clear_install_downloads(self, install_id: int):
        self._exec("DELETE FROM install_download WHERE install_id=?", (int(install_id),))

    def add_install_archives(self, install_id: int, archive_paths) -> int:
        """记录某次安装用到的本地压缩包，卸载后仍可据此「重新安装」。"""
        rows = [(int(install_id), p) for p in (archive_paths or []) if p]
        if rows:
            self._exec_many(
                "INSERT OR REPLACE INTO install_archive(install_id,path) VALUES(?,?)",
                rows)
        return len(rows)

    def list_install_archives(self, install_id: int) -> list:
        return [r["path"] for r in
                self._rows("SELECT path FROM install_archive WHERE install_id=?",
                           (int(install_id),))]

    # ---------- 数据目录迁移 ----------
    def rewrite_paths(self, old_prefix: str, new_prefix: str) -> int:
        """迁移数据目录后，把库里记录的绝对路径前缀替换掉。"""
        pairs = (("download", "path"),
                 ("install", "staging_path"),
                 ("manifest", "backup_path"),
                 ("backup", "backup_path"))
        total = 0
        with self._lock:
            for table, column in pairs:
                cur = self.conn.execute(
                    f"UPDATE {table} SET {column}=REPLACE({column}, ?, ?) "
                    f"WHERE {column} IS NOT NULL AND {column} <> ''",
                    (old_prefix, new_prefix))
                total += max(0, cur.rowcount)
            self.conn.commit()
        return total

    # ---------- 游戏 ----------
    def set_game(self, path, version, redmod, writable):
        self._exec(
            "INSERT INTO game(id,path,version,redmod,writable,detected_at) "
            "VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET path=excluded.path,"
            "version=excluded.version,redmod=excluded.redmod,writable=excluded.writable,"
            "detected_at=excluded.detected_at",
            (path or "", version or "", 1 if redmod else 0, 1 if writable else 0, utcnow()))

    def get_game(self):
        return self._one("SELECT * FROM game WHERE id=1")
