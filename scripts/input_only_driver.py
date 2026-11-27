"""Send explicitly chosen test input to an existing FlowPilot GUI.

This driver types an exact ASCII command into FlowPilot's visible, empty field
and presses Enter, which can execute the submitted task. Use only owned test
targets after reviewing the command. Optional review input accepts only an explicitly chosen
approval/cancellation phrase; it never automatically approves an action. It can
open FlowPilot's own Details and capture its review window. It does not import an
executor or operate target applications. It refuses drafts, disabled fields, a
lost target, and incomplete text entry.
"""

import argparse
import ctypes
import json
import time
from ctypes import wintypes

import psutil
import win32con
import win32gui
import win32process

from flowpilot.readback import win32_text
from flowpilot.win32_input import Win32Input


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


def focused_field(root):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GuiThreadInfo)]
    user.GetGUIThreadInfo.restype = wintypes.BOOL
    info = GuiThreadInfo(cbSize=ctypes.sizeof(GuiThreadInfo))
    if not user.GetGUIThreadInfo(win32process.GetWindowThreadProcessId(root)[0], ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.hwndFocus


def wait_for_exact_input(expected, read, owns):
    """Read queued input again briefly; never type or infer dispatch from a blank field."""
    deadline = time.monotonic() + 0.35
    while True:
        if not owns():
            raise RuntimeError("Input ownership changed; FlowPilot may already have submitted. Inspect its state before retrying.")
        if read() == expected and owns():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Exact typed input is unknown; FlowPilot may already have submitted. Inspect its state before retrying.")
        time.sleep(min(0.02, remaining))


def submit_atomic_input(command, read, owns, write, submit):
    """Set only our empty command field, then submit after an exact owned readback."""
    if not owns() or read() != "" or not owns():
        raise RuntimeError("Command field changed; existing draft preserved and no input sent")
    write(command)
    wait_for_exact_input(command, read, owns)
    submit()


def set_owned_edit_text(field, value):
    """Bounded WM_SETTEXT for our already validated EDIT in another process."""
    api = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
    api.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    api.restype = wintypes.LPARAM
    buffer = ctypes.create_unicode_buffer(value)
    result = ctypes.c_size_t()
    if not api(field, win32con.WM_SETTEXT, 0, ctypes.addressof(buffer),
               win32con.SMTO_ABORTIFHUNG, 1000, ctypes.byref(result)) or not result.value:
        raise RuntimeError("Command entry failed; inspect FlowPilot before retrying")


def locate(review=False):
    windows = []

    def collect(hwnd, _):
        title = "FlowPilot · Confirm action" if review else "FlowPilot · Voice desktop control"
        if win32gui.GetWindowText(hwnd) != title:
            return
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        process = psutil.Process(pid)
        arguments = process.cmdline()
        if any(value == "flowpilot" for value in arguments) and "-m" in arguments:
            windows.append(hwnd)

    win32gui.EnumWindows(collect, None)
    if len(windows) != 1:
        raise RuntimeError("Expected exactly one existing FlowPilot GUI")
    root = windows[0]
    if not win32gui.IsWindowVisible(root):
        from flowpilot.activation import SHOW_MESSAGE

        win32gui.SendMessageTimeout(root, win32gui.RegisterWindowMessage(SHOW_MESSAGE), 0, 0, 2, 1000)
        deadline = time.monotonic() + 2
        while not win32gui.IsWindowVisible(root) and time.monotonic() < deadline:
            time.sleep(0.02)
        if not win32gui.IsWindowVisible(root):
            raise RuntimeError("FlowPilot did not acknowledge its no-microphone show request")
    children = []
    win32gui.EnumChildWindows(root, lambda hwnd, _: children.append(hwnd), None)
    fields = [
        hwnd for hwnd in children
        if win32gui.GetClassName(hwnd) == "Edit"
        and win32gui.IsWindowVisible(hwnd)
        and win32gui.IsWindowEnabled(hwnd)
        and not win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE) & win32con.ES_READONLY
    ]
    if len(fields) != 1:
        raise RuntimeError("Expected exactly one enabled FlowPilot command field")
    field = fields[0]
    draft = win32_text(field)
    if draft is None or draft:
        raise RuntimeError("Existing command draft preserved; field must be empty")
    return root, field


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--command")
    mode.add_argument("--observe", action="store_true")
    mode.add_argument("--details", action="store_true", help="Open FlowPilot's own Details window for observation")
    parser.add_argument("--review", action="store_true", help="Select FlowPilot's review field; never automatically approve")
    parser.add_argument("--atomic", action="store_true", help="Set only FlowPilot's own empty command field in one batch, then verify and submit")
    parser.add_argument("--snapshot", help="Save only the observed FlowPilot review window")
    options = parser.parse_args()
    if options.details:
        from flowpilot.platform import enable_dpi_awareness
        enable_dpi_awareness()
        root, _ = locate()
        matches = []
        win32gui.EnumChildWindows(root, lambda hwnd, _: matches.append(hwnd) if win32gui.GetWindowText(hwnd) == 'Details' else None, None)
        if len(matches) != 1:
            raise RuntimeError('No unique observed Details button')
        left, top, right, bottom = win32gui.GetWindowRect(matches[0])
        point = ((left + right) // 2, (top + bottom) // 2)
        if win32gui.WindowFromPoint(point) != matches[0]:
            raise RuntimeError('Details button is covered')
        Win32Input(failsafe=True, pause=0.05).click(*point)
        details = []
        pid = win32process.GetWindowThreadProcessId(root)[1]
        win32gui.EnumWindows(lambda hwnd, _: details.append(hwnd)
            if win32gui.GetWindowText(hwnd) == 'FlowPilot · History & help'
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and win32gui.IsWindowVisible(hwnd) else None, None)
        labels = []
        for hwnd in details:
            win32gui.EnumChildWindows(hwnd, lambda child, _: labels.append(win32gui.GetWindowText(child))
                if win32gui.GetClassName(child) == 'Button' else None, None)
        print(json.dumps({'flowpilot_details': 'clicked', 'buttons': labels, 'application_actions': 'none'}))
        return
    if options.review and options.observe:
        from flowpilot.platform import enable_dpi_awareness
        enable_dpi_awareness()
        root, field = locate(review=True)
        labels = []
        win32gui.EnumChildWindows(root, lambda hwnd, _: labels.append(win32gui.GetWindowText(hwnd)), None)
        if options.snapshot:
            from PIL import ImageGrab
            ImageGrab.grab(bbox=win32gui.GetWindowRect(root)).save(options.snapshot)
        print(json.dumps({'review_hwnd': root, 'labels': labels, 'snapshot': options.snapshot}))
        return
    if options.observe:
        roots = []
        win32gui.EnumWindows(lambda hwnd, _: roots.append(hwnd) if win32gui.GetWindowText(hwnd) == "FlowPilot · Voice desktop control" else None, None)
        if len(roots) != 1:
            raise RuntimeError("No unique FlowPilot bar to observe")
        labels = []
        fields = []
        def read_child(hwnd, _):
            kind = win32gui.GetClassName(hwnd)
            if kind == "Edit":
                value = win32_text(hwnd)
                fields.append({"enabled": bool(win32gui.IsWindowEnabled(hwnd)), "text_length": None if value is None else len(value)})
            else:
                value = win32gui.GetWindowText(hwnd)
                if value:
                    labels.append(value[:1200])
        win32gui.EnumChildWindows(roots[0], read_child, None)
        foreground = win32gui.GetForegroundWindow()
        foreground_pid = win32process.GetWindowThreadProcessId(foreground)[1]
        print(json.dumps({
            "visible": bool(win32gui.IsWindowVisible(roots[0])), "labels": labels, "fields": fields,
            "foreground": {"hwnd": foreground, "title": win32gui.GetWindowText(foreground),
                           "process": psutil.Process(foreground_pid).name()},
        }), flush=True)
        return
    command = options.command
    if not command or len(command) > 4000 or any(ord(c) < 32 or ord(c) > 126 for c in command):
        raise RuntimeError("Provide one bounded, printable ASCII test command")
    from flowpilot.platform import enable_dpi_awareness

    enable_dpi_awareness()
    if options.review and command not in ('Approve this action', 'Cancel'):
        raise RuntimeError('Review field accepts only an explicitly chosen approval or cancellation phrase')
    if options.atomic and options.review:
        raise RuntimeError('Atomic entry is available only for the main command field')
    root, field = locate(review=options.review)
    left, top, right, bottom = win32gui.GetWindowRect(field)
    point = ((left + right) // 2, (top + bottom) // 2)
    if win32gui.WindowFromPoint(point) != field:
        raise RuntimeError("FlowPilot's field is covered; no input sent")
    native_input = Win32Input(failsafe=True, pause=0.005)
    native_input.click(*point)
    if win32gui.GetForegroundWindow() != root:
        raise RuntimeError("FlowPilot did not obtain foreground ownership")
    pid = win32process.GetWindowThreadProcessId(root)[1]
    started = time.perf_counter()
    # Every key is fenced to the same visible field. Short intervals prevent
    # FlowPilot's opt-in pause timer from firing halfway through this input.
    def owns():
        return (
            win32gui.IsWindow(field)
            and win32gui.IsWindowVisible(field)
            and win32gui.IsWindowEnabled(field)
            and not win32gui.GetWindowLong(field, win32con.GWL_STYLE) & win32con.ES_READONLY
            and win32gui.GetForegroundWindow() == root
            and win32process.GetWindowThreadProcessId(root)[1] == pid
            and focused_field(root) == field
        )

    if options.atomic:
        submit_atomic_input(command, lambda: win32_text(field), owns,
                            lambda value: set_owned_edit_text(field, value),
                            lambda: native_input.press("enter"))
    else:
        for char in command:
            if not owns():
                raise RuntimeError("Input ownership changed; stopped before another key")
            native_input.write(char, interval=0.002)
        wait_for_exact_input(command, lambda: win32_text(field), owns)
        native_input.press("enter")
    print(json.dumps({
        "input_status": "exact_input_and_enter_sent",
        "input_mode": "atomic_native_edit" if options.atomic else "per_character_keys",
        "command": command,
        "input_duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "workflow_success": "NOT_VERIFIED",
        "application_actions": "FlowPilot_GUI_worker_only",
    }), flush=True)


if __name__ == "__main__":
    main()
