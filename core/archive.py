"""解压：zip 用标准库（带路径穿越防护），7z/rar 调用系统 7-Zip。

7-Zip 的健壮性处理：
- 解压前把压缩包复制到 staging/_7z 下的**简短 ASCII 临时路径**再解压，
  规避长路径 / 空格 / 特殊字符 / 编码导致的 "系统找不到指定的路径"；
- 解压前再次确认文件存在且非空，失败时给出可读诊断（源路径、是否存在、大小）。
"""
import os
import shutil
import subprocess
import uuid
import zipfile

from core import logging_setup, paths

log = logging_setup.get("archive")

SEVENZIP_CANDIDATES = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
    r"C:\Program Files\7-Zip\7za.exe",
    r"C:\Program Files (x86)\7-Zip\7za.exe",
]


class ArchiveError(Exception):
    pass


def find_7zip() -> str:
    for path in SEVENZIP_CANDIDATES:
        if os.path.isfile(path):
            return path
    for name in ("7z.exe", "7za.exe", "7zz.exe"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _looks_like_zip(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"PK\x03\x04"
    except OSError:
        return False


def _checked_target(dest_abs: str, name: str) -> str:
    """把压缩包内条目解析成目标绝对路径，任何越界都抛 ArchiveError。"""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        raise ArchiveError("压缩包内含有空路径条目")
    for part in parts:
        # 拒绝 ".."；拒绝任何含冒号的段（C:.. 之类会被 Windows 当成相对盘符路径）
        if part == ".." or ":" in part:
            raise ArchiveError(f"压缩包内含有越界路径，已中止：{name}")
    target = os.path.realpath(os.path.join(dest_abs, *parts))
    if os.path.commonpath([dest_abs, target]) != dest_abs:
        raise ArchiveError(f"压缩包内含有越界路径，已中止：{name}")
    return target


def _extract_zip(archive: str, dest: str) -> int:
    dest_abs = os.path.realpath(dest)
    os.makedirs(dest_abs, exist_ok=True)
    count = 0
    try:
        zf_handle = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as e:
        raise ArchiveError(f"压缩包损坏或不是有效的 zip：{e}") from None
    with zf_handle as zf:
        bad = zf.testzip()
        if bad:
            raise ArchiveError(f"压缩包损坏（CRC 校验失败）：{bad}")
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if not name.strip("/"):
                continue
            target = _checked_target(dest_abs, name)
            if name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            # 跳过符号链接条目
            if (member.external_attr >> 16) & 0o170000 == 0o120000:
                log.warning("跳过符号链接：%s", name)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def _archive_diag(archive: str) -> str:
    exists = os.path.isfile(archive)
    size = os.path.getsize(archive) if exists else -1
    return f"源文件 {archive}（存在={exists}，大小={size} 字节）"


def _extract_7z(archive: str, dest: str) -> int:
    seven = find_7zip()
    if not seven:
        raise ArchiveError(
            "这个压缩包是 7z/rar 格式，需要安装 7-Zip 才能解压。"
            "请安装 7-Zip（https://www.7-zip.org/）后重试，或手动解压后拖入管理器。")
    if not os.path.isfile(archive):
        raise ArchiveError(
            f"解压前压缩包已不存在：{archive}\n"
            "可能被杀毒软件隔离、磁盘清理或手动删除，请在下载队列里点「重试」重新下载。")
    if os.path.getsize(archive) <= 0:
        raise ArchiveError(f"压缩包是空文件（0 字节），请重新下载：{archive}")

    dest_abs = os.path.realpath(dest)
    os.makedirs(dest_abs, exist_ok=True)

    # 复制到简短 ASCII 临时路径再解压，避免 7z 因路径字符/长度报 "找不到路径"
    work_dir = os.path.join(paths.staging_dir(), "_7z")
    os.makedirs(work_dir, exist_ok=True)
    temp_copy = os.path.join(work_dir, f"a{uuid.uuid4().hex[:10]}.7z")
    source = archive
    try:
        shutil.copy2(archive, temp_copy)
        source = temp_copy
    except OSError as e:
        log.warning("复制压缩包到临时路径失败（%s），改为就地解压：%s", e, archive)
        source = archive

    try:
        proc = subprocess.run(
            [seven, "x", "-y", "-bd", f"-o{dest_abs}", source],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
    finally:
        if source != archive:
            try:
                os.remove(source)
            except OSError:
                pass

    if proc.returncode not in (0, 1):
        tail = proc.stdout.decode("utf-8", "replace").strip()[-800:]
        raise ArchiveError(
            f"7-Zip 解压失败（退出码 {proc.returncode}）。\n"
            f"{tail}\n诊断：{_archive_diag(archive)}；"
            f"临时副本存在={os.path.isfile(source)}")
    if proc.returncode == 1:
        log.warning("7-Zip 报告警告（退出码 1），已按成功处理：%s", archive)
    return sum(len(names) for _, _, names in os.walk(dest_abs))


def _verify_no_escape(dest_abs: str) -> None:
    """7z 解压后兜底检查：不允许有文件落在目标目录之外（符号链接等）。"""
    root = os.path.realpath(dest_abs)
    for base, dirs, names in os.walk(root):
        for name in names:
            full = os.path.realpath(os.path.join(base, name))
            if os.path.commonpath([root, full]) != root:
                raise ArchiveError(f"解压后发现越界文件，已中止：{full}")


def extract(archive: str, dest: str) -> int:
    if not archive:
        raise ArchiveError("没有指定压缩包路径")
    if not os.path.isfile(archive):
        raise ArchiveError(
            f"压缩包不存在或已被删除：{archive}\n"
            "可能被杀毒软件隔离或文件被清理，请在下载队列里点「重试」重新下载。")
    if os.path.getsize(archive) <= 0:
        raise ArchiveError(f"压缩包是空文件（0 字节），请重新下载：{archive}")
    if _looks_like_zip(archive):
        return _extract_zip(archive, dest)
    count = _extract_7z(archive, dest)
    _verify_no_escape(dest)
    return count
