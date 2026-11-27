"""Verify real global shortcuts, keyboard text input, UI worker and cancellation."""

import json
import os
import threading
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path

import win32gui
import win32process

from flowpilot.config import Config
from flowpilot.models import Action
from flowpilot.platform import enable_dpi_awareness
from flowpilot.ui import Palette
from flowpilot.win32_input import Win32Input

enable_dpi_awareness()
native_input = Win32Input(failsafe=True, pause=0.05)
root = tk.Tk()
app = Palette(root, replace(Config.load(), dictate_on_summon=False))
report = {}
deadline = time.monotonic() + 45
completed_before_auto = 0


def require_input_focus(field):
    assert field.has_focus(), "Expected FlowPilot input has not received keyboard focus"
    assert win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1] == os.getpid(), (
        "Another application is foreground; no test text sent"
    )


def summon():
    native_input.hotkey("ctrl", "alt", "space")
    root.after(250, type_command)


def type_command():
    report["global_summon_focused_command"] = app.entry.has_focus()
    require_input_focus(app.entry)
    native_input.write("Wait 0 seconds", interval=0.015)
    # Tk processes the keyboard messages after this callback returns.
    root.after(100, submit_command)


def submit_command():
    report["keyboard_transcription_received"] = app.entry.get().strip() == "Wait 0 seconds"
    native_input.press("enter")
    root.after(200, check_worker)


def check_worker():
    if not app.busy and "actions verified" in app.log.get("1.0", "end"):
        report["jev_worker_command_verified"] = True
        root.after(200, test_auto_submit)
    elif time.monotonic() > deadline:
        report["failure_status"] = app.status.get()
        finish(None)
    else:
        root.after(200, check_worker)


def test_auto_submit():
    global completed_before_auto
    completed_before_auto = app.log.get("1.0", "end").count("actions verified")
    app.entry.set_text("")
    app.entry.focus_force()
    require_input_focus(app.entry)
    native_input.write("Wait 0 seconds", interval=0.015)
    # Keyboard drafts require Enter; a pause must not dispatch a task.
    root.after(1200, check_auto_worker)


def check_auto_worker():
    if not app.busy and app.log.get("1.0", "end").count("actions verified") == completed_before_auto:
        report["keyboard_draft_waited_for_submit"] = True
        test_voice_confirmation()
    elif time.monotonic() > deadline:
        report["failure_status"] = app.status.get()
        finish(None)
    else:
        root.after(200, check_auto_worker)


def test_voice_confirmation():
    request = {
        "action": Action(
            "fixture",
            "delete",
            {"path": str(app.config.runtime / "not-deleted.txt")},
            "Test confirmation only",
        ),
        "reason": "Approval-input fixture: no file operation will run",
        "done": threading.Event(),
        "approved": False,
    }
    app.consume({"status": "confirm_request", "request": request})
    native_input.hotkey("ctrl", "alt", "space")
    root.after(250, lambda: type_approval(request))


def type_approval(request):
    require_input_focus(app.confirmation_input)
    native_input.write("Approve this action", interval=0.015)
    # Test the actual field's explicit Enter path, not a speech API.
    root.after(200, lambda: submit_approval(request))


def submit_approval(request):
    require_input_focus(app.confirmation_input)
    native_input.press("enter")
    root.after(200, lambda: check_approval(request))


def check_approval(request):
    if request["done"].is_set():
        report["explicit_approval_transcription_accepted"] = request["approved"] and app.pending is None
        request = {
            "action": Action(
                "fixture",
                "delete",
                {"path": str(app.config.runtime / "not-deleted.txt")},
                "Test confirmation only",
            ),
            "reason": "Cancellation fixture: no file operation will run",
            "done": threading.Event(),
            "approved": False,
        }
        app.consume({"status": "confirm_request", "request": request})
        native_input.hotkey("ctrl", "alt", "esc")
        root.after(250, lambda: finish(request))
    elif time.monotonic() > deadline:
        report["failure_status"] = app.status.get()
        report["failure_log"] = app.log.get("1.0", "end")
        report["approval_input"] = app.confirmation_input.get() if app.confirmation_input else None
        finish(None)
    else:
        root.after(200, lambda: check_approval(request))


def finish(request):
    if request:
        report["global_cancel_closed_confirmation"] = (
            request["done"].is_set() and not request["approved"] and app.pending is None
        )
    Path("runtime/ui-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    app.close()


root.after(800, summon)
root.mainloop()
assert all(
    report.get(k)
    for k in (
        "global_summon_focused_command",
        "keyboard_transcription_received",
        "jev_worker_command_verified",
        "keyboard_draft_waited_for_submit",
        "explicit_approval_transcription_accepted",
        "global_cancel_closed_confirmation",
    )
), "UI integration failed"
