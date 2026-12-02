# CP2077 Mod Manager —— 设计方案（待审阅）

> 版本：v0.1（设计稿，未开始编码）
> 日期：2026-11-27
> 目标机器：`ice833_gaming\icefl` / Windows / Python 3.13.14
> 游戏：Cyberpunk 2077 2.5（`C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077`），当前**零 mod 环境**

---

## 1. 目标与范围

### 1.1 一句话目标

做一个本地运行的 CP2077 Mod 管理器：**用 Nexus API key 读出你 tracking centre 里的 mod → 勾选下载 → 一键装进游戏**，全程不需要手动解压、手动对目录。

### 1.2 v1 范围（做）

| # | 功能 | 你的原始需求 |
|---|---|---|
| F1 | API key 校验与本地加密保存；同步 tracking centre 全量清单（124 条，可刷新） | 需求 ① |
| F2 | 清单界面：筛选、排序、搜索、批量勾选、查看 mod 文件列表 | 需求 ② |
| F3 | 下载引擎：队列、进度、断点续传、失败重试（双模式，见 2.2） | 需求 ② |
| F4 | 安装引擎：自动识别 mod 类型 → 生成部署计划 → 备份 → 写入游戏目录 → 生成可卸载清单 | 需求 ③ |
| F5 | 已安装管理：卸载、还原备份、文件校验/修复、冲突提示、更新检查 | 需求 ③ 的闭环 |
| F6 | 游戏自动检测（Steam/GOG/Epic + 版本 + 写权限 + REDmod 状态） | 需求 ③ 的前提 |
| F7 | 中文界面、深色主题、日志与诊断导出 | 体验 |

### 1.3 v1 不做（明确排除，避免范围膨胀）

- ❌ 不做 mod 冲突的**自动排序/合并**（CP2077 archive 加载顺序由文件名决定，自动排序风险高；只做"冲突提示 + 覆盖确认"）
- ❌ 不解析 `.archive` 二进制内容做深度冲突检测（v2 再考虑用 WolvenKit CLI）
- ❌ 不做 profile 多套配置切换、不做 mod 集合（collection）导入
- ❌ 不做多游戏（代码留 `game_domain` 字段，v1 只实现 cyberpunk2077）
- ❌ 不自建 CDN / 不绕过 Nexus 的下载授权机制

---

## 2. 关键约束（均为本机实测结论，直接决定设计）

### 2.1 API key 是非 Premium 账号 —— 这是最大的设计约束

实测结果：

| 探测项 | 结果 |
|---|---|
| `GET /v1/users/validate.json` | 200，账号 `modhand833`，**`is_premium: false`** |
| `GET /v1/games/cyberpunk2077/mods/107/files.json` | 200，可拿到全部文件（130 个文件、file_id、大小、分类） |
| `GET /v1/.../files/{id}/download_link.json` | **403**：`"You don't have permission to get download links from the API without visiting nexusmods.com - this is for premium users only."` |
| GraphQL v2 `POST /v2/graphql` | 200，schema 可自省，`mods(filter,sort,offset,count)` 可用 |
| 限流响应头 | `x-rl-hourly-limit: 2000`、`x-rl-daily-limit: 20000` |

**结论**：非 Premium 账号不能"只靠 API key 直接下载"。必须先由**你在浏览器里对该文件点一次下载**，Nexus 才会签发一个带 `key`/`expires` 的 `nxm://` 授权回调，模组管理器再拿这两个参数去 `download_link` 接口换取真实下载地址。这正是 Vortex / MO2 的免费账号流程（已核实现有开源实现的处理方式与错误码：`400` 授权无效、`403` 需授权、`410` 授权过期）。

### 2.2 下载流程因此必须双模式

| 模式 | 触发条件 | 用户体验 | 自动化程度 |
|---|---|---|---|
| **P（Premium 直下）** | 账号 Premium | 勾选 → 队列自动跑完 | ★★★★★ |
| **A（nxm 授权，免费账号默认）** | 非 Premium | 勾选 → 弹出浏览器该文件页 → 你点"Mod manager download" → 程序自动接住回调并下载 | ★★★★☆ |
| **M（手动导入，兜底）** | 任何账号 / 7z 解不了 / 授权失败 | 你浏览器下载完，把文件拖进窗口或从"下载目录"自动匹配 → 程序接管安装 | ★★☆☆☆ |

> 你现在是免费账号，所以 **v1 的默认主流程是 A**。模式 P 照常实现（代码量很小），你哪天开 Premium 就自动切换成全自动，不用改程序。

### 2.3 游戏环境

| 项 | 实测值 | 影响 |
|---|---|---|
| 安装路径 | `C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077` | 需要自动检测 + 允许手动改 |
| 版本 | `ProductVersion 2.5` | 显示在界面上，提醒 mod 兼容性 |
| 现有 mod | **无**：`archive\pc\mod`、`r6\scripts`、`r6\tweaks`、`red4ext`、`mods`、`bin\x64\plugins` 全部不存在 | 首次安装要自动建目录；核心框架（CET/redscript/RED4ext/ArchiveXL/TweakXL）需要用户自行装或由 F5 的"依赖一键装"引导 |
| 目录 ACL | `BUILTIN\Users:(I)(F)` —— 当前用户对游戏目录**有完全控制** | **部署不需要管理员权限**（这是好消息；之前测到写失败是 DSH 沙箱限制，不是真实权限） |
| REDmod | 未启用（`mods/` 不存在） | 若装 REDmod 格式 mod，需要提示用 `-modded` 启动参数 |

### 2.4 安装规范（来自 redmodding 官方 wiki，作为规则引擎依据）

