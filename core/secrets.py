"""Windows DPAPI 加解密（当前用户作用域），用于保存 Nexus API key。

只依赖 ctypes，不需要 pywin32。加密结果用 base64 存进 SQLite。
"""
import base64
import ctypes
from ctypes import wintypes

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


_kernel32 = ctypes.windll.kernel32
_crypt32 = ctypes.windll.crypt32


def _blob_for(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def protect(data: bytes) -> bytes:
    if not data:
        return b""
    inb, _keep = _blob_for(data)
    out = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(inb), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def unprotect(data: bytes) -> bytes:
    if not data:
        return b""
    inb, _keep = _blob_for(data)
    out = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(inb), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def encrypt_text(text: str) -> str:
    if not text:
        return ""
    return base64.b64encode(protect(text.encode("utf-8"))).decode("ascii")


def decrypt_text(token: str) -> str:
    if not token:
        return ""
    try:
        return unprotect(base64.b64decode(token)).decode("utf-8")
    except Exception:
        return ""


def mask(text: str) -> str:
    """日志/界面里展示用的脱敏形式。"""
    if not text:
        return ""
    if len(text) <= 12:
        return "*" * len(text)
    return text[:6] + "*" * 8 + text[-4:]
