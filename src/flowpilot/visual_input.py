"""One guarded Win32 pointer batch over the physical virtual desktop."""

import ctypes
from ctypes import wintypes

from .capture import WindowTarget
from .models import AutomationError, StaleBinding


def absolute_point(point, desktop):
    x, y = point
    left, top, width, height = desktop
    if (width <= 1 or height <= 1 or not left <= x < left + width or not top <= y < top + height):
        raise AutomationError("Pointer target is outside the current virtual desktop.")
    return round((x - left) * 65535 / (width - 1)), round((y - top) * 65535 / (height - 1))


class Win32Pointer:
    def activity_token(self):
        class LastInput(ctypes.Structure):
            _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

        value = LastInput(ctypes.sizeof(LastInput), 0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(value)):
            raise AutomationError("Cannot establish an input activity lease.")
        return int(value.tick)

    def inspect(self, target, point):
        import win32api
        import win32gui

        from .native import NativeDesktop

        fresh = WindowTarget.bind(target.hwnd)
        if (fresh.pid != target.pid or fresh.process_created != target.process_created
            or fresh.rect != target.source_rect or fresh.title != target.title
            or win32gui.GetForegroundWindow() != target.hwnd):
            raise StaleBinding("Visual target identity, geometry or foreground changed.")
        guard = object.__new__(NativeDesktop)
        guard.gui = win32gui
        guard.ensure_safe(target.hwnd)
        if any(win32api.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 4, 0x10, 0x11, 0x12, 0x5B, 0x5C)):
            raise StaleBinding("A user input or modifier is held; visual dispatch is suspended.")
        hit = win32gui.WindowFromPoint(point)
        root = win32gui.GetAncestor(hit, 2) if hit else 0
        return root, bool(hit and win32gui.IsWindowEnabled(hit) and win32gui.IsWindowEnabled(target.hwnd))

    def click(self, point, operation, guard):
        import win32api

        class Mouse(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class Keyboard(ctypes.Structure):
            _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class Hardware(ctypes.Structure):
            _fields_ = [("message", wintypes.DWORD), ("low", wintypes.WORD), ("high", wintypes.WORD)]

        class Data(ctypes.Union):
            _fields_ = [("mouse", Mouse), ("keyboard", Keyboard), ("hardware", Hardware)]

        class Input(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("data", Data)]

        if operation not in ("click", "double_click", "right_click"):
            raise AutomationError("Unsupported visual pointer operation.")
        desktop = tuple(win32api.GetSystemMetrics(index) for index in (76, 77, 78, 79))
        x, y = absolute_point(point, desktop)
        flags = [0x8000 | 0x4000 | 0x0001]  # ABSOLUTE | VIRTUALDESK | MOVE.
        down, up = (0x0008, 0x0010) if operation == "right_click" else (0x0002, 0x0004)
        flags.extend([down, up] * (2 if operation == "double_click" else 1))
        batch = (Input * len(flags))(*(Input(0, Data(mouse=Mouse(x, y, 0, flag, 0, 0))) for flag in flags))
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        user.SendInput.restype = wintypes.UINT
        guard()  # No blocking inference or retry between this check and the batch.
        count = user.SendInput(len(batch), batch, ctypes.sizeof(Input))
        return count == len(batch)  # A partial batch is uncertain and is never replayed.
