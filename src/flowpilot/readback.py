"""Bounded direct readback for classic Windows controls, including other processes."""

import ctypes
import os
from ctypes import wintypes


def win32_text(hwnd, limit=200000):
    if os.name != "nt" or not hwnd:
        return None
    api = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
    api.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    api.restype = wintypes.LPARAM
    length = ctypes.c_size_t()
    if not api(hwnd, 0x000E, 0, 0, 0x2, 1000, ctypes.byref(length)) or length.value > limit:
        return None
    buffer = ctypes.create_unicode_buffer(length.value + 1)
    copied = ctypes.c_size_t()
    if not api(hwnd, 0x000D, len(buffer), ctypes.addressof(buffer), 0x2, 1000, ctypes.byref(copied)):
        return None
    return buffer.value
