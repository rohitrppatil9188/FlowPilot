"""Tests for FlowPilot's native Win32 input adapter and PyAutoGUI-free dependency boundary."""

from pathlib import Path

import pytest

from flowpilot.models import AutomationError
from flowpilot.win32_input import (
    EXTENDED_VKS,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    VK_CONTROL,
    VK_MAP,
    VK_SHIFT,
    WHEEL_DELTA,
    FailSafeError,
    Win32Input,
)

ROOT = Path(__file__).resolve().parents[1]


class FakeDriver:
    def __init__(self, *, size=(1920, 1080), pos=(400, 300), swapped=False, fail_on_key=None):
        self.size = size
        self.pos = pos
        self.swapped = swapped
        self.fail_on_key = fail_on_key
        self.events = []

    def screen_size(self):
        return self.size

    def buttons_swapped(self):
        return self.swapped

    def cursor_pos(self):
        return self.pos

    def set_cursor_pos(self, x, y):
        self.pos = (x, y)
        self.events.append(("move", x, y))

    def vk_key_scan(self, char):
        if "a" <= char <= "z":
            return ord(char.upper())
        if "A" <= char <= "Z":
            return ord(char) | 0x0100
        if "0" <= char <= "9" or char == " ":
            return ord(char)
        return -1

    def send_mouse(self, flags, data=0):
        self.events.append(("mouse", flags, data))

    def send_key(self, vk, *, key_up=False, extended=False):
        if not key_up and self.fail_on_key == vk:
            raise AutomationError("Simulated key dispatch failure")
        self.events.append(("key", vk, key_up, extended))

    def send_unicode(self, code_unit, *, key_up=False):
        self.events.append(("unicode", code_unit, key_up))


def test_on_screen_and_position_use_primary_monitor_bounds():
    driver = FakeDriver(size=(1920, 1080), pos=(120, 340))
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    assert inp.position() == (120, 340)
    assert inp.onScreen(0, 0) is True
    assert inp.onScreen(1919, 1079) is True
    assert inp.onScreen((500, 500)) is True
    assert inp.onScreen(-1, 500) is False
    assert inp.onScreen(1920, 500) is False
    assert inp.onScreen(500, 1080) is False


def test_failsafe_triggers_at_top_left_corner_when_enabled():
    driver = FakeDriver(pos=(0, 0))
    inp = Win32Input(driver=driver, failsafe=True, pause=0.0, sleep=lambda _: None)
    with pytest.raises(FailSafeError):
        inp.click(100, 100)
    assert driver.events == []

    inp.FAILSAFE = False
    inp.click(100, 100)
    assert driver.pos == (100, 100)


def test_move_to_interpolates_and_pauses():
    sleeps = []
    driver = FakeDriver(pos=(100, 100))
    inp = Win32Input(driver=driver, pause=0.08, sleep=sleeps.append)
    inp.moveTo(200, 300, duration=0.05)
    assert driver.pos == (200, 300)
    assert len([e for e in driver.events if e[0] == "move"]) >= 2
    assert sleeps[-1] == 0.08


def test_click_supports_left_right_middle_and_double_clicks():
    driver = FakeDriver()
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    inp.click(50, 60, clicks=2, button="left")
    assert driver.events == [
        ("move", 50, 60),
        ("mouse", MOUSEEVENTF_LEFTDOWN, 0),
        ("mouse", MOUSEEVENTF_LEFTUP, 0),
        ("mouse", MOUSEEVENTF_LEFTDOWN, 0),
        ("mouse", MOUSEEVENTF_LEFTUP, 0),
    ]

    driver.events.clear()
    inp.click(70, 80, button="right")
    assert driver.events == [
        ("move", 70, 80),
        ("mouse", MOUSEEVENTF_RIGHTDOWN, 0),
        ("mouse", MOUSEEVENTF_RIGHTUP, 0),
    ]

    driver.events.clear()
    inp.click(button="middle")
    assert driver.events == [
        ("mouse", MOUSEEVENTF_MIDDLEDOWN, 0),
        ("mouse", MOUSEEVENTF_MIDDLEUP, 0),
    ]


def test_scroll_dispatches_signed_wheel_delta():
    driver = FakeDriver()
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    inp.scroll(3)
    inp.scroll(-4)
    inp.scroll(240)
    assert driver.events == [
        ("mouse", MOUSEEVENTF_WHEEL, 3 * WHEEL_DELTA),
        ("mouse", MOUSEEVENTF_WHEEL, -4 * WHEEL_DELTA),
        ("mouse", MOUSEEVENTF_WHEEL, 240),
    ]


def test_hotkey_presses_in_order_and_releases_in_reverse_with_extended_flags():
    driver = FakeDriver()
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    inp.hotkey("ctrl", "winleft", "space")
    expected_win = VK_MAP["winleft"]
    expected_space = VK_MAP["space"]
    assert expected_win in EXTENDED_VKS
    assert driver.events == [
        ("key", VK_CONTROL, False, False),
        ("key", expected_win, False, True),
        ("key", expected_space, False, False),
        ("key", expected_space, True, False),
        ("key", expected_win, True, True),
        ("key", VK_CONTROL, True, False),
    ]


def test_hotkey_always_releases_held_modifiers_on_dispatch_error():
    driver = FakeDriver(fail_on_key=VK_MAP["s"])
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    with pytest.raises(AutomationError, match="Simulated key dispatch failure"):
        inp.hotkey("ctrl", "shift", "s")
    assert driver.events == [
        ("key", VK_CONTROL, False, False),
        ("key", VK_SHIFT, False, False),
        ("key", VK_SHIFT, True, False),
        ("key", VK_CONTROL, True, False),
    ]


def test_write_handles_uppercase_ascii_and_unicode_fallback():
    driver = FakeDriver()
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    inp.write("Wa\u00e9")
    assert driver.events == [
        ("key", VK_SHIFT, False, False),
        ("key", ord("W"), False, False),
        ("key", ord("W"), True, False),
        ("key", VK_SHIFT, True, False),
        ("key", ord("A"), False, False),
        ("key", ord("A"), True, False),
        ("unicode", 0x00E9, False),
        ("unicode", 0x00E9, True),
    ]


def test_unknown_key_fails_before_dispatch():
    driver = FakeDriver()
    inp = Win32Input(driver=driver, pause=0.0, sleep=lambda _: None)
    with pytest.raises(AutomationError, match="Unsupported keyboard key"):
        inp.hotkey("ctrl", "nonexistent_key")
    assert driver.events == []


def test_pyautogui_and_gpl_transitive_dependencies_are_absent_from_release_metadata():
    forbidden = (
        "pyautogui",
        "mouseinfo",
        "pygetwindow",
        "pymsgbox",
        "pyperclip",
        "pyrect",
        "pyscreeze",
        "pytweening",
    )
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    lockfile = (ROOT / "requirements.lock").read_text(encoding="utf-8").lower()
    for pkg in forbidden:
        assert pkg not in pyproject
        assert pkg not in lockfile

    notice_names = {p.name.lower() for p in (ROOT / "third_party" / "licenses").iterdir()}
    for pkg in forbidden:
        assert not any(name.startswith(pkg) for name in notice_names)

    for directory in ("src/flowpilot", "scripts", "tests"):
        for source_file in (ROOT / directory).rglob("*.py"):
            if source_file.name == "test_win32_input.py":
                continue
            text = source_file.read_text(encoding="utf-8")
            assert "import pyautogui" not in text, f"Unexpected pyautogui import in {source_file}"
            assert "from pyautogui" not in text, f"Unexpected pyautogui import in {source_file}"
