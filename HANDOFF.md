# CP2077 Mod Manager · 交接文档

> 更新时间：2026-12-01 ｜ 当前版本：**v1.0.5** ｜ 状态：可日常使用，功能闭环
> 本文面向「接下来在 **WSL** 里用 DSH 继续开发」的接手者（人或 AI Agent），包含环境、架构、接口、测试、坑与路线图。

---

## 0. 一句话与现状快照

本地运行的 **Cyberpunk 2077 Mod 管理器**：用 Nexus API key 读 tracking centre → 勾选下载（免费账号走网页 nxm 授权）→ 自动识别压缩包结构 → 部署进游戏目录，支持备份/回滚/卸载/依赖检查。

| 项 | 现状 |
|---|---|
| 代码规模 | ~8.4k 行，42 个源码/文档文件（`*.py / *.html / *.md / *.bat`） |
| 技术栈 | Python 3.13 **仅标准库** + 原生 HTML/CSS/JS 单文件前端（无构建步骤） |
| 单测 | **127 例全过**（`python -m unittest discover -s tests`，约 9 秒） |
| 真实 API 冒烟 | **33 项全过**（需要 Nexus API key，约 1–2 分钟） |
| 目标平台 | Windows（游戏、DPAPI、注册表、7z 均为 Windows 语义） |
| 游戏 | Cyberpunk 2077 2.5，`C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077`（目录 ACL 允许当前用户写，**不需要管理员**） |
| 当前数据位置 | 还在 Microsoft Store Python 的包缓存目录里（见 §2.4），**v0.1.8 首次启动会自动迁移** |

**本机环境（写文档时）**：
- `PATH` 里的 `python` = **Microsoft Store(MSIX) 版 Python 3.13**（`...\AppData\Local\Microsoft\WindowsApps\...`）。它会把 `%LOCALAPPDATA%` 写入重定向到包缓存，且**无法以管理员运行**。
- DSH 自带 Windows Python（推荐 WSL 开发时用它跑 Windows 侧命令）：
  `C:\Users\Icefl\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`
- 7-Zip 26.06：`C:\Program Files\7-Zip\7z.exe`
- 没有 git 仓库（只有 `.gitignore`），没装 node（前端语法检查需用 DSH 自带 node，见 §7）。

---

## 1. 快速上手（WSL 开发）

### 1.1 项目位置

Windows 路径：

```
C:\Users\Icefl\Documents\deepseek-harness\default-workspace\cp2077-mod-manager
```

WSL 里对应：

```bash
cd /mnt/c/Users/Icefl/Documents/deepseek-harness/default-workspace/cp2077-mod-manager
```

> 用 `git init` 时建议把仓库建在这里（`.gitignore` 已就绪）。`data/`、日志、下载缓存都不会进库。

### 1.2 关键约束：代码是 Windows-targeted，WSL 里「编辑 + 调用 Windows Python 运行」

`core/game.py`、`core/nxm.py`、`core/secrets.py`、`app.py` 用了 `winreg` / `ctypes.windll` / `ctypes.wintypes`，**在 Linux 的 Python 里连 import 都会失败**。所以在 WSL 里的推荐工作流是：

- **编辑/检索/写测试**：WSL 里用 DSH 正常做；
- **运行程序 / 跑测试 / 冒烟**：调用 **Windows 的 python.exe**（WSL interop）。

```bash
# 进入项目（/mnt/c 路径）
cd /mnt/c/Users/Icefl/Documents/deepseek-harness/default-workspace/cp2077-mod-manager

# 这里用 DSH 自带的 Windows Python（非 Store 版，最稳）
WINPY=/mnt/c/Users/Icefl/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe
"$WINPY" --version

# 单元测试（95 例，约 9 秒，不联网、不碰真实游戏目录）
"$WINPY" -m unittest discover -s tests -p "test_*.py" -v

# 启动程序（Windows 浏览器会自动打开界面）
"$WINPY" app.py

# 真实 Nexus API 冒烟（31 项，需要 key，见 §7.2）
"$WINPY" tests/smoke_live.py
```

也可以直接从 WSL 调 Windows 的启动脚本：

```bash
cmd.exe /c start.bat
```

注意事项：

- **环境变量路径要用 Windows 形式**：从 WSL 调 Windows Python 时，`CPMGR_HOME` 要写 `C:\...`，不能写 `/mnt/c/...`。
- **WSL2 网络是隔离的**：Windows 侧起的 `127.0.0.1:随机端口` 在 WSL 里用 `curl` 可能连不上；要测接口请用 `curl.exe`（Windows 的 curl）或直接 `"$WINPY" tests/smoke_live.py`（它自己起服务自己调）。
- **文件权限**：用日常 WSL 用户编辑 `/mnt/c` 下的文件即可，**不要用 `sudo`** 写，否则可能产生 Windows 侧不好处理的权限/属主。
- 换行：项目里已有文件是 CRLF/LF 混合（bat 必须 CRLF）。Git 建议配置 `git config core.autocrlf true`（Windows 侧）或 `input`（WSL 侧），别让 `.bat` 被改成 LF。

