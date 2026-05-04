from __future__ import annotations
import os
import sys
import ctypes
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183

# kernel32 med korrekt last-error
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.CreateMutexW.restype = wintypes.HANDLE


def acquire_mutex(name: str) -> tuple[int, bool]:
    """
    Returns: (handle_int, already_exists)
    handle_int hålls vid liv av processen.
    """
    h = kernel32.CreateMutexW(None, False, name)
    if not h:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateMutexW failed for {name}")
    err = ctypes.get_last_error()
    return int(h), (err == ERROR_ALREADY_EXISTS)
