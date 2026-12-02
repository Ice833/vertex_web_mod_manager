"""部署计划：识别结果 → 目标绝对路径，并检测路径安全与文件冲突。"""
import hashlib
import os
from dataclasses import dataclass, field


class PlanError(ValueError):
    """部署计划不合法（也作为 ValueError 返回给前端）。"""


class PlanDuplicateError(PlanError):
    """同一个目标文件对应多份内容不同的源文件（通常是多套体型/风格变体）。"""

    def __init__(self, message: str, duplicates: list):
        super().__init__(message)
        self.duplicates = duplicates


@dataclass
class Plan:
    items: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    total_bytes: int = 0
    files: int = 0

    def to_dict(self) -> dict:
        return {
            "files": self.files,
            "total_bytes": self.total_bytes,
            "conflicts": self.conflicts,
            "warnings": self.warnings,
            "items": [{"dst_rel": i["dst_rel"], "size": i["size"],
                       "conflict": i["conflict"], "owner": i["owner"]}
                      for i in self.items],
        }


def _normalize(rel: str) -> str:
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return ""
    if any(p == ".." or ":" in p for p in parts):
        return ""
    return "/".join(parts)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_dirs(dst_rel: str) -> str:
    return dst_rel.rsplit("/", 1)[0] if "/" in dst_rel else ""


_DOC_EXTS = {".txt", ".md", ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".url",
             ".rtf", ".doc", ".docx", ".log"}


def _is_doc(dst_rel: str) -> bool:
    return os.path.splitext(dst_rel)[1].lower() in _DOC_EXTS


def _sanitize_folder(name: str) -> str:
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in bad else ch for ch in str(name or ""))
    cleaned = cleaned.strip(" .")
    return cleaned[:60] or "mod"


def _same_content(first: str, second: str, size: int) -> bool:
    try:
        if os.path.getsize(second) != size:
            return False
        return _sha256(first) == _sha256(second)
    except OSError:
        return False


def _plan_doc_target(game_root: str, folder_name: str, src: str, size: int,
                     dst_rel: str):
    """根目录说明文档 → mod-docs/<mod名>/<原名>；返回 (rel, abs, skip_warning)。"""
    folder = f"mod-docs/{_sanitize_folder(folder_name)}"
    base, ext = os.path.splitext(os.path.basename(dst_rel))
    rel = f"{folder}/{os.path.basename(dst_rel)}"
    abs_path = os.path.abspath(os.path.join(game_root, *rel.split("/")))
    index = 2
    while os.path.isfile(abs_path):
        if _same_content(src, abs_path, size):
            return rel, abs_path, f"说明文档已存在相同内容，已跳过：{rel}"
        rel = f"{folder}/{base} ({index}){ext}"
        abs_path = os.path.abspath(os.path.join(game_root, *rel.split("/")))
        index += 1
    return rel, abs_path, ""


def build(staging: str, detected, game_path: str, db=None,
          doc_folder: str = "") -> Plan:
    if not game_path:
        raise PlanError("还没有设置游戏目录")
    game_root = os.path.abspath(game_path)
    if not os.path.isdir(game_root):
        raise PlanError(f"游戏目录不存在：{game_root}")

    plan = Plan()
    groups = {}
    for item in detected.mapping:
        dst_rel = _normalize(item.get("dst"))
        if not dst_rel:
            raise PlanError(f"非法的目标路径：{item.get('dst')!r}")
        key = dst_rel.lower()
        src_rel = item["src"]
        if key in groups:
            # 同一目标出现多份来源：先记下，稍后判断是"完全相同"还是"变体冲突"
            groups[key]["sources"].append(src_rel)
            continue

        dst_abs = os.path.abspath(os.path.join(game_root, *dst_rel.split("/")))
        if not (dst_abs == game_root or dst_abs.startswith(game_root + os.sep)):
            raise PlanError(f"目标路径越出游戏目录：{dst_rel}")

        src = os.path.join(staging, *src_rel.split("/"))
        if not os.path.isfile(src):
            plan.warnings.append(f"源文件不存在，已跳过：{src_rel}")
            continue

        size = os.path.getsize(src)
        # 游戏根目录的说明文档（物品代码等）统一收纳到 mod-docs/<mod名>/，
        # 避免多个 mod 的 ACM.txt / Codes.txt 互相覆盖。
        if doc_folder and _is_doc(dst_rel) and "/" not in dst_rel:
            new_rel, new_abs, skip_warning = _plan_doc_target(
                game_root, doc_folder, src, size, dst_rel)
            if skip_warning:
                plan.warnings.append(skip_warning)
                continue
            plan.warnings.append(f"说明文档已收纳到：{new_rel}")
            dst_rel, dst_abs = new_rel, new_abs
        if os.path.isfile(dst_abs):
            if _same_content(src, dst_abs, size):
                plan.warnings.append(f"目标已存在且内容相同，已跳过：{dst_rel}")
                continue
            if _is_doc(dst_rel):
                plan.warnings.append(
                    f"说明文档冲突，已保留原文件并跳过新文件：{dst_rel}")
                continue
        conflict, owner = None, None
        if os.path.isfile(dst_abs):
            try:
                owner = db.manifest_owner(dst_abs) if db else None
            except Exception:
                owner = None
            conflict = "mod" if owner else "game"
            plan.conflicts.append({"dst_rel": dst_rel, "kind": conflict,
                                   "owner_install": owner})
        entry = {"src": src, "dst_rel": dst_rel, "dst_abs": dst_abs,
                 "size": size, "conflict": conflict, "owner": owner,
                 "sources": [src_rel]}
        groups[key] = entry
        plan.items.append(entry)
        plan.total_bytes += size

    duplicates = []
    for key, group in groups.items():
        if len(group["sources"]) < 2:
            continue
        paths = [os.path.join(staging, *s.split("/")) for s in group["sources"]]
        paths = [p for p in paths if os.path.isfile(p)]
        if len(paths) >= 2:
            same_size = len({os.path.getsize(p) for p in paths}) == 1
            if same_size and len({_sha256(p) for p in paths}) == 1:
                plan.warnings.append(
                    f"重复目标 {group['dst_rel']} 有 {len(group['sources'])} 份完全相同的文件，"
                    f"已自动去重")
                continue
        duplicates.append({"dst_rel": group["dst_rel"],
                           "sources": group["sources"]})
    if duplicates:
        raise PlanDuplicateError(
            f"部署计划里出现重复目标：{duplicates[0]['dst_rel']}（共 {len(duplicates)} 处冲突；"
            "压缩包内可能包含多套变体，请选择要安装的变体）", duplicates)

    if not plan.items:
        raise PlanError("没有可部署的文件：压缩包里只有说明文档或无法识别的内容，"
                        "请检查压缩包结构或手动指定安装位置")
    plan.files = len(plan.items)
    return plan