### 1.3 如果以后想在「纯 Linux」跑

需要先做平台层抽象（见 §10 的 P0 项）。改造面：

| 文件 | Windows 依赖 | Linux 替代方案 |
|---|---|---|
| `core/secrets.py` | `ctypes.windll.crypt32`（DPAPI） | `keyring` 或文件权限 600 + 简单加密（或直接拒绝存 key） |
| `core/nxm.py` | `winreg`（HKCU 注册 nxm://） | 不做协议注册，改为网页「手动导入」；或 xdg-mime 注册 |
| `core/game.py` | `winreg` 找 Steam/GOG/Epic、`ctypes.WinDLL("version")` 读版本、`ctypes.wintypes` | Wine/Proton prefix 探测；版本可读 `game.version` 文件或跳过 |
| `app.py` | `ctypes.windll.kernel32.CreateMutexW` 单实例 | `fcntl.flock` 锁文件 |
| `core/service.py` | `os.startfile`（打开目录） | `subprocess.Popen(["xdg-open", path])` |
| `start.bat` | cmd / `fltmc` 提权检测 | 换成 `start.sh` |

建议新增 `core/platform/`（`win.py` / `linux.py`），通过 `sys.platform` 选择实现，把上述调用集中进去，其余代码保持跨平台。**改完后单测应当能在 Linux 原样跑过**（目前 95 例里有 Windows 专属调用只走 DPAPI/注册表/版本读取，测试里没有直接触发）。

---

## 2. 项目结构与运行形态

### 2.1 文件地图

```
cp2077-mod-manager/
├─ app.py                    启动器：单实例互斥、--nxm 转发、开浏览器、首次数据迁移
├─ start.bat                 双击启动（提权检测、优先 py -3）
├─ README.md                 用户手册（功能/FAQ/限制）
├─ DESIGN.md                 设计文档 + 附录 A–G（实测约束与历次改动记录）
├─ HANDOFF.md                本文件
├─ .gitignore
├─ core/
│  ├─ paths.py               数据目录规则（CPMGR_HOME / Store Python → data/ / AppData）、迁移
│  ├─ db.py                  SQLite（WAL）：设置、缓存、下载队列、安装清单、依赖、路径重写
│  ├─ secrets.py             DPAPI 加解密（API key）
│  ├─ logging_setup.py       日志（logs/app.log，7 天轮转）
│  ├─ tasks.py               轻量后台任务 + 进度（前端轮询 /api/tasks/{id}）
│  ├─ nexus/client.py        REST v1 + GraphQL v2：tracked/详情/文件/依赖/下载链接
│  ├─ downloads.py           下载状态机：4 并发 worker、nxm 授权、Range 续传、镜像回退、URL 规范化
│  ├─ archive.py             zip/7z/rar 解压（穿越防护、临时路径解压、损坏/丢失提示）
│  ├─ game.py                游戏检测（Steam/GOG/Epic）、版本、可写性、REDmod、核心框架扫描
│  ├─ service.py             业务编排层（HTTP 层只做转发；所有长任务在这里）
│  ├─ nxm.py                 nxm:// 协议注册（HKCU，备份/还原原 handler）
│  └─ install/
│     ├─ rules.py            扩展名 → 目标目录映射、合法顶层目录集
│     ├─ detect.py           结构识别 R1–R5（REDmod / legacy / 剥离外套 / 散文件 / 手动）
│     ├─ planner.py          部署计划（安全路径、越界校验、重复目标、冲突/归属）
│     └─ deploy.py           部署（备份→原子复制→journal/manifest）、回滚、卸载、校验、崩溃恢复
├─ web/
│  ├─ server.py              ThreadingHTTPServer：127.0.0.1 + Host 白名单 + X-Token
│  └─ static/index.html      单文件前端（token 由服务端注入 __APP_TOKEN__）
└─ tests/
   ├─ test_pipeline.py              识别/部署/卸载/冲突/回滚/穿越防护（20 例）
   ├─ test_queue_and_recovery.py    队列原子抢占/并发槽位/崩溃恢复（10 例）
   ├─ test_batch_features.py        批量入队/主文件选取/清理/并发设置（13 例）
   ├─ test_dependencies.py          依赖报告/递归装前置/按 ID 安装（13 例）
   ├─ test_download_url.py          URL 规范化/镜像回退（7 例）
   ├─ test_download_retry.py        网络中断自动续传/上限（5 例）
   ├─ test_archive_recovery.py      解压健壮性/包丢失恢复（7 例）
   ├─ test_paths_migration.py       数据目录选择/Store Python 迁移（12 例）
   ├─ test_download_dir.py          自定义下载目录/迁移/校验（8 例）
   ├─ test_multi_file.py            多文件下载/合并安装（9 例）
   ├─ test_mod_overview.py          统一模组总览/批量操作（7 例）
   ├─ smoke_live.py                 真实 Nexus API 端到端（31 项）
   └─ probe_*.py                    开发期探测脚本（不是测试，可删）
```