| 文件/内容 | 目标位置 |
|---|---|
| `.archive`、`.xl` | `<game>\archive\pc\mod\` |
| `.reds` | `<game>\r6\scripts\` |
| `.tweak`、`.yaml` | `<game>\r6\tweaks\` |
| `.lua` | `<game>\bin\x64\plugins\cyber_engine_tweaks\mods\<名字>\` |
| `.ini` | `<game>\engine\config\platform\pc\` |
| `.script` | 只能属于 REDmod，不能独立安装 |
| REDmod 格式 | `<game>\mods\<ModName>\`，目录内必须有 `info.json`，含 `archives/` 或 `tweaks/` |
| Legacy 格式 | 压缩包内直接是 `archive/` `bin/` `r6/` 顶层目录，与游戏目录**合并**（不能嵌套成 `bin\bin`） |

### 2.5 本会话自身的限制（影响"我怎么验收"）

我在 DSH 沙箱里对工作区外目录**只能读不能写**，游戏目录也在保护区外。所以：

- 安装引擎的全部单测会跑在 `tests/mock_game/`（工作区内伪造的游戏目录树）；
- **真实写游戏目录这一步，需要你亲自启动程序点一次**（程序本身在沙箱外运行，没有这个限制），或你在验收时授权我一次危险操作。

---

## 3. 总体架构

### 3.1 形态选型

**推荐：本地 Web 应用（Python 3.13 标准库 + 原生 HTML/CSS/JS，零第三方依赖）**

理由：

1. 本机有 `python 3.13.14`（系统 PATH），没有 node，`dotnet` CLI 不可用 —— Python 是唯一"现在就能跑"的运行时；
2. 只用标准库（`http.server`/`sqlite3`/`zipfile`/`urllib`/`ctypes`）就能覆盖全部需求，**不需要 `pip install`**，交付物不会因为依赖装不上而报废；
3. UI 用浏览器渲染，改样式不用重编译，我改完你刷新即见；
4. 后续要打包成单文件 exe 也只加 PyInstaller 一步。

备选（写在 §11 决策点让选）：PyInstaller 单文件 exe / DSH 插件页面 / Tauri 桌面壳。架构本身与形态解耦，换壳不影响 core。

### 3.2 组件图

```
┌──────────────────────────── 浏览器 UI (localhost:随机端口) ────────────────────────────┐
│  追踪清单 │ 下载队列 │ 已安装 │ 设置/诊断                                                  │
└────────────────────────────────────┬──────────────────────────────────────────────────┘
                                     │ JSON over HTTP + 本地 token（防 CSRF）
┌────────────────────────────────────▼──────────────────────────────────────────────────┐
│ web/server.py   ThreadingHTTPServer · 路由 · 静态资源 · 任务进度 (SSE 可选)              │
├───────────────────────────────────────────────────────────────────────────────────────┤
│ core/                                                                                  │
│  ├─ nexus/client.py   REST v1 + GraphQL v2 封装：重试/限流感知/ETag 缓存/错误码归一化     │
│  ├─ downloads.py      下载队列状态机 · Range 续传 · 授权等待 · 手动导入匹配              │
│  ├─ install/detect.py 压缩包结构扫描 → 类型判定（legacy / redmod / 未知）                │
│  ├─ install/planner.py 部署计划（src→dst）· 冲突检测 · 覆盖确认                          │
│  ├─ install/deploy.py  备份 → 复制（原子）→ manifest → 回滚                              │
│  ├─ game.py           Steam/GOG/Epic 检测 · 版本 · 写权限 · REDmod 状态                   │
│  ├─ db.py             SQLite（WAL）· schema 迁移                                         │
│  └─ secrets.py        Windows DPAPI 加密 API key                                         │
├───────────────────────────────────────────────────────────────────────────────────────┤
│ 系统层：HKCU\Software\Classes\nxm（协议注册）· 单实例互斥 · 文件系统                        │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

### 3.3 数据与文件布局

```
%LOCALAPPDATA%\CP2077ModManager\
├─ app.db                 SQLite：设置/缓存/队列/安装清单（API key 单独 DPAPI 加密）
├─ logs\app-YYYYMMDD.log  轮转日志（API key 永不落盘）
├─ cache\api\             GraphQL/REST 响应缓存（带 TTL）
├─ downloads\             <mod_id>-<file_id>-<filename>.part / 完成文件
├─ staging\<install_id>\  解压暂存区（安装完可清理）
├─ backups\<install_id>\  被覆盖文件的原始备份
└─ manifests\<install_id>.json  每个安装的完整文件清单（卸载/校验依据）
```

### 3.4 SQLite 数据模型（核心表）

```sql
settings(key TEXT PK, value TEXT, is_secret INT);            -- api_key 用 DPAPI 加密后存
mod(       mod_id INT PK, game TEXT, name, author, category, version,
           downloads INT, endorsements INT, adult INT, summary, url,
           updated_at TEXT, fetched_at TEXT);
tracked(   mod_id INT PK, game TEXT, tracked_at TEXT);        -- tracking centre 原始清单
mod_file(  file_id INT PK, mod_id INT, name, category, file_name,
           size_kb INT, uploaded_at TEXT, is_primary INT);
download(  id INTEGER PK, mod_id INT, file_id INT, mode TEXT,  -- P/A/M
           status TEXT, bytes_total INT, bytes_done INT, path TEXT,
           auth_key TEXT, auth_expires INT, error TEXT, created_at TEXT);
install(   id INTEGER PK, mod_id INT, file_id INT, name TEXT,
           install_type TEXT, staging_path TEXT, version TEXT,
           status TEXT, deployed_at TEXT);
manifest(  install_id INT, rel_path TEXT, target_path TEXT,
           size INT, sha256 TEXT, backup_path TEXT);
backup(    install_id INT, target_path TEXT, backup_path TEXT);
game(      id INTEGER PK, path TEXT, version TEXT, redmod INT, writable INT);
```

---

## 4. 三条核心流程

### 4.1 同步 tracking centre（F1）

```
启动 → GET /v1/users/validate.json（失败=key 无效，引导去 myaccount?tab=api 生成）
     → GET /v1/user/tracked_mods.json（124 条）
     → 差异比对 tracked 表：新增 N / 取消追踪 M
     → 对新增/变更的 mod 分批（40 个/请求）走 GraphQL 别名批量补名
        （filter 注意：按 modId 过滤时必须同时给 gameId）
     → 写入 mod 表 → 清单页渲染
```

