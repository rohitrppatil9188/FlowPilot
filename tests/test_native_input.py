"""Verify the actual Windows text surface used by desktop dictation tools."""

import pytest
import win32con
import win32gui
from pywinauto import Desktop

from flowpilot.native_input import NativeInput


@pytest.fixture
def field(tk_root):
    import tkinter as tk

    window = tk.Toplevel(tk_root)
    entry = NativeInput(window)
    entry.pack(fill="x")
    window.update()
    yield entry
    window.destroy()


def test_dictation_surface_exposes_edit_and_writable_value_pattern(field):
    control = Desktop(backend="uia").window(handle=field.hwnd).wrapper_object()
    assert control.element_info.control_type == "Edit"
    assert not control.iface_value.CurrentIsReadOnly
    control.iface_value.SetValue("Open Obsidian")
    field.update()
    assert field.get() == "Open Obsidian"


def test_unicode_and_long_transcription_are_not_silently_truncated(field):
    text = "नमस्ते · Obsidian 🟣 " + "a" * 4100
    field.set_text(text)
    assert field.get() == text


def test_readonly_surface_rejects_external_input(field):
    field.set_text("Original")
    field.configure(state="disabled")
    control = Desktop(backend="uia").window(handle=field.hwnd).wrapper_object()
    assert control.iface_value.CurrentIsReadOnly
    with pytest.raises(Exception):
        control.iface_value.SetValue("Replacement")
    win32gui.SendMessage(field.hwnd, win32con.WM_CHAR, ord("X"), 0)
    assert field.get() == "Original"
    field.configure(state="normal")
    assert not control.iface_value.CurrentIsReadOnly


def test_enter_and_escape_callbacks_work_on_native_child(field):
    received = []
    field.bind("<Return>", lambda event: received.append("run"))
    field.bind("<Escape>", lambda event: received.append("cancel"))
    for key in (win32con.VK_RETURN, win32con.VK_ESCAPE):
        win32gui.SendMessage(field.hwnd, win32con.WM_KEYDOWN, key, 0)
    field.after(40, field.quit)
    field.mainloop()
    assert received == ["run", "cancel"]
    assert field.get() == ""


def test_native_paste_callback_is_queued_with_own_field_snapshot(field, monkeypatch):
    from flowpilot import native_input

    received = []
    assert hasattr(field, "_on_paste"), "Native paste delivery hook is missing"
    field._on_paste = received.append
    original = native_input._CONTROLS.DefSubclassProc

    def owned_delivery(hwnd, message, wparam, lparam):
        if message == win32con.WM_PASTE:
            field.set_text("Owned final transcript")
            return 0
        return original(hwnd, message, wparam, lparam)

    # Simulate delivery into this owned control, leaving the user's clipboard intact.
    monkeypatch.setattr(native_input._CONTROLS, "DefSubclassProc", owned_delivery)
    win32gui.SendMessage(field.hwnd, win32con.WM_PASTE, 0, 0)
    assert not received, "Native window procedure must not call Tk callbacks directly"
    field.after(40, field.quit)
    field.mainloop()
    assert len(received) == 1 and received[0]["field"] == field.hwnd
    assert received[0]["before"] == "" and received[0]["text"] == "Owned final transcript"


def test_native_child_receives_focus_and_releases_resources_on_destroy(field):
    hwnd = field.hwnd
    field.focus_force()
    field.update()
    assert field.has_focus()
    field.destroy()
    assert not win32gui.IsWindow(hwnd)


def test_delayed_focus_event_cannot_refocus_a_disabled_native_edit(field, monkeypatch):
    calls = []
    field.configure(state="disabled")
    monkeypatch.setattr(win32gui, "SetFocus", lambda hwnd: calls.append(hwnd))
    field.event_generate("<FocusIn>")
    field.update()
    assert calls == []


@pytest.mark.integration
def test_actual_mainloop_survives_native_enter_submission():
    import subprocess
    import sys
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/palette_window.py"
    completed = subprocess.run([sys.executable, str(fixture)], capture_output=True, text=True, timeout=15)
    assert completed.returncode == 0, completed.stderr
    assert '"native_keyboard_submission": true' in completed.stdout