### 2.2 请求链路

```
浏览器 index.html
  └─ fetch("/api/...", {X-Token})            ← token 由 server 注入页面
      └─ web/server.py（仅 127.0.0.1，Host 必须 127.0.0.1/localhost）
          └─ core/service.py（编排 + 后台任务）
              ├─ nexus/client.py   网络请求（4 次重试、错误码归一化、限流头）
              ├─ downloads.py      队列/授权/续传（独立 worker 线程池）
              ├─ install/*         解压→识别→计划→备份→部署/卸载
              ├─ game.py           检测/版本/框架/写权限
              └─ db.py             SQLite（单连接 + RLock）
```

### 2.3 数据目录（重要）

选择规则在 `core/paths.py::data_root()`：

1. 有环境变量 `CPMGR_HOME` → 用它（测试/多实例）；
2. 运行在 **Microsoft Store(MSIX) 版 Python** 下 → **`<项目目录>\data`**（必须是真实路径，否则 7z 等子进程看不到，见 §12.2）；
3. 否则 → `%LOCALAPPDATA%\CP2077ModManager`；
4. 特例：非 Store Python 但 `<项目>\data\app.db` 已存在 → 继续用项目 `data/`（避免换解释器后“数据消失”）。

目录内容：

```
<data>/
├─ app.db (+ -wal/-shm)     SQLite
├─ runtime.json             单实例端口/token
├─ logs/app.log             运行日志（排查首选）
├─ downloads/               下载的压缩包（可在设置里改到任意路径）
├─ staging/                 解压暂存（dl<id>/、_7z/）
├─ backups/<install_id>/    被覆盖文件的原始备份
├─ manifests/<install_id>.json + .journal   部署清单与崩溃恢复日志
└─ cache/                   预留
```

**首次启动会自动迁移历史数据**（`core/paths.py::migrate_if_needed`）：
- Store Python：包缓存 → `<项目>\data`；
- 普通 Python：包缓存/旧 AppData → `%LOCALAPPDATA%\CP2077ModManager`；
- 逐项先 rename（同盘瞬时）失败再复制；**任一项失败就保留旧目录、绝不删数据**；迁移后 `db.rewrite_paths()` 重写下载/暂存/备份路径。

### 2.4 本机当前数据状态（写文档时）

- `%LOCALAPPDATA%\CP2077ModManager` **不存在**；
- 数据仍在 Store Python 包缓存：
  `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\CP2077ModManager`
  （app.db + 700 个文件，约 **6.25 GB**，含用户已下载的压缩包）；
- 项目内 `data/` 尚未创建 → 说明 v0.1.8 还没跑过。**接手后第一次运行会触发迁移**（若用 DSH 的 Windows Python，则迁到 AppData；若用 Store Python，则迁到项目 `data/`）。

---

## 3. 架构与数据流

### 3.1 三条核心流程

**① 同步 tracking centre**
```
GET /v1/user/tracked_mods.json → 差异写 tracked 表
  → 对未知 mod 批量取详情（GraphQL mods 别名，40/请求）→ upsert mod 表
```

**② 下载（最难的一块；一个 mod 支持多个文件）**
```
批量入队 POST /api/downloads/batch
  → GraphQL modFiles 批量解析（40/请求，实测 126 个 mod 约 3 请求/10 秒）
  → 挑推荐文件（primary 全部 → MAIN 全部 → 非归档/旧版；可能多个）→ 逐个插入 download(queued)
worker（默认 4 并发，最多 6）
  → Premium：直接 download_link
  → 免费账号：status=authorizing → 用户在浏览器点「Mod manager download」
     → nxm:// 回调 → POST /api/nxm → 401/授权参数存库 → 换 download_link?key&expires
  → URL 规范化（空格→%20）→ 多镜像回退 → Range 续传（中断自动重试 6 次）→ 校验大小/zip → done
```

