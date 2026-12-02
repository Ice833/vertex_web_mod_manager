"""压缩包结构识别：判定 legacy / REDmod / 需手动指定。

规则顺序（命中即停）：
  R1 REDmod   ：info.json + archives/ 或 tweaks/
  R2 标准 legacy：顶层就是 archive/bin/r6/red4ext/...
  R3 多余外套 ：先剥离外层包装目录，再按 R2
  R4 散文件   ：按扩展名归位（尽量保留相对子目录）
  R5 无法判定 ：manual，交给界面手动模式
"""
import json
import os
from dataclasses import dataclass, field

from core.install import rules

# 说明文档类文件不参与"结构占比"判定（否则 README 一多就判错）
DOC_EXTS = {".md", ".txt", ".rtf", ".pdf", ".jpg", ".jpeg", ".png", ".gif",
            ".webp", ".url", ".html", ".htm", ".doc", ".docx", ".nfo"}


@dataclass
class Detected:
    kind: str                     # legacy | redmod | manual
    strip: int                    # 需要剥离的目录层数
    evidence: str                 # 判定依据（界面会展示）
    mapping: list = field(default_factory=list)   # [{"src": rel, "dst": game-relative}]
    unresolved: list = field(default_factory=list)
    redmod_name: str = ""

    def to_dict(self):
        return {"kind": self.kind, "strip": self.strip, "evidence": self.evidence,
                "mapping": self.mapping, "unresolved": self.unresolved,
                "redmod_name": self.redmod_name}


def list_files(staging: str) -> list:
    """返回 [(相对路径 posix, 绝对路径)]，过滤系统垃圾文件。"""
    out = []
    for base, dirs, names in os.walk(staging):
        dirs[:] = [d for d in dirs if not rules.is_ignored_part(d)]
        for name in names:
            if rules.is_ignored_part(name):
                continue
            full = os.path.join(base, name)
            rel = os.path.relpath(full, staging).replace(os.sep, "/")
            out.append((rel, full))
    out.sort(key=lambda x: x[0].lower())
    return out


def _normalize_dst(dst: str) -> str:
    parts = [p for p in dst.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return ""
    return "/".join(parts)


def _read_info_name(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        name = str(data.get("name") or "").strip()
        return name if name and name not in (".", "..") else ""
    except (OSError, ValueError):
        return ""


def _is_doc(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in DOC_EXTS


def detect(staging: str) -> Detected:
    files = list_files(staging)
    if not files:
        return Detected("manual", 0, "压缩包内没有任何文件", [], [])

    rels = [rel for rel, _ in files]

    # R1: REDmod
    for depth in (0, 1):
        for rel, full in files:
            parts = rel.split("/")
            if len(parts) != depth + 1 or parts[-1].lower() != "info.json":
                continue
            prefix = "/".join(parts[:-1])
            sub = (prefix + "/") if prefix else ""
            has_archives = any(r.startswith(sub + "archives/") for r in rels)
            has_tweaks = any(r.startswith(sub + "tweaks/") for r in rels)
            if not (has_archives or has_tweaks):
                continue
            if depth == 1:
                name = parts[0]
            else:
                # info.json 在压缩包根：优先用 info.json 里的 name，别用 staging 目录名
                name = _read_info_name(full) or os.path.basename(
                    os.path.normpath(staging))
            mapping = []
            for r in rels:
                inner = r[len(sub):] if sub and r.startswith(sub) else r
                dst = _normalize_dst(f"mods/{name}/{inner}")
                if dst:
                    mapping.append({"src": r, "dst": dst})
            evidence = (f"检测到 info.json + {'archives/' if has_archives else 'tweaks/'}"
                        f" → REDmod 格式")
            return Detected("redmod", depth + 1, evidence, mapping, [], name)

    # R2 / R3: legacy（找最短的合法根，说明文档不参与占比）
    structural = [r for r in rels if not _is_doc(r)] or rels
    max_depth = max(len(r.split("/")) for r in rels)
    best = None
    for depth in range(0, min(5, max_depth)):
        hits = sum(1 for r in structural
                   if len(r.split("/")) > depth and r.split("/")[depth] in rules.GAME_DIRS)
        if hits and hits / len(structural) >= 0.6:
            best = depth
            break
    if best is not None:
        mapping = []
        for r in rels:
            parts = r.split("/")
            dst = _normalize_dst("/".join(parts[best:]))
            if dst:
                mapping.append({"src": r, "dst": dst})
        if mapping:
            if best == 0:
                evidence = "顶层目录为 archive/bin/r6/red4ext → 标准 legacy 格式"
            else:
                evidence = f"剥离了 {best} 层多余目录后符合游戏目录结构 → legacy 格式"
            return Detected("legacy", best, evidence, mapping, [])

    # R4: 散文件按扩展名（保留相对子目录，避免把 lib/util.lua 拍平）
    mapping, unresolved = [], []
    for r in rels:
        ext = os.path.splitext(r)[1].lower()
        target = rules.EXT_TARGETS.get(ext)
        if not target:
            if _is_doc(r):
                continue          # readme / 预览图直接忽略
            unresolved.append(r)
            continue
        base = os.path.basename(r)
        parts = r.split("/")
        if ext in (".lua", ".dll"):
            if len(parts) > 1:
                dst = f"{target}/{r}"          # 保留 "MyMod/lib/util.lua"
            else:
                dst = f"{target}/{os.path.splitext(base)[0]}/{base}"
        else:
            dst = f"{target}/{base}"
        dst = _normalize_dst(dst)
        if dst:
            mapping.append({"src": r, "dst": dst})
        else:
            unresolved.append(r)

    if mapping and not unresolved:
        return Detected("legacy", 0, "散文件按扩展名自动归位 → legacy 格式",
                        mapping, [])
    if mapping:
        return Detected("manual", 0,
                        f"部分文件无法自动判定（{len(unresolved)} 个），需手动指定",
                        mapping, unresolved)
    return Detected("manual", 0, "无法自动识别结构，需手动指定每个文件的安装位置",
                    [], unresolved)
