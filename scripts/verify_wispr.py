"""Bounded hands-free activation probe; no transcripts, speech simulation or commands.

Uses only Wispr's existing desktop shortcut. Windows microphone-use metadata
independently checks start/cancel. Skip if Wispr is already recording.
"""

import json
import os
import time
import tkinter as tk
import winreg
from dataclasses import replace
from pathlib import Path

import win32gui
import win32process

from flowpilot.config import Config
from flowpilot.platform import enable_dpi_awareness
from flowpilot.ui import Palette
from flowpilot.win32_input import Win32Input

native_input = Win32Input(failsafe=True, pause=0.05)


def microphone_active():
    values = []
    path = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as base:
        for index in range(winreg.QueryInfoKey(base)[0]):
            name = winreg.EnumKey(base, index)
            if "wispr" in name.casefold():
                with winreg.OpenKey(base, name) as key:
                    start = winreg.QueryValueEx(key, "LastUsedTimeStart")[0]
                    stop = winreg.QueryValueEx(key, "LastUsedTimeStop")[0]
                    values.append(start > stop)
    return any(values) if values else None


enable_dpi_awareness()
root = tk.Tk()
app = Palette(
    root,
    replace(Config.load(), auto_submit=False, dictate_on_summon=False),
    start_worker=False,
    register_hotkeys=False,
)
report = {"actual_spoken_transcription": "NOT TESTED"}
started = None
sent = False


def begin():
    global started, sent
    state = microphone_active()
    if state is not False:
        report["activation"] = "NOT TESTED: already recording or microphone metadata unavailable"
        finish()
        return
    app.consume({"status": "summon", "dictate": False})
    field = app.entry
    x, y = field.winfo_rootx() + field.winfo_width() // 2, field.winfo_rooty() + field.winfo_height() // 2
    hit = win32gui.WindowFromPoint((x, y))
    assert win32process.GetWindowThreadProcessId(hit)[1] == os.getpid()
    native_input.click(x, y)
    field.focus_force()
    assert field.has_focus()
    app.toggle_dictation()
    started, sent = time.perf_counter(), True
    root.after(200, check_start)


def check_start():
    if microphone_active() is True:
        report["microphone_started"] = True
        report["start_ms"] = round((time.perf_counter() - started) * 1000, 1)
        root.after(700, cancel)
    elif time.perf_counter() - started > 4:
        report["microphone_started"] = False
        cancel()
    else:
        root.after(200, check_start)


def cancel():
    # Wispr's documented cancellation shortcut discards this test dictation.
    if sent:
        native_input.press("esc")
    root.after(500, finish)


def finish():
    report["microphone_stopped"] = microphone_active() is False
    app.entry.set_text("")
    Path("runtime/wispr-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    app.close()


root.after(400, begin)
root.after(8000, cancel)
root.mainloop()