**③ 安装**
```
analyze：同一 mod 的多个包解压到同一 staging（zip/7z/rar）→ detect（R1–R5）→ planner（路径安全/冲突/归属）
  → 生成 install(analyzed) + 计划预览
deploy：写 manifest(deploying) → 逐文件 journal（备份→.cpmgr.tmp→os.replace）
  → 提交 DB manifest/状态 → manifest 标记 deployed
卸载：按 manifest 逆序删（若文件已归别的 mod 则跳过）→ 失败即停并保留清单/备份
```

### 3.2 状态机

- `download.status`：`queued → authorizing → authorized → downloading → done`；
  异常：`failed / canceled`；`.part` 跨任务复用（按 `m<mod>-f<file>.part` 命名）。
- `install.status`：`analyzed → deployed → removed`；异常：`failed / rolled_back / uninstall_failed`。

### 3.3 并发与任务

- HTTP 层：`ThreadingHTTPServer`，每个请求一线程；
- 长操作统一走 `core/tasks.py`：`tasks.run(name, fn)` 返回 `task_id`，前端 `GET /api/tasks/{id}` 轮询
  `{status, progress{current,total,message}, result, error}`；
- 下载：`DownloadManager` 固定 6 个线程槽位，`concurrency` 默认 4（设置页可调 1–6，即时生效）；
  任务用 `db.claim_download()` 的 `UPDATE ... WHERE status IN(...)` + rowcount 原子抢占，避免重复下载。

---

## 4. 已实现功能清单（v0.1.8）

- **统一模组页（v1.0.0）**：一行一个 mod，聚合「模组信息 + 下载状态 + 安装状态」；状态/分类/关键词筛选；
  勾选后批量下载/安装/卸载/清理下载记录/检查前置；每行可单独文件/下载/安装/卸载/依赖。
- **账号/清单**：API key 验证 + DPAPI 加密存储；tracking centre 同步（含已下架项标记）。
- **下载**：批量入队（进度条 + 逐项容错 + 去重 + 汇总）；单 mod 文件选择；免费账号 nxm 授权；Premium 直下；
  4 并发；断点续传 + 网络中断自动重试；多镜像；URL 规范化；手动导入；队列勾选/批量重试/取消/移除/安装；自动清理记录。
- **按 mod ID 下载**：不在追踪清单里的 mod 也能直接下（依赖安装就靠它）。
- **依赖检查/一键装前置**：解析 Nexus requirements（必需/可选），核心框架按目录扫描识别（CET/redscript/RED4EXT/ArchiveXL/TweakXL/Codeware/Mod Settings/Virtual Atelier），BFS 深度 3 递归入队。
- **安装引擎**：类型识别（REDmod/legacy/多余外套/散文件/手动）、部署预览、冲突归属与接管、备份、原子复制、journal 崩溃回滚、卸载还原、校验修复、空计划拒绝、路径穿越防护。
- **设置**：游戏目录（自动检测）、下载并发、**下载目录（可自定义/迁移/恢复默认/打开）**、nxm 协议注册/还原、日志查看。
- **健壮性**：Store Python 数据重定向处理与自动迁移、7z 临时路径解压、压缩包丢失可一键重下、API 4 次退避重试、DB WAL、单实例互斥、本地 token + Host 校验。

---

## 5. HTTP API 合约

所有 `/api/*` 需要请求头 `X-Token`（值来自注入到 `index.html` 的 `__APP_TOKEN__`）；服务只监听 `127.0.0.1`，Host 必须是 `127.0.0.1:<port>` / `localhost:<port>`。响应统一 JSON。

### GET

| 路径 | 返回 |
|---|---|
| `/api/status` | 版本、数据目录、账号、游戏、限流余量、nxm 状态、并发、下载目录/剩余空间 |
| `/api/tracked` | （旧接口）`{rows:[mod + installed/installed_version/...]}` |
| `/api/mods` | **v1.0.0**：统一总览 `{rows:[mod + downloads{active,done,failed...} + install{installed,版本,...} + state + update_available]}` |
| `/api/mods/{mod_id}` | `{mod, files, url}`（文件列表缓存，缺失时 GraphQL 拉取） |
| `/api/downloads` | `{rows:[job + mod_name/file_name/auth_url/auth_seconds_left/file_missing]}` |
| `/api/installs` | `{rows:[install + manifest_count/mod_name/url]}` |
| `/api/tasks/{task_id}` | 任务状态/进度/结果 |
| `/api/logs?lines=200` | `{text}` |
| `/api/game/candidates` | 检测到的游戏目录列表 |

### POST

