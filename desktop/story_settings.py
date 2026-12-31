"""Optional Windows-user-scoped persistence for one desktop story connection.

Only encrypted bytes reach the filesystem. The key, full address and
selections travel together, outside the movable book and export roots.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import tempfile

from studio.story_provider import StoryError, parse_object, serialize


class _Blob(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _protect(data, *, read=False):
    """DPAPI user scope, no UI and no machine-wide flag."""
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = api.CryptUnprotectData if read else api.CryptProtectData
    ptr = ctypes.POINTER(_Blob)
    fn.argtypes = [ptr, ctypes.c_void_p, ptr, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ptr]
    fn.restype = ctypes.c_int
    release = ctypes.WinDLL("kernel32").LocalFree
    release.argtypes = [ctypes.c_void_p]
    release.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.addressof(buffer))
    result = _Blob()
    ui_forbidden = 1
    try:
        if not fn(ctypes.byref(source), None, None, None, None, ui_forbidden, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(result.data, result.length)
    finally:
        ctypes.memset(ctypes.addressof(buffer), 0, len(data))
        if result.data:
            ctypes.memset(result.data, 0, result.length)
            release(result.data)


class StorySettings:
    """No plaintext fallback, including during a write failure or upgrade."""
    LIMIT = 32768
    PREFIX = b"AIRead:connection:v1\0"

    def __init__(self, home):
        self.path = Path(home) / "story-connection.dat"

    def load(self):
        try:
            with self.path.open("rb") as fp:
                value = fp.read(self.LIMIT + 1)
            if not 0 < len(value) <= self.LIMIT:
                raise ValueError
            raw = _protect(value, read=True)
            if not raw.startswith(self.PREFIX):
                raise ValueError
            return parse_object(raw[len(self.PREFIX):].decode("utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise StoryError("Windows 无法读取记住的连接。请清除记录或重新保存。", 409) from None

    def save(self, data):
        tmp = None
        try:
            value = _protect(self.PREFIX + serialize(data).encode("utf-8"))
            if not 0 < len(value) <= self.LIMIT:
                raise ValueError
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".story-", delete=False) as fp:
                tmp = Path(fp.name)
                fp.write(value)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp, self.path)
        except (OSError, ValueError):
            raise StoryError("Windows 未能记住本次连接。请检查用户目录的写入权限，或只在本次使用。", 409) from None
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise StoryError("无法移除记住的连接。请检查用户目录的写入权限。", 409) from None


def local_settings(home):
    return StorySettings(home) if os.name == "nt" else None
