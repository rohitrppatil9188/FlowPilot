"""One GUI per user/session/project; repeated launches raise the existing bar."""

import ctypes
import hashlib
import json
import os
import time
from ctypes import wintypes
from pathlib import Path

from .config import ROOT


class DesktopInstance:
    def __init__(self, name=None, state_path=None, *, planner_provider=None):
        self.handle = None
        self.primary = True
        self.state_path = Path(state_path) if state_path else None
        if os.name != "nt":
            return
        name = (
            name
            or "FlowPilot-"
            + hashlib.sha256((str(ROOT) + os.getenv("USERNAME", "")).encode()).hexdigest()[:24]
        )
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        ctypes.set_last_error(0)
        self.handle = self.kernel.CreateMutexW(None, False, "Local\\" + name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.primary = ctypes.get_last_error() != 183
        if self.primary and self.state_path:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps({"pid": os.getpid(), "planner_provider": planner_provider}),
                                       encoding="utf-8")

    def planner_mismatch(self, requested):
        if not requested or self.primary:
            return ""
        try:
            actual = json.loads(self.state_path.read_text(encoding="utf-8")).get("planner_provider")
        except (OSError, ValueError, AttributeError):
            actual = None
        if actual == requested:
            return ""
        running = f"FlowPilot is already running with the {actual} planner." if actual else (
            "FlowPilot is already running, but its planner could not be verified.")
        return (running + f" To use {requested}, quit FlowPilot from Details and reopen this launcher. "
                "Your current task and draft have been preserved.")

    def activate(self):
        import win32gui
        import win32process

        pid = None
        if self.state_path:
            try:
                pid = json.loads(self.state_path.read_text(encoding="utf-8"))["pid"]
            except (OSError, ValueError, KeyError):
                return False
        for _ in range(30):
            matches = []

            def collect(hwnd, _):
                if win32gui.GetWindowText(hwnd) == "FlowPilot · Voice desktop control" and (
                    pid is None or win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                ):
                    matches.append(hwnd)

            win32gui.EnumWindows(collect, None)
            if matches:
                from .activation import SHOW_MESSAGE

                try:
                    return bool(
                        win32gui.SendMessageTimeout(
                            matches[0], win32gui.RegisterWindowMessage(SHOW_MESSAGE), 0, 0, 2, 1000
                        )
                    )
                except Exception:
                    return False
            time.sleep(0.1)
        return False

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