| 路径 | 请求体 | 说明 |
|---|---|---|
| `/api/settings/api-key` | `{key}` | 验证并保存 key |
| `/api/settings/api-key/test` | `{}` | 重新验证 |
| `/api/settings/game` | `{path}` | 保存游戏目录 |
| `/api/settings/download-concurrency` | `{value:1..6}` | 下载并发 |
| `/api/settings/download-dir` | `{path, move_existing}` | **任务**：改下载目录并迁移文件（空路径=默认） |
| `/api/game/detect` | `{}` | 自动检测 |
| `/api/open-dir` | `{path?}` | 打开数据/下载/游戏目录（白名单） |
| `/api/sync` | `{refresh?}` | **任务**：同步清单 |
| `/api/mods/install-by-id` | `{mod_ids:[...]}` | **任务**：按 ID 入队 |
| `/api/mods/batch-action` | `{action:download\|install\|uninstall\|clean-downloads, mod_ids}` | **任务**：统一页批量操作 |
| `/api/mods/reinstall` | `{mod_id}` | **任务**：用本地压缩包重新安装（无需重新下载） |
| `/api/mods/install-variant` | `{mod_id, variant}` | **任务**：按选择的变体安装（v1.0.4） |
| `/api/downloads` | `{items:[{mod_id,file_id}]}` | 指定文件入队 |
| `/api/downloads/batch` | `{mod_ids:[...]}` | **任务**：批量入队（主文件） |
| `/api/downloads/batch-action` | `{action:retry|cancel|remove, ids}` | 批量操作 |
| `/api/downloads/prune` | `{keep_done?}` | 清理记录 |
| `/api/downloads/{id}/retry` `/cancel` `/forget` | `{}` | 单条操作 |
| `/api/deps/check` | `{mod_ids}` | **任务**：依赖报告（required/optional/installed/queued） |
| `/api/deps/install` | `{mod_ids, include_optional}` | **任务**：递归装前置 |
| `/api/import` | `{path, mod_id?, file_id?}` | 手动导入本地包 |
| `/api/analyze` | `{download_id}` | **任务**：解压+识别+计划 |
| `/api/deploy` | `{install_id}` | **任务**：部署 |
| `/api/installs/batch-analyze` | `{download_ids}` | **任务**：批量分析 |
| `/api/installs/batch-deploy` | `{install_ids}` | **任务**：批量部署 |
| `/api/installs/{id}/uninstall` | `{}` | **任务**：卸载 |
| `/api/installs/{id}/verify` | `{}` | **任务**：逐文件校验 |
| `/api/nxm` | `{url}` | nxm 授权回调（app.py --nxm 转发/本地处理） |
| `/api/nxm/register` `/unregister` | `{}` | 注册/还原 nxm 协议 |

> 规则：会耗时/联网的操作一律返回 `{task_id}`，前端用 `waitTask()` 轮询。新增功能请沿用这个模式。

---

## 6. 数据库（SQLite，WAL）

`core/db.py` 单文件管理，所有访问走 `RLock`。表：

| 表 | 关键列 | 说明 |
|---|---|---|
| `settings` | key, value, is_secret | API key 存加密后的 base64；`download_dir`/`download_concurrency`/`account_json` |
| `mod` | mod_id, name, author, version, updated_at, url… | GraphQL 详情缓存 |
| `tracked` | mod_id | tracking centre 镜像 |
| `mod_file` | file_id, mod_id, category, file_name, size_kb, is_primary | 文件列表缓存（REST/GraphQL 归一化后同构） |
| `download` | id, mod_id, file_id, status, bytes_done/total, path, auth_key/expires, error | 下载队列 |
| `install` | id, mod_id, file_id, install_type, staging_path, status, files_count, bytes, game_path | 安装记录 |
| `install_archive` | install_id, path | 安装用过的本地压缩包（v1.0.3，卸载后重装用） |
| `manifest` | install_id, rel_path, **target_path**, **target_key**, size, sha256, backup_path | 卸载/校验依据；`target_path` 保留原始大小写，`target_key` 为 normcase 查询键 |
| `backup` | install_id, target_path, backup_path | 覆盖备份索引 |
| `game` | id=1, path, version, redmod, writable | 当前游戏 |
| `mod_requirement` | mod_id, req_mod_id, req_name, notes, optional | 依赖缓存 |
| `requirement_scan` | mod_id | “已抓过依赖”的标记（**不要**在网络失败时写入，否则会漏前置） |

迁移：`DB._migrate()` 给老库补列（如 `manifest.target_key`）；改表结构时记得同步这里。

---

## 7. 测试与验证

### 7.1 单元测试（95 例，无需网络）

```bash
"$WINPY" -m unittest discover -s tests -p "test_*.py" -v
```

