"""Native Windows keyboard and mouse input via Win32 SendInput (zero PyAutoGUI dependency)."""

from __future__ import annotations

import ctypes
import os
import time
from collections.abc import Sequence
from ctypes import wintypes

from .models import AutomationError

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_SWAPBUTTON = 23
WHEEL_DELTA = 120

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12

VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": VK_SHIFT,
    "shiftleft": 0xA0,
    "shiftright": 0xA1,
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "ctrlleft": 0xA2,
    "ctrlright": 0xA3,
    "alt": VK_MENU,
    "altleft": 0xA4,
    "altright": 0xA5,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    " ": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "winleft": 0x5B,
    "windows": 0x5B,
    "winright": 0x5C,
    "apps": 0x5D,
    "add": 0x6B,
    "subtract": 0x6D,
    "plus": 0xBB,
    "equal": 0xBB,
    "equals": 0xBB,
    "minus": 0xBD,
    **{chr(code): code for code in range(ord("0"), ord("9") + 1)},
    **{chr(code).lower(): code for code in range(ord("A"), ord("Z") + 1)},
    **{f"f{index}": 0x6F + index for index in range(1, 25)},
}

EXTENDED_VKS: frozenset[int] = frozenset({
    0x21,  # pageup
    0x22,  # pagedown
    0x23,  # end
    0x24,  # home
    0x25,  # left
    0x26,  # up
    0x27,  # right
    0x28,  # down
    0x2C,  # printscreen
    0x2D,  # insert
    0x2E,  # delete
    0x5B,  # lwin
    0x5C,  # rwin
    0x5D,  # apps
    0xA3,  # rctrl
    0xA5,  # ralt
})


class FailSafeError(AutomationError):
    """Raised when the cursor reaches the top-left (0, 0) emergency failsafe corner."""


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [
        ("mi", _MouseInput),
        ("ki", _KeybdInput),
        ("hi", _HardwareInput),
    ]


class _Input(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _InputUnion),
    ]


class _Win32Driver:
    """Thin Win32 user32 wrapper isolating ctypes calls for clean unit testing."""

    def __init__(self):
        if os.name != "nt":
            raise AutomationError("Native Win32 input requires Windows.")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
        self._user32.SendInput.restype = wintypes.UINT
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        self._user32.GetCursorPos.restype = wintypes.BOOL
        self._user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self._user32.SetCursorPos.restype = wintypes.BOOL
        self._user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self._user32.GetSystemMetrics.restype = ctypes.c_int
        self._user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self._user32.MapVirtualKeyW.restype = wintypes.UINT
        self._user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
        self._user32.VkKeyScanW.restype = ctypes.c_short

    def screen_size(self) -> tuple[int, int]:
        return (
            int(self._user32.GetSystemMetrics(SM_CXSCREEN)),
            int(self._user32.GetSystemMetrics(SM_CYSCREEN)),
        )

    def buttons_swapped(self) -> bool:
        return bool(self._user32.GetSystemMetrics(SM_SWAPBUTTON))

    def cursor_pos(self) -> tuple[int, int]:
        point = wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            raise AutomationError("Could not read current Windows cursor position.")
        return int(point.x), int(point.y)

    def set_cursor_pos(self, x: int, y: int) -> None:
        self._user32.SetCursorPos(int(x), int(y))

    def vk_key_scan(self, char: str) -> int:
        return int(self._user32.VkKeyScanW(char))

    def send_mouse(self, flags: int, data: int = 0) -> None:
        event = _Input(
            type=INPUT_MOUSE,
            union=_InputUnion(mi=_MouseInput(0, 0, data & 0xFFFFFFFF, flags, 0, 0)),
        )
        sent = self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input))
        if sent != 1:
            raise AutomationError("Windows rejected mouse input dispatch.")

    def send_key(self, vk: int, *, key_up: bool = False, extended: bool = False) -> None:
        scan = int(self._user32.MapVirtualKeyW(vk, 0)) & 0xFFFF
        flags = (KEYEVENTF_EXTENDEDKEY if extended else 0) | (KEYEVENTF_KEYUP if key_up else 0)
        event = _Input(
            type=INPUT_KEYBOARD,
            union=_InputUnion(ki=_KeybdInput(vk, scan, flags, 0, 0)),
        )
        sent = self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input))
        if sent != 1:
            raise AutomationError("Windows rejected keyboard input dispatch.")

    def send_unicode(self, code_unit: int, *, key_up: bool = False) -> None:
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
        event = _Input(
            type=INPUT_KEYBOARD,
            union=_InputUnion(ki=_KeybdInput(0, code_unit & 0xFFFF, flags, 0, 0)),
        )
        sent = self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input))
        if sent != 1:
            raise AutomationError("Windows rejected Unicode keyboard input dispatch.")