- 缓存策略：清单 5 分钟内不重复请求；mod 详情 24 小时；手动"刷新"强制穿透。
- 隐藏/下架的 mod（你这 5 个：`1079 / 4535 / 4649 / 8938 / 9118`）单独折叠展示，标灰、不可下载。
- 限流：客户端读 `x-rl-hourly-remaining`，剩余 < 100 时 UI 顶部黄条提示并暂停后台刷新。

### 4.2 下载（F3）—— 双模式状态机

```
                    ┌────────────── Premium ──────────────┐
 勾选 → PENDING ────┤                                     ├──→ DOWNLOADING → VERIFYING → DONE
                    └── 免费账号 → AUTHORIZING ──(nxm)──→ ┘            │
                                      │ 超时(15min)/失败               │ Range 断点
                                      ↓                                ↓
                                   FAILED ←──────────────────────── FAILED(可重试，保留 .part)
```

**模式 A 细节（免费账号主流程）**：

1. 用户点"下载"→ 程序打开浏览器：`https://www.nexusmods.com/cyberpunk2077/mods/<mod_id>?tab=files&file_id=<file_id>&nmm=1`
2. 用户点页面上的 "Mod manager download" → Nexus 弹 `nxm://cyberpunk2077/mods/<mod_id>/files/<file_id>?key=...&expires=...&user_id=...`
3. 程序已注册该协议（`HKCU\Software\Classes\nxm\shell\open\command` = `<程序> --nxm "%1"`），单实例机制把 URL 转交给主进程
4. 主进程校验：mod_id/file_id 与等待中的任务一致、`expires` 未过期、`user_id` 与 API key 用户一致
5. 用 `apikey` + `?key=&expires=` 请求 `download_link.json` → 拿到 CDN 地址 → 下载（带 Range 续传）
6. 任何一步失败都给出可读原因（"授权过期，请重新点一次"等），而不是抛 500

**模式 M 细节（兜底）**：监听 `%USERPROFILE%\Downloads` 新增的 `*.zip/rar/7z`，用"文件名包含 mod 名/file 名"做匹配推荐，用户确认后关联到对应 mod_file；也支持直接拖拽文件到窗口。

**校验**：下载完成后校验 zip 可读（CRC）+ 大小与 API 的 `size_kb` 相符（允许 ±10%），失败标记 `FAILED(校验失败)`。

### 4.3 安装（F4/F5）—— 识别 → 计划 → 备份 → 部署 → 可卸载

```
下载完成
  → 解压到 staging（zipfile；7z/rar 见 §7 依赖策略）
  → detect：扫描文件树判定类型（见 §4.4）
  → planner：生成 [(源文件, 目标绝对路径)]，并检测：
        · 目标文件已存在且不属于任何安装 → 标记"将覆盖游戏原文件"，强制备份
        · 目标文件属于另一个已装 mod → 冲突提示：跳过 / 覆盖（默认跳过并告警）
  → 用户确认面板（显示：类型、文件数、总大小、目标目录、冲突摘要）
  → deploy：
        1) 写 manifests/<id>.json（含 status=deploying）
        2) 备份将被覆盖的文件到 backups/<id>/
        3) 逐文件复制（.part 临时名 + 原子 rename）
        4) 更新 DB：install.status=deployed
  → 失败：按逆序删除已写文件 + 还原备份 → status=rolled_back（保证游戏目录回到原状）
```

**卸载**：读 manifest → 逆序删除"属于本安装"的文件 → 还原 backup → 清理空目录 → 删除 manifest。
**校验/修复**：重算 sha256 对比 manifest → 报告"缺失/被改动"文件 → 一键重装。
**更新检查**：已装 `version` vs 该 mod 最新 MAIN 文件版本/`updated_at` → 清单页显示"有新版本"角标。

### 4.4 类型识别规则引擎（按优先级，命中即停）