- 全部使用**临时假游戏目录**（`tests/run_*`），绝不写真实游戏目录；
- 全部使用 `CPMGR_HOME` 隔离数据；7z 用例在没装 7-Zip 时自动 skip；
- 覆盖：识别规则、部署/回滚/卸载、路径穿越、队列抢占、并发、批量入队、下载 URL/续传、依赖、数据迁移、下载目录。

### 7.2 真实 API 冒烟（31 项）

```bash
# key 来源优先级：CPMGR_API_KEY > CPMGR_API_KEY_FILE > 默认 C:\Users\Icefl\Documents\mod_api.txt
"$WINPY" tests/smoke_live.py
```

会真实请求 Nexus（约 1–2 分钟）：验证 token/Host、key、同步 124+ mod、文件列表、游戏检测、免费账号 `authorizing→nxm→download_link` 链路、批量入队耗时/去重、依赖检查与装前置、下载目录修改/恢复。**不会写真实游戏目录**。

key 文件是**项目外的私密文件**，不要提交、不要贴到文档里。

### 7.3 前端静态检查

没有 node 在 PATH，但 DSH 自带：

```bash
NODE=/mnt/c/Users/Icefl/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe
# 提取 index.html 里的 <script> 存成 .js 再：
"$NODE" --check /path/to/app.js
```

另外建议每次改前端后自查：所有 `getElementById("x")` 的 id 在 HTML 中存在；所有 `data-act="x"` 在事件委托里有分支。

### 7.4 手工验收清单（改了安装/下载后必做）

1. 设置里 API key 验证通过、游戏目录自动检测为 2.5；
2. 追踪清单 →「检查前置依赖」能列出缺失/已装；
3. 勾选 3 个 mod →「下载选中」有进度条、结束有汇总；
4. 下载队列：免费账号显示「等待网页授权」→ 点开授权 → 自动下载；
5. 安装一个小 `.archive` mod → 预览 → 部署 →「已安装」校验通过；
6. 卸载 → 游戏目录恢复（必要时对比文件哈希）；
7. 修改下载目录 → 文件跟着走 → 恢复默认；
8. 重启程序：单实例、数据/设置保持。

---

## 8. 关键设计决策（不要轻易推翻）

1. **免费账号不能靠 API 直下**：`download_link` 对非 Premium 返回 403，必须网页授权 + `nxm://` 带 `key/expires` 换取。实测：`api.nexusmods.com/v1/.../download_link.json` → 403 "premium users only"。
2. **文件列表用 GraphQL 批量**（`modFiles` 别名 40 个/请求），比 REST 逐个快 15 倍；下架 mod 也不报错。
3. **安装必须可回滚**：manifest + journal + 备份；卸载失败保留备份；绝不删除 manifest 之外的文件。
4. **mod 冲突要“接管”而不是互相删**：后装的接管目标文件并继承更早备份；卸载只删自己名下的。
5. **本地服务安全边界**：只绑 127.0.0.1、一次性 token、Host 白名单（防 DNS rebinding）；API key 用 DPAPI，绝不落日志。
6. **数据目录必须对子进程可见**：Store Python 的 AppData 重定向会让 7z 看不到文件，所以 Store Python 一律用项目 `data/`。
7. **长操作走后台任务**：前端统一 `waitTask` 轮询，避免 HTTP 超时和“点了没反应”。

---

## 9. 常见坑与排障手册

### 9.1 日志与状态

```bash
# 日志（随数据目录变化；Store Python 时是 <项目>/data/logs/app.log）
tail -n 200 "<data>/logs/app.log"
```

- `/api/status` 是最快的自检入口（账号/游戏/限流/并发/下载目录）。
- 前端「设置 → 查看日志」可直接看最近 300 行。

### 9.2 数据库排查

```bash
sqlite3 "<data>/app.db" "SELECT id,mod_id,status,path,error FROM download ORDER BY id DESC LIMIT 20;"
sqlite3 "<data>/app.db" "SELECT id,mod_id,status,install_type,files_count FROM install ORDER BY id DESC LIMIT 20;"
sqlite3 "<data>/app.db" "SELECT * FROM settings WHERE key IN ('download_dir','download_concurrency');"
```

> Windows 的 `sqlite3` 不一定在 PATH；可用 DSH python：
> `"$WINPY" -c "import sqlite3,sys; c=sqlite3.connect(r'C:\...\app.db'); print(c.execute('select count(*) from download').fetchone())"`

### 9.3 已踩过的坑（都已有修复/测试，改代码时别回归）

