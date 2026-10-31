"""Real keyboard → native callback → Tk mainloop → submit/hide regression.

No worker, speech, credentials or desktop action. Only its own palette is typed into.
"""

import json
import os
import tkinter as tk

import pyautogui
import win32gui
import win32process

from flowpilot.config import Config
from flowpilot.platform import enable_dpi_awareness
from flowpilot.ui import Palette

enable_dpi_awareness()
root = tk.Tk()
app = Palette(
    root,
    Config(selector="deterministic", auto_submit=False, dictate_on_summon=False),
    start_worker=False,
    register_hotkeys=False,
)
report = {}


def begin():
    app.consume({"status": "summon", "dictate": False})
    field = app.entry
    x = field.winfo_rootx() + field.winfo_width() // 2
    y = field.winfo_rooty() + field.winfo_height() // 2
    hit = win32gui.WindowFromPoint((x, y))
    assert win32process.GetWindowThreadProcessId(hit)[1] == os.getpid()
    pyautogui.click(x, y)
    field.focus_force()
    assert field.has_focus()
    assert win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == os.getpid()
    pyautogui.write("Wait 0 seconds", interval=0.015)
    root.after(100, enter)


def enter():
    assert app.entry.get() == "Wait 0 seconds"
    pyautogui.press("enter")
    root.after(100, verify)


def verify():
    plan, _ = app.jobs.get_nowait()
    from flowpilot.goals import GoalContext

    report["native_keyboard_submission"] = isinstance(plan, GoalContext) and plan.command == "Wait 0 seconds"
    report["palette_hidden"] = app.root.state() == "withdrawn"
    app.close()


root.after(300, begin)
root.after(6000, app.close)
root.mainloop()
print(json.dumps(report))
assert report == {"native_keyboard_submission": True, "palette_hidden": True}