| 优先级 | 判定条件 | 处理 |
|---|---|---|
| R1 REDmod | 深度 ≤1 的目录里有 `info.json`，且存在 `archives/` 或 `tweaks/` 子目录 | 整体搬到 `<game>\mods\<目录名>\`，提示需 `-modded` 启动 |
| R2 标准 legacy | 顶层就是 `archive/` `bin/` `r6/` `red4ext/` `engine/` `mods/` | 相对游戏根目录整体合并（关键：避免 `bin\bin` 嵌套） |
| R3 带多余外套 | 前 N 层是无关目录，但内部出现 R2 的目录集合 | 以"最深合法根"为基准剥离外层，再按 R2 |
| R4 散文件按扩展名 | 无目录结构，只有文件 | `.archive/.xl`→`archive\pc\mod`；`.reds`→`r6\scripts`；`.tweak/.yaml`→`r6\tweaks`；`.lua`→CET mods；`.dll`→`red4ext\plugins\<名>`；`.ini`→`engine\config\platform\pc`；`.json(info.json)`→按 R1 处理 |
| R5 无法判定 | 以上都不中 | 安装向导"手动模式"：展示文件树，让用户为每个文件组选目标目录（类似 MO2 的 installer），并记住该 mod 的手动映射供下次复用 |

> 每个判定都在确认面板显示"判定依据"（例如：`检测到 info.json + archives/ → REDmod 格式`），用户可一键改判为 legacy 或手动模式 —— 这是防止"智能识别猜错"的兜底。

---

## 5. 界面设计（中文，深色）

### 5.1 信息架构

```
┌────────────────────────────────────────────────────────────────────────────┐
│ CP2077 Mod Manager        [账号 modhand833 · 免费]  [游戏 2.5 · 可写]  [?] │
├──────────┬─────────────────────────────────────────────────────────────────┤
│ ▸ 追踪清单│  [搜索____] [分类▾] [仅看有更新☐] [仅未安装☐] [刷新]  共 124 个  │
│ ▸ 下载队列│  ☐ 名称                分类      版本    更新     状态          │
│ ▸ 已安装  │  ☐ Cyber Engine Tweaks 资源     1.38.1  10-26  新装 / 已装     │
│ ▸ 设置    │  ☐ ArchiveXL           资源     1.28.12 11-26  ⬆有新版        │
│          │  ...   [已选 3 个 → 加入下载队列]                                │
└──────────┴─────────────────────────────────────────────────────────────────┘
```

### 5.2 关键交互

- **追踪清单页**：表头排序、行内"查看文件"抽屉（列出 MAIN/OPTIONAL/OLD 文件，可换选）、多选批量入队、右侧"依赖"提示。
- **下载队列页**：每行状态（等待授权/下载中 xx% / 15.0 MB/s / 校验中 / 完成 / 失败原因）；免费账号模式下**显著提示"需要你在浏览器里点一次授权"**并给倒计时 + "重新打开授权页"按钮；支持暂停/取消/重试。
- **安装确认弹窗**：类型徽章 + 判定依据 + 目标路径树 + 冲突列表 + "写入 N 个文件"危险提示（首次安装非空目录时二次确认）。
- **已安装页**：每个安装可展开文件清单；操作：卸载 / 校验修复 / 打开所在目录 / 在 Nexus 打开页面 / 更新。
- **设置页**：API key（输入后只显示 `63Ci******Q==`，保存后永不明文回显）、游戏路径（自动检测 + 手动浏览）、下载/临时目录、7z 路径、是否启用 hardlink、日志导出。

---

## 6. 技术要点与实现细节

### 6.1 Nexus 客户端

- REST v1：`/users/validate.json`、`/user/tracked_mods.json`、`/games/{g}/mods/{id}.json`、`/games/{g}/mods/{id}/files.json`
- GraphQL v2：批量详情（别名法，40 个/请求；`mods(filter:{gameId:[{value:"3333"}], modId:[...]})`）
- 统一错误模型：`AUTH / FORBIDDEN / NEED_AUTHORIZATION / AUTH_EXPIRED / RATE_LIMITED / NOT_FOUND / NETWORK`，前端按类型给中文提示
- 重试：网络类指数退避（2/4/8s，最多 3 次）；限流类不重试，直接排队等窗口
- 所有请求带 `User-Agent`，日志脱敏（key 只记前 6 位）

### 6.2 安全

- API key：`CryptProtectData`（DPAPI，当前用户作用域）加密存 DB；不写明文配置、不写日志、不回显
- 本地 HTTP 服务：只绑 `127.0.0.1`，随机端口，启动时生成一次性 token 写进 `%LOCALAPPDATA%` 的权限受限文件，前端所有请求带 `X-Token`（防其他本地程序/网页 CSRF 打你的服务）
- 路径安全：部署目标必须 `resolve()` 后仍在游戏根目录内（防 zip 路径穿越 `..\` 与绝对路径条目）
- 危险操作（覆盖已有文件、卸载）默认二次确认

### 6.3 可靠性

- DB 用 WAL；部署前写 journal（manifest 先落盘再复制），崩溃后启动检测 `deploying` 状态并提供"回滚/继续"
- 复制用 `.cpmgr.tmp` 临时名 + `os.replace` 原子落盘
- 文件复制默认**保留 mtime**；可选 hardlink（同盘时秒装、省空间，用 `os.link`，失败自动回退 copy）
- 卸载只删 manifest 里登记的文件，绝不 `rmtree` 游戏目录

### 6.4 REDmod 支持（P1）

识别到 REDmod 格式时：提示"需要以 `-modded` 启动"，并给出 Steam 启动项设置说明（或检测 REDmod 是否已安装 `tools/redmod`）。**默认仍优先装 legacy 格式**（wiki 与社区共识：legacy 兼容性更好）。

### 6.5 依赖处理（P1）

通过 GraphQL `mod.modRequirements` 获取"必需依赖"，在清单页标出"缺依赖"；提供"一并加入队列/标记已装"。若 GraphQL 字段不足以判断，降级为展示 mod 页链接由用户判断（**不猜**，避免误装）。

---

## 7. 依赖与打包策略

| 需求 | 方案 | 备注 |
|---|---|---|
| `.zip` 解压 | `zipfile`（标准库） | 覆盖 90%+ |
| `.rar` / `.7z` | 检测系统 `7z.exe`（`C:\Program Files\7-Zip`、`C:\Program Files (x86)\7-Zip`）；找不到则提示安装或走"手动导入" | 不引入 pip 依赖；**不自带 7z 二进制**（版权/体积） |
| Excel/CSV 导出 | 已有 `openpyxl` 可用（可选附加功能） | 非必需 |
| 打包成 exe | PyInstaller（可选，见决策 D1） | 需要一次 `pip install`，网络已通 |

---

## 8. 里程碑与验收标准

| 里程碑 | 内容 | 验收（我会怎么证明） | 预估规模 |
|---|---|---|---|
| **M0 骨架** | 本地服务 + token + 设置页 + API key 校验/加密 + 追踪清单只读表格（复用已抓的 124 条） | 打开浏览器能看到清单；重启后 key 仍有效且不明文；错误 key 有中文报错 | ~900 行 |
| **M1 详情** | mod 详情/文件列表/多选/筛选排序/更新角标 | 124 个 mod 全部能展开文件；选 5 个能看到准确大小与版本 | ~700 行 |
| **M2 下载引擎** | 队列 + 模式 P + 模式 A(nxm 注册/单实例/授权等待) + 断点续传 + 手动导入 | 真实下载 2 个小 mod（<5 MB）成功；断网重连能续传；过期授权有明确提示 | ~1100 行 |
| **M3 安装引擎** | 识别/计划/备份/部署/清单/卸载/冲突 + mock 游戏目录全流程测试 | mock 目录：安装→校验→卸载后目录逐字节还原；3 类真实 mod 压测（archive / reds / REDmod） | ~1200 行 |
| **M4 打磨** | 依赖提示、REDmod 提示、诊断导出、打包、文档 | 全流程给你演示一遍：从清单里装 3 个 mod 进游戏并成功启动 | ~600 行 |

> M2 末尾会需要你配合一次：在浏览器点"Mod manager download"（这是免费账号机制决定的，无法完全免交互）。

---

## 9. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| Nexus 页面/接口变更或 Cloudflare 加强 | 清单/授权流失效 | 全部走官方 API + nxm 协议（不爬网页）；错误码显式映射；保留手动导入兜底 |
| 非 Premium 授权流程被 Nexus 调整 | 下载不可用 | 模式 M 兜底；代码里模式 P/A/M 解耦，切换只改一个策略 |
| 智能识别判错安装位置 | mod 不生效/游戏异常 | 确认面板显示判定依据 + 可改判 + 手动模式；卸载/还原保证可回退 |
| 用户覆盖了核心文件后游戏崩溃 | 需重装游戏 | 覆盖前强制备份；提供"一键还原全部"；提示 Steam 校验完整性 |
| 下载文件被 Nexus 标记成人内容被过滤 | 清单缺项 | 你的 41 个成人内容 mod 已确认能通过 GraphQL 拿到，无需特殊处理 |
| 7z/rar 文件 | 部分 mod 装不了 | 检测 7-Zip，缺则引导；或手动导入后用系统关联解压 |

---

## 10. 交付物清单（M4 完成后）

1. `cp2077-mod-manager/` 源码 + `start.bat` 一键启动
2. `DESIGN.md`（本文件）+ `README.md`（安装/使用/常见问题）
3. 可选：`CP2077ModManager.exe` 单文件版
4. 一份实机演示记录：从追踪清单勾选 → 下载 → 安装 → 游戏内验证

---

## 11. 待你拍板的决策点

| # | 决策 | 选项 | 我的建议 |
|---|---|---|---|
| **D1** | 交付形态 | (a) 本地 Web 应用 + `start.bat`；(b) 再打包成单文件 exe；(c) DSH 插件里的页面 | **(a)**，M4 再加 (b) |
| **D2** | 免费账号下载方式 | (a) 接受"浏览器点一次授权 + 自动接回调"（模式 A）；(b) 只做手动下载后拖入（模式 M，最省事但每步都要你动手）；(c) 你打算开 Premium，只做模式 P | **(a) 为主 + (b) 兜底**；P 顺手实现 |
| **D3** | REDmod 格式 | (a) v1 只支持 legacy，遇到 REDmod 给提示 + 跳过；(b) 支持 REDmod 安装并提示 `-modded` | **(b)**，识别不复杂，但默认不推荐用 |
| **D4** | 写游戏目录的方式 | (a) 直接写（实测 ACL 允许，无需管理员）；(b) 每次部署弹 UAC 提权 | **(a)**，等你哪天搬到没有写权限的目录再切 (b) |
| **D5** | 依赖一键安装 | (a) v1 只提示缺失依赖；(b) 自动把必需依赖加入队列并一起装 | **(b) 列为 M4 可选项**，先做提示 |
| **D6** | 界面 | 中文深色（默认）；是否要浅色/英文 | 先中文深色 |
| **D7** | 是否现在就动手 | 批准本设计后我从 M0 开始，每个里程碑给你可运行版本 | — |

---

## 附录 A：实测证据记录

| 时间 | 调用 | 结果 |
|---|---|---|
| 2026-11-27 | `GET /v1/users/validate.json` | 200，`modhand833`，`is_premium:false`，`user_id:182941623` |
| 2026-11-27 | `GET /v1/user/tracked_mods.json` | 200，124 条，全部 `cyberpunk2077`，限流头 2000/h、20000/d |
| 2026-11-27 | `GET /v1/games/cyberpunk2077.json` | 200，`mods:27640`、`file_count:184046`、`gameId:3333` |
| 2026-11-27 | `POST /v2/graphql`（introspection） | 200，`Query.mods(filter,sort,offset,count) → ModPage{nodes,totalCount}` |
| 2026-11-27 | `GET /v1/games/cyberpunk2077/mods/107/files.json` | 200，130 个文件 |
| 2026-11-27 | `GET .../files/168615/download_link.json` | **403**，仅 Premium |
| 2026-11-27 | 本地游戏目录探测 | 2.5 版、零 mod、ACL `Users:(F)` 可写 |
| 2026-11-27 | 已生成数据 | `nexus/tracked_2077_mods.xlsx`（119 条，5 条已隐藏） |

## 附录 B：参考

- Nexus API v1：官方 REST（`api.nexusmods.com/v1`），限流响应头见上
- Nexus API v2：GraphQL（`api.nexusmods.com/v2/graphql`）
- 免费的 nxm 授权机制参考实现：[GameNative PR #1720](https://github.com/utkarshdalal/GameNative/pull/1720)（nxm intent + `?key=&expires=` 换链接 + 400/403/410 错误码）
- 安装规范：[redmodding wiki - Using Mods](https://wiki.redmodding.org/cyberpunk-2077-modding/for-mod-users/users-modding-cyberpunk-2077)
- 已抓取的数据：`nexus/tracked_2077_mods.{xlsx,csv,md}`

## 附录 C：v0.1.1 实现更新（批量入队 / 并发下载 / 队列管理）

首版之后根据实测与反馈补的三块能力：

1. **批量入队提速 + 进度**
   - 实测瓶颈：前端逐个 mod 串行调用 REST `files.json`，单个 1.56 秒，126 个约 3 分钟；
     且循环里没有逐项容错，一个已下架 mod 的 403（`Mod not available`）会让整批失败。
   - 改为 `POST /api/downloads/batch` 后台任务 + `GET /api/tasks/{id}` 进度轮询。
   - 文件列表改用 GraphQL 别名批量：`modFiles(modId, gameId)` 40 个/请求，126 个 mod 约 3 次请求，
     实测 2–13 秒；结果写入 `mod_file` 缓存，二次入队 <1 秒。
   - 主文件选取规则：`primary` > `MAIN` > 非归档/旧版 > 最新上传；`REMOVED` 永不选。
   - 逐项容错 + 去重 + 结束汇总（成功 N / 跳过 M + 原因）。

2. **最多 4 个并发下载**
   - `DownloadManager` 由单 worker 改为 6 槽位线程池，`concurrency` 默认 4（设置页可调 1–6，即时生效）。
   - 任务认领用原子 SQL：`UPDATE download SET status='downloading' WHERE id=? AND status IN
     ('queued','authorized')`，靠 `rowcount==1` 保证多 worker 不重复下载。
   - 已授权任务优先抢占（授权 15 分钟过期）；免费账号的 queued 任务会被 worker 转成
     `authorizing` 等待网页点击。

3. **下载队列勾选 + 批量处理 + 自动清理**
   - 队列加勾选框/全选；批量重试、批量取消、批量移除、批量安装（先出汇总预览，再一次性部署）。
   - 自动清理：安装成功后自动删除对应 done 记录；`failed`/`canceled` 超过 24 小时自动清理；
     另有「清理记录」按钮（`POST /api/downloads/prune`）。

对应测试：`tests/test_batch_features.py`（14 例）、扩展后的 `test_queue_and_recovery.py`（7 例），
以及 `smoke_live.py` 的 25 项真实 API 检查（含批量入队耗时与去重断言）。

## 附录 D：v0.1.4 实现更新（依赖检查 / 按 mod ID 安装）

起因：真实案例里商店 mod 装了一堆、本体没装，导致 redscript 全量编译失败
（`unresolved type 'VirtualShopRegistration'` / `method 'AddStore' not found`）。

1. **依赖检查**
   - 数据源：GraphQL `modRequirements.nexusRequirements`（`modId/modName/notes/url`），别名批量 40 个/请求；
     缓存进 `mod_requirement` + `requirement_scan` 两张表（含"无依赖"的扫描标记），避免重复请求。
   - "已安装"判定 = 管理器安装记录（`install.status='deployed'`）∪ 核心框架目录扫描：
     `CORE_MOD_FILES`（CET/redscript/RED4ext/ArchiveXL/TweakXL/Codeware/Mod Settings）
     与 `CORE_MOD_PATH_TOKENS`（Virtual Atelier 的 `virtualatelier` / `virtual-atelier` 目录特征）。
     这样手动装过的框架不会被误报缺失。
   - `POST /api/deps/check` 后台任务：返回 required / optional（按 notes 里的 "optional" 区分）/
     installed / queued / missing_names。
   - `POST /api/deps/install`：从目标 mod 出发 BFS（深度 ≤3）收集缺失前置，
     每个前置按 mod ID 走 GraphQL 取详情 + `modFiles` 挑主文件入队；已装的不重复加。

2. **按 mod ID 安装**
   - `POST /api/mods/install-by-id`：不需要先在 Nexus 上 Track，直接给 mod ID，
     `batch_mod_details` + `mod_files_graphql` → 主文件入队。
   - 用途：装不在追踪清单里的前置（本次的 2987 / 4885 就是这种情况）。

3. 回归：`tests/test_dependencies.py`（12 例）+ `smoke_live.py` 扩到 28 项
   （含真实 Nexus 上 Hyst Atelier Store(6015) → Virtual Atelier(2987) → Mod Settings(4885) 的链路）。

## 附录 E：v0.1.5 解压健壮性

现场：`7-Zip 解压失败（2）：… ERROR: 系统找不到指定的路径`，指向
`%LOCALAPPDATA%\CP2077ModManager\downloads\<mod>-<file>-<name>.7z`。

判断：7z 的 "path not found" 表示**调用 7z 那一刻输入文件不可见**（被隔离/清理/虚拟化环境），
而不是包内结构问题。复现测试确认：同样的文件名含空格、目标目录含空格时，本机 7-Zip 26.06 解压正常。

因此做了三层加固：

1. **解压入口二次校验**：`extract()` 与 `_extract_7z()` 都检查存在性与大小（>0），
   缺失/为空时抛出带操作指引的 `ArchiveError`，不再把 7z 的原始错误直接丢给用户。
2. **复制到简短临时路径再解压**：包先复制到 `staging/_7z/a<随机>.7z` 再交给 7z，
   解压完删除，规避长路径/空格/特殊字符/编码差异。
3. **UI 可恢复**：`download_rows()` 对 `done` 但文件缺失的记录返回 `file_missing`，
   界面显示「压缩包已丢失」+「重试」；`analyze_download()` 遇到缺失会把记录标为 `failed`，
   一键重试即可重新走下载/授权流程。

回归：`tests/test_archive_recovery.py`（7 例：缺失/空文件标记、`file_missing` 标记、
zip 正常解压、7z 带空格路径解压）。

## 附录 F：v0.1.6 Microsoft Store 版 Python 的数据目录重定向

**现场**：`7-Zip … ERROR: 系统找不到指定的路径`，路径为
`%LOCALAPPDATA%\CP2077ModManager\downloads\<mod>-<file>-<name>.7z`。

**根因**：双击 `start.bat` 时 `python` 解析到
`C:\Users\<用户>\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_*\python.exe`，
即 **Microsoft Store(MSIX) 版 Python**。MSIX 包身份的进程写 `%LOCALAPPDATA%` 会被重定向到
`%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.*\LocalCache\Local\...`：
Python 进程自己看得见，但 7z.exe 是普通 Win32 进程、看不到重定向后的文件。实测旧数据确实在包缓存目录里
（app.db + 700 个文件 + 6.25 GB 下载缓存），因此 7z 必然报“找不到路径”。
同一原因也解释了“无法以管理员身份启动”：MSIX 应用不能提权运行。

**修复**：
1. `paths.is_packaged_python()` 通过 `sys.executable` 路径与 `Packages\PythonSoftwareFoundation.Python.*`
   双重判定；命中时 `data_root()` 改为 `<项目目录>\data`（真实文件系统路径，子进程可见）。
2. `paths.migrate_legacy()`：首次启动把旧的重定向目录逐项搬到新目录——先 `os.replace`（同盘瞬时），
   失败再复制；**任一项失败就保留旧目录、绝不删数据**；搬完调用 `db.rewrite_paths()`
   重写 `download.path` / `install.staging_path` / `manifest.backup_path` / `backup.backup_path`
   （游戏目录路径不动）。
3. 黏性：普通 Python 启动时若发现 `<项目>\data\app.db` 存在，继续使用该目录，避免切换解释器后“数据消失”。
4. `start.bat`：检测到提权时提示“不需要管理员权限”；优先 `py -3`，其次 `python`。

**验证**：Store Python 下实测 `is_packaged_python=true`、`data_root=<项目>\data`；
`tests/test_paths_migration.py` 9 例覆盖路径选择、改名/复制回退、失败保留旧数据、DB 路径重写。

## 附录 G：v0.1.7 自定义下载目录

需求：下载量大时需要把压缩包放到别的盘/目录。

实现要点：

1. **运行期覆盖**：`paths.downloads_dir()` 支持 `set_downloads_override(path)`，
   Service 启动时从数据库 `settings.download_dir` 恢复；下载、续传 `.part`、迁移、校验都走同一函数。
2. **保存并迁移**（`POST /api/settings/download-dir`，后台任务）：
   - 校验绝对路径、可创建、可写、不能是文件；
   - **有未完成下载任务时拒绝**（避免半途换目录导致 .part/成品分居两处）；
   - 把当前目录里的文件逐项 `os.replace`（同盘瞬时），失败退回复制+删除；
     失败的项列出来并保留在原处；
   - 落库 `settings.download_dir`（默认目录时清空），应用 override；
   - 用 `db.rewrite_paths()` 把 `download.path` 等记录的旧前缀改成新前缀。
3. **恢复默认**：传空路径，同样走迁移逻辑，并把设置清空。
4. **打开目录**（`POST /api/open-dir`）：只允许打开数据目录/下载目录/游戏目录，防止任意路径被打开。
5. 设置页显示当前目录、默认目录、磁盘剩余空间；`/api/status` 增加
   `downloads_dir / default_downloads_dir / download_dir_custom / downloads_free_bytes`。

回归：`tests/test_download_dir.py` 8 例（默认值、迁移文件并改 DB、重启后保持、恢复默认、
拒绝相对路径/活动任务/文件路径、打开目录白名单），smoke 扩到 31 项。

## 附录 H：v0.1.8 通用启动迁移 + 交接文档

为方便在 **WSL** 里用 DSH 继续开发（编辑在 WSL、运行调 Windows Python），把迁移逻辑从
「仅 Store Python」扩展成通用：

- `paths.legacy_candidates()` 收集所有可能的历史数据目录：`%LOCALAPPDATA%\CP2077ModManager`
  与 `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.*\LocalCache\Local\CP2077ModManager`；
- `paths.migrate_if_needed()`：目标目录已有 `app.db` 就不动；否则按候选顺序找第一个有数据的目录迁移；
  Store Python → 项目 `data\`，普通 Python → `%LOCALAPPDATA%\CP2077ModManager`
  （因此用 DSH 自带 Windows Python 首次启动，也能把 Store 包缓存里的旧数据接过来）；
- 迁移规则不变：逐项 rename → 失败复制；任一项失败保留旧目录；迁完重写 DB 路径。

同时新增 `HANDOFF.md`（WSL 开发方式、架构/接口/数据库、测试基线、坑与路线图）与 `.gitignore`；

## 附录 I：v0.1.9 一个 mod 下载多个文件 / 合并安装

有些 mod 需要多个文件（本体+补丁、分卷）。改动：

1. `NexusClient.pick_main_files()`：返回推荐下载的**全部**主文件（primary 集合 → MAIN 集合 → 非归档/旧版）；
   `pick_main_file()` 保留为“取第一个”的兼容接口（按 ID 安装/依赖安装仍用单文件）。
2. 批量入队：每个 mod 入队其全部推荐文件（按 file_id 去重，已在队列的跳过）。
3. 文件选择弹窗：单选 → **多选**，默认勾选推荐集合。
4. 合并安装：`Service.analyze_downloads()` 把同一 mod 的多个包解压到同一 staging，统一 detect/planner，
   生成**一个** install；新增 `install_download` 表记录安装↔下载记录关系；部署成功后清理这些下载记录。
   `batch_analyze()` 按 mod_id 分组后再合并分析，因此队列里多选同一 mod 的文件点「批量安装」即可。

回归：`tests/test_multi_file.py` 9 例（推荐集合、批量多文件入队/去重、合并安装+部署+卸载、拒绝跨 mod 合并、批量分组、单文件兼容）。

## 附录 J：v1.0.0 统一模组页 + 批量操作

目标：一屏看到「模组 / 下载 / 安装」三类状态，并能批量操作。

1. 后端聚合 `GET /api/mods`（`Service.mod_overview()`）：以 tracked ∪ 已有安装 ∪ 有下载记录 的 mod 为行，
   聚合下载计数（active/authorizing/downloading/done/failed）、安装信息（installed/版本/类型/待确认/失败），
   计算单一 `state`（authorizing/downloading/ready_install/installed/failed/not_downloaded/hidden）与 `update_available`。
2. 批量操作 `POST /api/mods/batch-action {action, mod_ids}`：
   - `download`：复用批量入队（多主文件、GraphQL 批量解析）；
   - `install`：按 mod 收集 done 下载 → 合并分析 → 逐个部署（复用 v0.1.9 的多文件合并安装）；
   - `uninstall`：按 mod 卸载全部 deployed 安装；
   - `clean-downloads`：删除该 mod 的所有下载记录与残片。
3. 前端：原「追踪清单」页替换为「模组」页（默认首页），列 = Mod/分类/版本·已装/下载/安装/更新于/操作；
   顶部状态、分类、关键词筛选；勾选后批量下载/安装/卸载/清理/检查前置；每行保留 文件/下载/安装/卸载/依赖 操作。
   「下载队列」「已安装」页保留用于授权、重试、校验。

回归：`tests/test_mod_overview.py` 8 例（状态聚合、批量下载/安装/卸载/清理、空选择报错、磁盘缺失检测）；冒烟扩到 33 项。

### v1.0.1 补充：已安装状态与磁盘一致性

`mod_overview()` 额外对已安装 mod 做**轻量磁盘检查**：一次查询全部 manifest 目标路径，用 `os.path.isfile` 统计缺失数（不做 sha256，几百个文件约几毫秒）。
有缺失时 state 从 `installed` 变为 `incomplete`，UI 显示「文件缺失（需修复）」与缺失数量；严格校验仍走「已安装」页的 `verify`（逐文件 sha256）。

### v1.0.2 补充：三分类快捷筛选

`mod_overview()` 每行额外返回 `bucket`：`installed`（已部署，含 incomplete）/ `downloaded`（有 done 文件但未安装）/ `not_installed`（其余）。前端模组页顶部渲染「全部 / 未安装 / 已下载 / 已安装」按钮并显示数量（数量随搜索/分类/成人开关变化，不含快捷筛选本身），点击即为一次过滤，可与状态下拉叠加。
`tests/smoke_live.py` 支持 `CPMGR_API_KEY` / `CPMGR_API_KEY_FILE` 环境变量指定 key。
回归：`tests/test_paths_migration.py` 扩到 12 例（含普通 Python 接管包缓存、目标已有数据不迁移）。

## 附录 K：v1.0.3 卸载失败重试 + 本地压缩包重装

- 卸载被占用（WinError 32，通常是游戏在运行）→ `deploy.uninstall` 中止，状态置 `uninstall_failed`，
  保留 manifest/备份；`Service.batch_mod_action("uninstall")` 现在会把 `uninstall_failed` 也纳入重试目标，
  返回 `partial` 并带上「先关闭游戏」提示；UI 行上出现「重试卸载」。
- 新增 `install_archive(install_id, path)`：`_analyze_archives()` 记录本次安装用到的所有本地压缩包；
  `Service.reinstall_mod()` 优先用这些路径，找不到则按 Nexus 文件名前缀 `"<mod_id>-"` 扫描下载目录，
  解压→识别→部署，不需要重新下载（免费账号也免了重新授权）。
- `mod_overview()` 新增 `reinstall_available` 与 `install.uninstall_failed`、state `uninstall_failed`；
  UI 对未安装且本地有包的行显示「重新安装」，对卸载失败的行显示「重试卸载」。
- 回归：`tests/test_reinstall.py` 6 例（记录路径、离线重装、前缀扫描兜底、无包报错、重试卸载、占用报 partial）。

## 附录 L：v1.0.4 多套变体选择安装

服装/refit 类 mod 常把同一目标按体型放多套（如 `PACK/BIG BREAST ONLY/...` 与
`PACK/BIG BREAST + BIG BOOTY/...` 下同名不同内容的 `.archive`），原先 planner 直接报
「部署计划里出现重复目标」。改动：

1. `planner.build()` 把重复目标分组；若多份源文件 **size+sha256 完全相同** → 自动去重并加 warning；
   否则抛 `PlanDuplicateError`，携带 `duplicates[{dst_rel, sources}]`。
2. `Service._analyze_archives(staging, variant=...)` 捕获该异常：
   - `_variant_candidates()` 从冲突源路径推断候选名（取第一个非文件名的差异段，如
     `BIG BREAST ONLY` / `BIG BREAST + BIG BOOTY`）；
   - 未指定 variant → 返回 `{needs_variant: True, variants: [...]}`（不创建 install）；
   - 指定 variant → `_exclude_variant_dirs()` 把其它变体目录移到同级 `excluded-mod-<id>/`
     （留在 staging 内会被 detect 再次扫到，所以必须在 staging 外），重新 detect/plan。
3. `batch_mod_action('install')` 返回 `status: needs_variant` 明细；新增
   `install_mod_variant(mod_id, variant)` + `POST /api/mods/install-variant`；
   `batch_analyze` 返回 `variant_needed`，下载队列预览也会给出选变体按钮。
4. `_variant_names(detected)`：按「合法顶层目录（archive/r6/bin/...）的父目录名」分组，若两个父目录**有重名文件且各还有独有文件** → 判定为变体（解决「重名文件内容相同、但独有文件不同」时会被静默混装的问题）。
5. UI：模组页安装 → 弹「勾选不要安装的变体」复选框（`skip_variants` 数组）；下载队列批量预览里提示名称并引导回模组页。

回归：`tests/test_variants.py` 5 例（同名不同内容必须跳过、混装检测、批量 needs_variant 后按跳过安装、非法跳过报错、相同文件自动去重）；`test_reinstall.py` 7 例（含本地压缩包重装时跳过变体）。

## 附录 M：v1.0.5 说明文档冲突

ACM 系列衣服 mod 常在游戏根目录放 `ACM.txt` / `Codes.txt`（物品代码说明），多个 mod 同名。
`planner.build()` 现在按以下规则处理：

1. 源文件与目标文件 **size + sha256 相同** → 跳过该文件，warning「目标已存在且内容相同，已跳过」；
2. 扩展名属于 `_DOC_EXTS`（txt/md/pdf/图片/url/log…）且是**游戏根目录**的文件 → 一律收纳到 `mod-docs/<mod名>/`（同名不同内容加 ` (2)` 后缀），warning「说明文档已收纳到：…」，不计入 `plan.conflicts`；子目录内的说明文档冲突则保留原文件、跳过新文件；
3. 其它（游戏资源）→ 保持原逻辑：记录 conflict、部署时备份覆盖、卸载还原。

一次性迁移：把已有的根目录说明文档按 manifest 归属移动到 `mod-docs/<mod名>/`，同步更新 `manifest.target_path` / `backup.target_path`（本机迁移了 33 个文件/12 个 mod 文件夹）。

回归：`tests/test_doc_conflict.py` 3 例（根目录文档收纳到 mod-docs、相同文件跳过且不写 manifest、游戏资源冲突仍提示）。