| 现象 | 根因 | 处理位置 |
|---|---|---|
| `7-Zip 解压失败（2）…系统找不到指定的路径` | Store Python 把数据写进包缓存重定向，7z 看不到 | `paths.is_packaged_python/data_root/migrate_if_needed` + `archive._extract_7z`（复制到简短路径） |
| 无法以管理员启动 | MSIX(Store) Python 不能提权；本程序也不需要管理员 | `start.bat` 提权检测 |
| `URL can't contain control characters` | Nexus CDN 文件名带空格 | `downloads.normalize_download_uri` |
| `[SSL: UNEXPECTED_EOF_WHILE_READING]` | CDN 中断连接 | `downloads._fetch` 自动续传 6 次 + Range |
| 勾选后点下载“没反应” | 旧实现前端串行 REST（约 3 分钟）+ 无进度 + 单个 403 中断整批 | `service.enqueue_downloads_batch` + `downloads.batch` 后台任务 |
| 商店 mod 全红（redscript 编译失败） | 缺框架本体（如 Virtual Atelier / Mod Settings） | 依赖检查 + 按 ID 安装（`deps/*`、`mods/install-by-id`） |
| 卸载后原文件丢失 | 旧代码删文件失败仍清备份 | `install/deploy.py::uninstall`：失败即停、保留清单与备份 |
| 两个 mod 同路径互相删 | 没有归属概念 | `deploy` 接管 + `manifest_owner` 校验 |
| 下载记录越积越多 | 没有清理 | `db.prune_downloads`：装完即删 done、失败/取消 24h、清理按钮 |
| 依赖偶发漏装 | 网络失败被缓存成“无依赖” | `service._requirements`：失败不写 `requirement_scan` |

### 9.4 重置/迁移数据

- 想全新开始：关程序 → 删除 `<data>`（项目 `data/` 或 `%LOCALAPPDATA%\CP2077ModManager`）→ 重新启动；
- 想临时用另一个数据目录（测试/多套配置）：启动前设 `CPMGR_HOME=C:\some\dir`；
- 迁移失败：旧目录会被保留，`<data>/.migrated` 里有 `moved/failed` 记录，日志里也有。

---

## 10. 已知限制与后续路线图

### 10.1 已知限制

- 仅 Windows；仅 Cyberpunk 2077（代码里 `GAME_DOMAIN/GAME_ID` 留了扩展位）。
- 不解析 `.archive` 二进制内容，不做 mod 冲突自动排序/合并（只提示+接管+备份）。
- 批量安装按选择顺序执行，**不会自动把前置排前面**；前置需先装。
- REDmod 只做识别与 `-modded` 提示，不自动改启动项。
- 无 collection 支持、无 i18n、无浏览器文件夹选择器（下载目录靠手填/粘贴）。
- 冒烟测试依赖本机 Windows + Nexus key。

### 10.2 Backlog（建议顺序）

**P0**
1. 平台层抽象，让单测可在纯 Linux/WSL 跑（§1.3 的清单）；为 Linux/Steam Deck 提供只读/有限支持。
2. 批量安装前自动依赖排序（拓扑排序：前置先装；`service.batch_deploy`）。
3. 安装前自动跑一次依赖检查，缺必需前置时阻断并引导（`service.analyze_download` 前置调用 `dependency_report`）。

**P1**
4. 「更新已装 mod」：下载新版本 → 卸载旧 → 装新，保留备份与 manifest 历史。
   多文件 mod 的更新要按 mod 分组下载全部文件（v0.1.9 已支持，更新流程还未自动化）。
5. REDmod 支持完善：检测 `tools/redmod`，引导 Steam 启动项 `-modded`，REDmod 加载顺序。
6. 下载目录的浏览器内选择器（本地页面可调后端弹窗/让用户粘贴路径，二选一）。
7. 冲突可视化：同目标文件的 mod 列表、覆盖关系、可选"跳过"（目前自动接管）。

**P2**
8. Nexus Collections 导入（collection revision API）。
9. 多游戏支持（游戏域/ID/安装规则抽象成 profile）。
10. 打包单文件 exe（PyInstaller；注意 Store Python 与 `data/` 目录策略）。
11. UI 重构（拆 JS 模块、轻量构建），英文界面。

**P3**
12. `.archive` 内容级冲突检测（调用 WolvenKit CLI，可选依赖）。
13. 下载校验增强（若 Nexus 暴露哈希则校验；目前只校验大小/zip 完整性）。

---

## 11. 开发约定

