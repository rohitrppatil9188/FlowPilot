"""Restore Tk through its UI thread, rather than showing a hidden Win32 wrapper."""

import tkinter as tk

import win32gui

from .native_input import _CONTROLS, _SUBCLASS

SHOW_MESSAGE = "FlowPilot.ShowPalette.v1"


class Activation:
    def __init__(self, root, callback):
        root.update_idletasks()
        self.root, self.callback = root, callback
        self.pending = False
        self.closed = False
        self.hwnd = win32gui.GetAncestor(root.winfo_id(), 2)
        self.message = win32gui.RegisterWindowMessage(SHOW_MESSAGE)
        self.procedure = _SUBCLASS(self.dispatch)
        if not _CONTROLS.SetWindowSubclass(self.hwnd, self.procedure, 2, 0):
            raise RuntimeError("Could not register the assistant's restore handler")
        self.poll_after = root.after(20, self.poll)

    def dispatch(self, hwnd, message, wparam, lparam, subclass_id, ref_data):
        if message == self.message:
            self.pending = True
            return int(not self.closed)
        return _CONTROLS.DefSubclassProc(hwnd, message, wparam, lparam)

    def poll(self):
        if self.closed:
            return
        if self.pending:
            self.pending = False
            self.callback()
        self.poll_after = self.root.after(20, self.poll)

    def close(self):
        self.closed = True
        try:
            self.root.after_cancel(self.poll_after)
        except tk.TclError:
            pass
        if win32gui.IsWindow(self.hwnd):
            _CONTROLS.RemoveWindowSubclass(self.hwnd, self.procedure, 2)
