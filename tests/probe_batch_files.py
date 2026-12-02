"""可行性探针 v3：量化对比 + modFiles 分类取值。"""
import sys
import time
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PROJ = r"C:\Users\Icefl\Documents\deepseek-harness\default-workspace\cp2077-mod-manager"
sys.path.insert(0, PROJ)

from core.nexus.client import NexusClient, NexusError

KEY = open(r"C:\Users\Icefl\Documents\mod_api.txt", encoding="utf-8").read().strip()
c = NexusClient(KEY)
ids = [t["mod_id"] for t in c.tracked_mods()
       if t.get("domain_name") == "cyberpunk2077"]
hidden = {1079, 4535, 4649, 8938, 9118}
valid = [i for i in ids if i not in hidden]
print(f"total={len(ids)} valid={len(valid)} hidden={len(ids)-len(valid)}")

print("\n=== REST 串行（10 个有效 mod）===")
t0 = time.time()
for mid in valid[:10]:
    c.mod_files(mid)
dt = time.time() - t0
print(f"{dt:.1f}s → 单个平均 {dt/10:.2f}s；推算 {len(valid)} 个需 {dt/10*len(valid):.0f}s")

print("\n=== GraphQL 别名批量（40/请求，全部有效 mod）===")
FIELDS = "fileId name category size sizeInBytes version date primary"
t0 = time.time()
got = {}
for start in range(0, len(valid), 40):
    chunk = valid[start:start + 40]
    parts = [f'm{i}: modFiles(modId: {mid}, gameId: 3333) {{ {FIELDS} }}'
             for i, mid in enumerate(chunk)]
    data = c.graphql("query {\n" + "\n".join(parts) + "\n}")
    for i, mid in enumerate(chunk):
        files = data.get(f"m{i}")
        if files:
            got[mid] = files
dt = time.time() - t0
print(f"{len(valid)} 个 mod 共 {(len(valid)+39)//40} 次请求，耗时 {dt:.1f}s；拿到 {len(got)} 个")

cats = Counter(f.get("category") for files in got.values() for f in files)
print("文件分类分布:", dict(cats))
main_examples = []
for mid in valid[:5]:
    files = got.get(mid) or []
    best = next((f for f in files if f.get("primary") == 1), None) or \
           next((f for f in files if f.get("category") == "MAIN"), None) or files[0]
    main_examples.append((mid, best.get("fileId"), best.get("category"),
                          best.get("name"), best.get("sizeInBytes")))
print("主文件选取示例:", main_examples)

print("\n=== 单个文件 REST vs GraphQL 对比 ===")
print(f"REST 单个平均约 {dt/len(valid):.3f}s（GraphQL 摊薄） vs {0.0:.1f}")