- **只用标准库**（`pyproject`/依赖为 0）：新增依赖前先讨论；Unix 侧包装成可选。
- **中文 UI/日志**；错误信息要给“下一步动作”（用户可执行），不要只抛异常字符串。
- **不改游戏目录里不属于 manifest 的文件**；任何覆盖前备份；卸载失败保留备份。
- **新长任务**：`tasks.run` + 前端 `waitTask`；不要同步阻塞 HTTP。
- **改 DB 结构**：同步 `_migrate()`，并在 `test_*` 里加迁移用例。
- **改前端**：单文件 `index.html`；记得 `X-Token`；元素 id/事件委托自查。
- **改完必须跑**：95 单测 + 前端静态自查；改动下载/安装/依赖时再跑 31 项冒烟。
- **版本号**：`core/paths.py::APP_VERSION`；设计记录追加到 `DESIGN.md` 附录，用户文档同步 `README.md`。

---

## 12. 安全红线

1. 部署目标路径必须在游戏目录内（`install/planner.py` 已校验，添加新入口时别绕过）。
2. zip 条目禁止 `..`/绝对路径/含冒号段；7z 解压后还要 `_verify_no_escape` 二次检查。
3. API key：DPAPI 加密入库；日志/界面不明文；文档不要写真实 key。
4. 本地 HTTP：127.0.0.1 + token + Host 白名单；新增静态文件路由勿引入 `..` 穿越。
5. nxm 协议注册会改 HKCU：必须备份原 handler、取消注册时还原；当前 handler 不属于本程序时拒绝删除。
6. 修改下载目录前检查活动任务；迁移失败必须保留旧数据。
7. 测试/冒烟不得写真实游戏目录；冒烟只做 detect 与只读查询。

---

## 13. 版本历史摘要（详见 DESIGN.md 附录 A–G）

| 版本 | 内容 |
|---|---|
| 0.1.0 | 初版：清单/下载（Premium+nxm）/安装引擎/前端 |
| 0.1.2 | 修复下载 URL 含空格（规范化 + 镜像回退） |
| 0.1.3 | 网络中断自动续传（TLS EOF/5xx），手动重试改断点续传 |
| 0.1.4 | 批量入队提速+进度、4 并发下载、队列勾选/批量操作/自动清理 |
| 0.1.5 | 解压健壮性（临时路径解压、包丢失一键重下） |
| 0.1.6 | Store Python 数据重定向识别 + 自动迁移 + start.bat 提权提示 |
| 0.1.7 | 自定义下载目录（迁移/恢复默认/打开目录/剩余空间） |
| 0.1.8 | 通用启动迁移（非 Store Python 也能接管 Store 包缓存里的旧数据）+ 交接文档 |
| 0.1.9 | 一个 mod 支持下载多个文件（多选/批量全主文件），安装时合并为一次安装 |
| 1.0.0 | 统一「模组」页（模组+下载+安装状态一屏）+ 批量下载/安装/卸载/清理/依赖检查 |
| 1.0.1 | 总览页对已安装 mod 做轻量磁盘检查，文件被删/改动时显示「文件缺失（需修复）」 |
| 1.0.2 | 模组页加「全部/未安装/已下载/已安装」快捷筛选（带实时数量），后端返回 bucket 分类 |
| 1.0.3 | 卸载失败可重试；记录安装用过的压缩包，卸载后可直接「重新安装」不必重新下载 |
| 1.0.4 | 多套变体安装时可勾选跳过不用的那套（含混装检测）；内容相同的重复文件自动去重 |
| 1.0.5 | 游戏根目录说明文档统一收纳到 `mod-docs/<mod名>/`（不互相覆盖）；相同内容文件自动跳过 |

---

## 14. 接手检查清单（建议下一步）

```bash
cd /mnt/c/Users/Icefl/Documents/deepseek-harness/default-workspace/cp2077-mod-manager
WINPY=/mnt/c/Users/Icefl/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe

# 1) 环境自检
"$WINPY" --version
ls -la
git init && git add -A && git commit -m "baseline v0.1.8"   # 建议先建仓库

# 2) 基线必须全绿
"$WINPY" -m unittest discover -s tests -p "test_*.py"      # 期望 Ran 127 tests ... OK
"$WINPY" tests/smoke_live.py                               # 期望 ALL PASSED（33 项）

# 3) 启动一次，触发数据迁移并确认
"$WINPY" app.py     # 控制台出现 [迁移] ...；设置页能看到数据目录/下载目录
```

建议阅读顺序：`README.md` → 本文件 → `DESIGN.md`（附录是踩坑史）→ `core/paths.py` → `core/service.py` → `core/downloads.py` → `core/install/*` → `web/server.py` → `web/static/index.html`。

第一个建议做的任务：**§10.2 P0-1 平台层抽象**（这样以后你可以在 WSL 里直接 `python3 -m unittest`，不必每次调 Windows Python），或者 **P0-2 批量安装依赖排序**（用户收益最直接）。
