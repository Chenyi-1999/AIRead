"""Embed UTF-8 ACP into the unsigned upstream qwen-tts Windows executable.

qwen-tts f1a6924 omits utf8_init in main. Its utf8_fopen and prompt builder
require UTF-8 argv. The OS manifest repairs the boundary without code patches.
Requires Windows 10 1903+; retains the upstream asInvoker privilege invariant.
"""
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys


def patch(executable, manifest):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
    kernel.BeginUpdateResourceW.restype = wintypes.HANDLE
    kernel.UpdateResourceW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      wintypes.WORD, ctypes.c_void_p, wintypes.DWORD]
    kernel.UpdateResourceW.restype = wintypes.BOOL
    kernel.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
    kernel.EndUpdateResourceW.restype = wintypes.BOOL
    data = Path(manifest).read_bytes()
    handle = kernel.BeginUpdateResourceW(str(Path(executable).resolve()), False)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.UpdateResourceW(handle, 24, 1, 1033, data, len(data)):
        error = ctypes.get_last_error()
        kernel.EndUpdateResourceW(handle, True)
        raise ctypes.WinError(error)
    if not kernel.EndUpdateResourceW(handle, False):
        raise ctypes.WinError(ctypes.get_last_error())


if __name__ == "__main__":
    patch(sys.argv[1], Path(__file__).with_name("qwen-utf8.manifest"))