def _normalize_xy(x, y=None) -> tuple[int, int]:
    if y is None and isinstance(x, Sequence) and not isinstance(x, (str, bytes)) and len(x) == 2:
        x, y = x[0], x[1]
    if x is None or y is None:
        raise AutomationError("Both x and y coordinates are required.")
    return int(round(x)), int(round(y))


class Win32Input:
    """Drop-in native Windows input controller compatible with FlowPilot's input contract."""

    def __init__(self, *, failsafe: bool = True, pause: float = 0.08, driver=None, sleep=time.sleep):
        self.FAILSAFE = bool(failsafe)
        self.PAUSE = float(pause)
        self._driver = driver if driver is not None else _Win32Driver()
        self._sleep = sleep

    def _check_failsafe(self) -> None:
        if self.FAILSAFE and self._driver.cursor_pos() == (0, 0):
            raise FailSafeError(
                "Input failsafe triggered because the mouse cursor is at the top-left corner (0, 0)."
            )

    def _pause(self) -> None:
        if self.PAUSE > 0:
            self._sleep(self.PAUSE)

    def _resolve_key(self, key: str) -> tuple[int, bool, tuple[int, ...]]:
        if not isinstance(key, str) or not key:
            raise AutomationError(f"Unsupported keyboard key: {key!r}.")
        lowered = key.lower() if len(key) > 1 else key
        if lowered in VK_MAP:
            vk = VK_MAP[lowered]
            return vk, vk in EXTENDED_VKS, ()
        if len(key) == 1:
            scanned = self._driver.vk_key_scan(key)
            if scanned != -1:
                vk = scanned & 0xFF
                shift_state = (scanned >> 8) & 0xFF
                mods = []
                if shift_state & 1:
                    mods.append(VK_SHIFT)
                if shift_state & 2:
                    mods.append(VK_CONTROL)
                if shift_state & 4:
                    mods.append(VK_MENU)
                return vk, vk in EXTENDED_VKS, tuple(mods)
        raise AutomationError(f"Unsupported keyboard key: {key!r}.")

    def _normalize_button(self, button: str) -> tuple[int, int]:
        name = str(button).strip().lower()
        if name == "primary":
            name = "right" if self._driver.buttons_swapped() else "left"
        elif name == "secondary":
            name = "left" if self._driver.buttons_swapped() else "right"
        if name == "left":
            return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        if name == "right":
            return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        if name == "middle":
            return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        raise AutomationError(f"Unsupported mouse button: {button!r}.")

    def onScreen(self, x, y=None) -> bool:
        px, py = _normalize_xy(x, y)
        width, height = self._driver.screen_size()
        return 0 <= px < width and 0 <= py < height

    def position(self) -> tuple[int, int]:
        return self._driver.cursor_pos()

    def moveTo(self, x, y=None, duration: float = 0.0, _pause: bool = True) -> None:
        self._check_failsafe()
        tx, ty = _normalize_xy(x, y)
        duration = max(0.0, float(duration))
        if duration > 0:
            sx, sy = self._driver.cursor_pos()
            steps = max(1, min(60, int(round(duration / 0.01))))
            step_delay = duration / steps
            for step in range(1, steps + 1):
                self._check_failsafe()
                ratio = step / steps
                self._driver.set_cursor_pos(
                    int(round(sx + (tx - sx) * ratio)),
                    int(round(sy + (ty - sy) * ratio)),
                )
                if step < steps:
                    self._sleep(step_delay)
        else:
            self._driver.set_cursor_pos(tx, ty)
        if _pause:
            self._pause()

    def click(
        self,
        x=None,
        y=None,
        clicks: int = 1,
        interval: float = 0.0,
        button: str = "left",
        duration: float = 0.0,
        _pause: bool = True,
    ) -> None:
        self._check_failsafe()
        down_flag, up_flag = self._normalize_button(button)
        if x is not None or y is not None:
            self.moveTo(x, y, duration=duration, _pause=False)
        count = max(0, int(clicks))
        delay = max(0.0, float(interval))
        for index in range(count):
            self._check_failsafe()
            self._driver.send_mouse(down_flag)
            self._driver.send_mouse(up_flag)
            if delay > 0 and index + 1 < count:
                self._sleep(delay)
        if _pause:
            self._pause()

    def scroll(self, clicks: int, x=None, y=None, _pause: bool = True) -> None:
        self._check_failsafe()
        if x is not None or y is not None:
            self.moveTo(x, y, duration=0.0, _pause=False)
        amount = int(clicks)
        if amount != 0:
            delta = amount * WHEEL_DELTA if abs(amount) < 60 else amount
            self._driver.send_mouse(MOUSEEVENTF_WHEEL, delta)
        if _pause:
            self._pause()

    def press(self, key: str, presses: int = 1, interval: float = 0.0, _pause: bool = True) -> None:
        self._check_failsafe()
        vk, extended, mods = self._resolve_key(key)
        count = max(0, int(presses))
        delay = max(0.0, float(interval))
        for index in range(count):
            self._check_failsafe()
            held: list[tuple[int, bool]] = []
            try:
                for mod in mods:
                    self._driver.send_key(mod, key_up=False, extended=mod in EXTENDED_VKS)
                    held.append((mod, mod in EXTENDED_VKS))
                self._driver.send_key(vk, key_up=False, extended=extended)
                held.append((vk, extended))
            finally:
                for rel_vk, rel_ext in reversed(held):
                    self._driver.send_key(rel_vk, key_up=True, extended=rel_ext)
            if delay > 0 and index + 1 < count:
                self._sleep(delay)
        if _pause:
            self._pause()

    def hotkey(self, *keys, interval: float = 0.0, _pause: bool = True) -> None:
        self._check_failsafe()
        if len(keys) == 1 and isinstance(keys[0], Sequence) and not isinstance(keys[0], (str, bytes)):
            keys = tuple(keys[0])
        resolved = [self._resolve_key(str(key)) for key in keys]
        delay = max(0.0, float(interval))
        held: list[tuple[int, bool]] = []
        try:
            for vk, extended, mods in resolved:
                for mod in mods:
                    if not any(existing_vk == mod for existing_vk, _ in held):
                        self._driver.send_key(mod, key_up=False, extended=mod in EXTENDED_VKS)
                        held.append((mod, mod in EXTENDED_VKS))
                self._driver.send_key(vk, key_up=False, extended=extended)
                held.append((vk, extended))
                if delay > 0:
                    self._sleep(delay)
        finally:
            for rel_vk, rel_ext in reversed(held):
                self._driver.send_key(rel_vk, key_up=True, extended=rel_ext)
                if delay > 0:
                    self._sleep(delay)
        if _pause:
            self._pause()

    def write(self, message: str, interval: float = 0.0, _pause: bool = True) -> None:
        self._check_failsafe()
        delay = max(0.0, float(interval))
        for char in str(message):
            self._check_failsafe()
            if char == "\n":
                self.press("enter", _pause=False)
            elif char == "\t":
                self.press("tab", _pause=False)
            else:
                scanned = self._driver.vk_key_scan(char) if len(char) == 1 else -1
                if scanned != -1 and ((scanned >> 8) & 0xFF) in (0, 1):
                    vk = scanned & 0xFF
                    needs_shift = bool((scanned >> 8) & 1)
                    held: list[tuple[int, bool]] = []
                    try:
                        if needs_shift:
                            self._driver.send_key(VK_SHIFT, key_up=False, extended=False)
                            held.append((VK_SHIFT, False))
                        self._driver.send_key(vk, key_up=False, extended=vk in EXTENDED_VKS)
                        held.append((vk, vk in EXTENDED_VKS))
                    finally:
                        for rel_vk, rel_ext in reversed(held):
                            self._driver.send_key(rel_vk, key_up=True, extended=rel_ext)
                else:
                    raw = char.encode("utf-16-le")
                    for offset in range(0, len(raw), 2):
                        unit = int.from_bytes(raw[offset : offset + 2], "little")
                        self._driver.send_unicode(unit, key_up=False)
                        self._driver.send_unicode(unit, key_up=True)
            if delay > 0:
                self._sleep(delay)
        if _pause:
            self._pause()


def hotkey(*keys, interval: float = 0.0) -> None:
    """Convenience helper for one-shot Windows hotkey dispatch."""
    Win32Input(failsafe=True, pause=0.0).hotkey(*keys, interval=interval, _pause=False)
