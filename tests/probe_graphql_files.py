"""探针：GraphQL modFiles 对下架 mod 的行为 + 字段完备性。"""
import json
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PROJ = r"C:\Users\Icefl\Documents\deepseek-harness\default-workspace\cp2077-mod-manager"
sys.path.insert(0, PROJ)
from core.nexus.client import NexusClient

KEY = open(r"C:\Users\Icefl\Documents\mod_api.txt", encoding="utf-8").read().strip()
c = NexusClient(KEY)

F = "fileId name category size sizeInBytes version date primary detectedFileExtension"
q = """query {
  good: modFiles(modId: 107, gameId: 3333) { %s }
  hidden: modFiles(modId: 1079, gameId: 3333) { %s }
  another: modFiles(modId: 790, gameId: 3333) { %s }
}""" % (F, F, F)
d = c.graphql(q)
print("errors:", json.dumps(d.get("errors"), ensure_ascii=False)[:300] if isinstance(d, dict) else "-")
print("good files:", len(d.get("good") or []))
print("hidden:", d.get("hidden"))
print("another files:", len(d.get("another") or []))
first = (d.get("good") or [None])[0]
print("样例:", json.dumps(first, ensure_ascii=False))

# 分类枚举
t = c.graphql('{ __type(name:"ModFileCategory"){ enumValues { name } } }')
print("category enum:", [e["name"] for e in t["__type"]["enumValues"]])
