"""Read-only local folder navigation, separate from permission to change files."""

import os
import re
import subprocess
from pathlib import Path, PureWindowsPath

from .apps import folder_handler_executable
from .models import AutomationError, Cancelled, Result


def resolve_folder(value, aliases=None):
    text = str(value).strip()
    if not text or any(ord(char) < 32 for char in text) or text.startswith(("\\\\", "//")):
        raise AutomationError("Use an existing local folder; network and device paths are excluded.")
    parts = text.replace("\\", "/").split("/", 1)
    base = {name.casefold(): Path(path) for name, path in (aliases or {}).items()}.get(parts[0].casefold())
    path = base / parts[1] if base and len(parts) == 2 else base if base else Path(text).expanduser()
    if not path.is_absolute():
        raise AutomationError("Use a known folder name or an absolute local folder path.")
    if os.name == "nt":
        windows = PureWindowsPath(path)
        if not re.fullmatch(r"[A-Za-z]:", windows.drive) or any(":" in part for part in windows.parts[1:]):
            raise AutomationError("Network paths and alternate data streams cannot be navigated.")
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_dir():
            raise AutomationError(
                "Folder navigation supports existing directories, not document or executable files."
            )
        if os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", PureWindowsPath(resolved).drive):
            raise AutomationError("The folder resolves to a network or device path.")
        return resolved
    except OSError as exc:
        raise AutomationError(
            "Folder is missing or cannot be accessed with your Windows permissions."
        ) from exc


def _shell():
    import win32com.client

    return win32com.client.Dispatch("Shell.Application")


class FolderNavigation:
    def __init__(self, native, shell_factory=_shell):
        self.native, self.shell_factory = native, shell_factory

    def location(self, name):
        if name != "this pc":
            raise AutomationError("Unrecognized Windows shell location.")
        # CSIDL_DRIVES identifies Microsoft's virtual Computer folder. Obtain its
        # registered parsing name from Windows instead of accepting a user CLSID.
        from win32com.shell import shellcon

        folder = self.shell_factory().NameSpace(shellcon.CSIDL_DRIVES)
        path = str(folder.Self.Path) if folder is not None else ""
        if not re.fullmatch(r"::\{[0-9a-fA-F-]{36}\}", path):
            raise AutomationError("Windows did not provide the This PC namespace.")
        return path

    def current_folder(self):
        for window in self.shell_factory().Windows():
            try:
                if int(window.HWND) == self.native.target:
                    return resolve_folder(str(window.Document.Folder.Self.Path))
            except Exception:
                continue
        raise AutomationError("Open a local folder before asking for a file in that folder.")

    def open(self, path, cancel, virtual=False):
        if cancel.is_set():
            raise Cancelled("Cancelled before opening Explorer.")
        expected = path.casefold() if virtual else resolve_folder(path)
        if virtual and path != self.location("this pc"):
            raise AutomationError("The selected Windows shell location changed.")
        shell = self.shell_factory()

        def matches(window):
            actual = str(window.Document.Folder.Self.Path)
            return actual.casefold() == expected if virtual else resolve_folder(actual) == expected

        def windows():
            available = []
            for window in shell.Windows():
                try:
                    hwnd = int(window.HWND)
                    if self.native.gui.GetClassName(hwnd) in ("CabinetWClass", "ExploreWClass"):
                        available.append((hwnd, window))
                except Exception:
                    continue  # A window may close or navigate during enumeration.
            return available

        available = windows()
        exact = []
        for item in available:
            try:
                if matches(item[1]):
                    exact.append(item)
            except Exception:
                continue
        selected = None
        pool = exact or available
        if pool:
            foreground = self.native.gui.GetForegroundWindow()
            selected = next(
                (item for item in pool if item[0] == self.native.target),
                next((item for item in pool if item[0] == foreground), pool[-1]),
            )
            # Focus includes privilege and input-desktop checks before any navigation.
            # A failed reuse is never followed by another launch: the first dispatch
            # might still complete, so starting a second window would be unsafe recovery.
            self.native.focus(selected[0])
            if cancel.is_set():
                raise Cancelled("Cancelled before navigating Explorer.")
            if not exact:
                try:
                    selected[1].Navigate2(str(expected) if not virtual else "shell:MyComputerFolder")
                except Exception:
                    return Result(False, "Existing Explorer window could not navigate; no extra window opened")
        else:
            explorer = folder_handler_executable()
            if not explorer:
                raise AutomationError("Windows has no discoverable local Folder/open handler; no launch attempted.")
            if cancel.is_set():
                raise Cancelled("Cancelled before launching Explorer.")
            subprocess.Popen([explorer, str(expected) if not virtual else path], shell=False)

        for attempt in range(80):
            if cancel.is_set() or attempt and cancel.wait(0.1):
                raise Cancelled("Cancelled while navigating Explorer.")
            for hwnd, window in ([selected] if selected else windows()):
                try:
                    correct = matches(window)
                except Exception:
                    continue
                if not correct:
                    continue
                if not selected:
                    self.native.focus(hwnd)
                if self.native.gui.GetForegroundWindow() == hwnd and matches(window):
                    if cancel.is_set():
                        raise Cancelled("Cancelled after navigating Explorer.")
                    self.native.target = hwnd
                    label = "This PC" if virtual else str(expected)
                    return Result(True, "Explorer location and foreground verified: " + label)
        return Result(False, "Explorer location or foreground could not be verified; no duplicate launch attempted")
