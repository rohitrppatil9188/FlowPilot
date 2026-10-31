"""Disposable Win32 controls for native integration testing; no user applications."""

import sys

import win32con
import win32gui

clicks = 0


def handler(hwnd, msg, wp, lp):
    global clicks
    if msg == win32con.WM_COMMAND and wp & 0xFFFF == 102:
        clicks += 1
        win32gui.SetWindowText(win32gui.GetDlgItem(hwnd, 103), f"Applied {clicks}")
        return 0
    if msg == win32con.WM_CLOSE:
        win32gui.DestroyWindow(hwnd)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wp, lp)


wc = win32gui.WNDCLASS()
wc.lpszClassName = "FlowPilotTestFixture"
wc.lpfnWndProc = handler
wc.hbrBackground = win32con.COLOR_WINDOW + 1
atom = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(
    atom,
    sys.argv[1] if len(sys.argv) > 1 else "FlowPilot Native Fixture",
    win32con.WS_OVERLAPPEDWINDOW,
    100,
    100,
    650,
    450,
    0,
    0,
    0,
    None,
)
child = win32con.WS_CHILD | win32con.WS_VISIBLE
win32gui.CreateWindowEx(
    win32con.WS_EX_CLIENTEDGE,
    "Edit",
    "",
    child | win32con.ES_MULTILINE | win32con.WS_VSCROLL,
    20,
    20,
    590,
    270,
    hwnd,
    101,
    0,
    None,
)
win32gui.CreateWindow("Button", "Apply", child, 20, 310, 120, 36, hwnd, 102, 0, None)
win32gui.CreateWindow("Static", "Ready", child, 160, 310, 200, 36, hwnd, 103, 0, None)
win32gui.CreateWindow("Button", "Option", child | win32con.BS_AUTOCHECKBOX, 380, 310, 120, 36, hwnd, 104, 0, None)
choices = win32gui.CreateWindowEx(0, "ListBox", "Choices", child | win32con.LBS_NOTIFY, 480, 315, 130, 65, hwnd, 105, 0, None)
for label in ("Red", "Blue", "Green"):
    win32gui.SendMessage(choices, win32con.LB_ADDSTRING, 0, label)
if "--tabs" in sys.argv[2:]:
    import ctypes
    from ctypes import wintypes

    class TabItem(ctypes.Structure):
        _fields_ = [("mask", wintypes.UINT), ("state", wintypes.DWORD), ("state_mask", wintypes.DWORD),
                    ("text", wintypes.LPWSTR), ("text_length", ctypes.c_int), ("image", ctypes.c_int),
                    ("parameter", wintypes.LPARAM)]

    ctypes.windll.comctl32.InitCommonControls()
    tabs = win32gui.CreateWindow("SysTabControl32", "Views", child, 20, 365, 400, 35, hwnd, 106, 0, None)
    for index, label in enumerate(("Overview", "Sessions", "Models")):
        item = TabItem(mask=1, text=label)
        assert win32gui.SendMessage(tabs, 0x133E, index, ctypes.addressof(item)) == index
win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
win32gui.PumpMessages()
