"""端到端冒烟测试：真实 Nexus API + 本地 HTTP 服务（不写游戏目录）。

运行：python tests/smoke_live.py
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ)
os.environ["CPMGR_HOME"] = os.path.join(PROJ, "tests", "_smoke_home")

from core.db import DB                      # noqa: E402
from core.service import Service            # noqa: E402
from web import server as web_server        # noqa: E402

KEY_FILE = os.environ.get("CPMGR_API_KEY_FILE", r"C:\Users\Icefl\Documents\mod_api.txt")
STATE = {}


def load_api_key() -> str:
    """优先环境变量 CPMGR_API_KEY，其次 CPMGR_API_KEY_FILE / 默认路径。"""
    key = (os.environ.get("CPMGR_API_KEY") or "").strip()
    if key:
        return key
    if os.path.isfile(KEY_FILE):
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    raise SystemExit(
        f"找不到 Nexus API key：{KEY_FILE}\n"
        "可以设置环境变量 CPMGR_API_KEY，或 CPMGR_API_KEY_FILE 指向 key 文件。")


def call(path, method="GET", body=None, token=None):
    token = token or STATE["token"]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{STATE['port']}{path}", data=data, method=method,
        headers={"X-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def wait_task(task_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        _s, rec = call("/api/tasks/" + task_id)
        if rec.get("status") == "done":
            return rec.get("result")
        if rec.get("status") == "failed":
            raise RuntimeError(rec.get("error"))
        time.sleep(1.0)
    raise TimeoutError(task_id)


def main():
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        print(("[OK]   " if cond else "[FAIL] ") + name + (
            f"  {detail}" if detail else ""))
        if not cond:
            ok = False

    db = DB()
    service = Service(db)
    httpd, token = web_server.make_server(service, 0)
    STATE["port"] = httpd.server_address[1]
    STATE["token"] = token
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"服务端口 {STATE['port']}")

    # 1. 无 token 被拒
    status, _ = call("/api/status", token="wrong-token")
    check("无有效 token 的请求被拒绝", status == 401, f"status={status}")

    # 2. 首页注入 token
    with urllib.request.urlopen(f"http://127.0.0.1:{STATE['port']}/", timeout=10) as r:
        html = r.read().decode("utf-8")
    check("index.html 返回并注入 token", "__APP_TOKEN__" not in html and token in html)

    # 3. 初始状态
    status, st = call("/api/status")
    check("GET /api/status", status == 200 and "app" in st, f"has_key={st.get('has_key')}")

    # 4. 配置 API key
    key = load_api_key()
    status, acc = call("/api/settings/api-key", "POST", {"key": key})
    check("POST /api/settings/api-key 验证通过", status == 200 and acc.get("name"),
          f"account={acc.get('name')} premium={acc.get('is_premium')}")

    # 5. 同步 tracking centre
    status, r = call("/api/sync", "POST", {"refresh": False})
    check("POST /api/sync 启动任务", status == 200 and r.get("task_id"))
    result = wait_task(r["task_id"])
    check("同步 tracking centre", result and result.get("total", 0) > 0,
          f"total={result.get('total')} fetched={result.get('fetched')} hidden={len(result.get('hidden') or [])}")

    # 6. 追踪清单
    status, tr = call("/api/tracked")
    rows = tr.get("rows") or []
    check("GET /api/tracked 返回清单", status == 200 and len(rows) == result["total"],
          f"rows={len(rows)}")
    named = [x for x in rows if not x.get("hidden")]
    check("清单里含具体 mod 名", len(named) > 100, f"有名有姓={len(named)}")

    # 7. mod 文件列表
    sample = named[0]
    status, detail = call(f"/api/mods/{sample['mod_id']}")
    files = detail.get("files") or []
    check(f"GET /api/mods/{sample['mod_id']} 文件列表",
          status == 200 and len(files) > 0,
          f"mod={sample['name'][:30]} files={len(files)}")

    # 7.5 统一模组总览（模组 + 下载 + 安装 状态）
    status, overview = call("/api/mods")
    ov_rows = overview.get("rows") or []
    check("GET /api/mods 统一模组总览",
          status == 200 and len(ov_rows) >= len(named)
          and all("downloads" in r and "install" in r and "state" in r for r in ov_rows),
          f"rows={len(ov_rows)}")
    sample_mid = ov_rows[0]["mod_id"] if ov_rows else 0
    status, act = call("/api/mods/batch-action", "POST",
                       {"action": "clean-downloads", "mod_ids": [sample_mid]})
    clean_result = wait_task(act["task_id"])
    check("POST /api/mods/batch-action 批量动作",
          status == 200 and "removed" in clean_result,
          f"removed={clean_result.get('removed')}")

    # 8. 游戏检测
    status, g = call("/api/game/detect", "POST", {})
    check("POST /api/game/detect", status == 200 and g.get("game") and g["game"].get("exists"),
          f"path={g.get('game', {}).get('path')} ver={g.get('game', {}).get('version')}")

    # 9. nxm 解析（没有等待中的任务时应报错而不是崩）
    fake = ("nxm://cyberpunk2077/mods/107/files/168615"
            "?key=abc&expires=9999999999&user_id=1")
    status, resp = call("/api/nxm", "POST", {"url": fake})
    check("POST /api/nxm 正确拒绝无对应任务的授权",
          status == 400 and "任务" in (resp.get("error") or ""),
          f"error={resp.get('error')}")

    # 10. 下载入队（免费账号 → 任务进入 authorizing，且给出授权页 URL）
    status, r2 = call("/api/downloads", "POST",
                      {"items": [{"mod_id": sample["mod_id"],
                                  "file_id": files[0]["file_id"]}]})
    check("POST /api/downloads 入队", status == 200 and r2.get("ids"))
    time.sleep(2.5)
    status, dl = call("/api/downloads")
    job = (dl.get("rows") or [None])[0]
    check("免费账号任务进入「等待授权」状态",
          job and job.get("status") in ("authorizing", "downloading"),
          f"status={job and job.get('status')} auth_url={bool(job and job.get('auth_url'))}")

    # 11. nxm 授权回调 → 任务转为 authorized
    job_id = job["id"] if job else 0
    nxm_url = (f"nxm://cyberpunk2077/mods/{sample['mod_id']}/files/{files[0]['file_id']}"
               f"?key=FAKEKEY&expires=9999999999&user_id=1")
    status, resp = call("/api/nxm", "POST", {"url": nxm_url})
    check("POST /api/nxm 匹配到等待中的任务", status == 200 and resp.get("download_id") == job_id,
          f"download_id={resp.get('download_id')} expected={job_id}")
    time.sleep(2.0)
    status, dl = call("/api/downloads")
    job2 = next((x for x in (dl.get("rows") or []) if x["id"] == job_id), None)
    check("收到授权后开始下载（假 key 会被 Nexus 拒绝，状态为 failed 且带可读原因）",
          job2 and job2["status"] in ("failed", "downloading", "done"),
          f"status={job2 and job2['status']} error={(job2 or {}).get('error', '')[:60]}")

    # 12. 下载并发设置
    status, conc = call("/api/settings/download-concurrency", "POST", {"value": 4})
    check("POST /api/settings/download-concurrency", status == 200 and conc.get("value") == 4,
          f"value={conc.get('value')}")
    status, st_conc = call("/api/status")
    check("status 里能看到并发数", st_conc.get("download_concurrency") == 4,
          f"concurrency={st_conc.get('download_concurrency')}")

    # 13. 批量入队（GraphQL 批量解析 + 进度任务）
    t0 = time.time()
    status, r3 = call("/api/downloads/batch", "POST", {"mod_ids": [107, 790, 1511]})
    check("POST /api/downloads/batch 启动任务", status == 200 and r3.get("task_id"))
    batch1 = wait_task(r3["task_id"])
    elapsed = time.time() - t0
    check("批量入队 3 个 mod", batch1 and len(batch1.get("added") or []) == 3,
          f"added={len(batch1.get('added') or [])} skipped={batch1.get('skipped')} 用时={elapsed:.1f}s")
    check("批量入队速度（3 个 mod 应 < 15 秒）", elapsed < 15, f"{elapsed:.1f}s")

    status, r4 = call("/api/downloads/batch", "POST", {"mod_ids": [107, 790, 1511]})
    batch2 = wait_task(r4["task_id"])
    check("重复批量入队被去重", batch2 and len(batch2.get("added") or []) == 0
          and len(batch2.get("skipped") or []) == 3,
          f"added={len(batch2.get('added') or [])} skipped={len(batch2.get('skipped') or [])}")

    status, acted = call("/api/downloads/batch-action", "POST",
                         {"action": "remove", "ids": batch1.get("added") or []})
    check("POST /api/downloads/batch-action 批量移除", status == 200 and acted.get("affected") == 3,
          f"affected={acted.get('affected')}")

    status, pruned = call("/api/downloads/prune", "POST", {})
    check("POST /api/downloads/prune", status == 200 and "removed" in pruned,
          f"removed={pruned.get('removed')}")

    # 14. 前置依赖检查 / 按 mod ID 安装
    status, r5 = call("/api/deps/check", "POST", {"mod_ids": [6015]})
    dep = wait_task(r5["task_id"])
    req_ids = {e["mod_id"] for e in (dep.get("required") or [])}
    installed_ids = {e["mod_id"] for e in (dep.get("installed") or [])}
    check("POST /api/deps/check 解析出前置依赖（识别已装框架）",
          2987 in req_ids or 2987 in installed_ids,
          f"required={sorted(req_ids)} installed={sorted(installed_ids)} "
          f"missing={dep.get('missing_names')}")

    status, r6 = call("/api/mods/install-by-id", "POST", {"mod_ids": [2987]})
    by_id = wait_task(r6["task_id"])
    check("POST /api/mods/install-by-id 按 ID 入队",
          len(by_id.get("added") or []) == 1,
          f"added={[(a.get('mod_id'), a.get('name')) for a in (by_id.get('added') or [])]}")

    status, r7 = call("/api/deps/install", "POST", {"mod_ids": [6015]})
    dep_install = wait_task(r7["task_id"])
    added_dep = {e["mod_id"] for e in (dep_install.get("added") or [])}
    skipped_dep = {e["mod_id"] for e in (dep_install.get("skipped") or [])}
    missing_req = {e["mod_id"] for e in (dep.get("required") or [])
                   if e.get("status") == "missing"}
    check("POST /api/deps/install 一键加入缺失前置",
          missing_req.issubset(added_dep | skipped_dep),
          f"added={sorted(added_dep)} skipped={sorted(skipped_dep)} "
          f"missing_required={sorted(missing_req)}")

    # 清空测试期间入队的下载记录（否则改下载目录会被"有未完成任务"拒绝）
    _s, dl_rows = call("/api/downloads")
    all_ids = [d["id"] for d in (dl_rows.get("rows") or [])]
    if all_ids:
        call("/api/downloads/batch-action", "POST", {"action": "remove", "ids": all_ids})

    # 15. 下载目录设置
    status, st_dl = call("/api/status")
    check("status 里有下载目录信息",
          bool(st_dl.get("downloads_dir")) and bool(st_dl.get("default_downloads_dir")),
          f"dir={st_dl.get('downloads_dir')}")
    custom_dir = os.path.join(os.path.dirname(st_dl["default_downloads_dir"]),
                              "custom-downloads")
    status, r8 = call("/api/settings/download-dir", "POST",
                      {"path": custom_dir, "move_existing": True})
    dir_result = wait_task(r8["task_id"])
    check("POST /api/settings/download-dir 修改下载目录",
          dir_result.get("changed") and os.path.normcase(dir_result.get("path", "")) ==
          os.path.normcase(custom_dir),
          f"path={dir_result.get('path')} moved={dir_result.get('moved')}")
    status, r9 = call("/api/settings/download-dir", "POST",
                      {"path": "", "move_existing": True})
    reset_result = wait_task(r9["task_id"])
    check("POST /api/settings/download-dir 恢复默认",
          reset_result.get("is_default") and
          os.path.normcase(reset_result.get("path", "")) ==
          os.path.normcase(st_dl["default_downloads_dir"]),
          f"path={reset_result.get('path')}")

    # 16. 安装列表 / 日志接口
    status, inst = call("/api/installs")
    check("GET /api/installs", status == 200 and "rows" in inst)
    status, logs = call("/api/logs?lines=20")
    check("GET /api/logs", status == 200 and isinstance(logs.get("text"), str))

    service.downloads.stop()
    httpd.shutdown()
    db.close()
    print("\n" + ("ALL PASSED" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
