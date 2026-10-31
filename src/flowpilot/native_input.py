"""A native Windows EDIT embedded in Tk, with UIA/clipboard dictation support.

Tk's custom Text widget has no Windows ValuePattern. The system EDIT control
lets Wispr and other accessibility clients find and write the real input field.
All HWND and GDI resources belong to the UI thread and are released on destroy.
"""

import ctypes
import tkinter as tk
from collections import deque
from ctypes import wintypes
from types import SimpleNamespace

import win32api
import win32con
import win32gui

_USER = ctypes.WinDLL("user32", use_last_error=True)
_USER.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_USER.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_USER.GetClipboardOwner.argtypes = []
_USER.GetClipboardOwner.restype = wintypes.HWND
_USER.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_SUBCLASS = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    ctypes.c_size_t,
    ctypes.c_size_t,
)
_CONTROLS = ctypes.WinDLL("comctl32", use_last_error=True)
_CONTROLS.SetWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASS, ctypes.c_size_t, ctypes.c_size_t]
_CONTROLS.RemoveWindowSubclass.argtypes = [wintypes.HWND, _SUBCLASS, ctypes.c_size_t]
_CONTROLS.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_CONTROLS.DefSubclassProc.restype = ctypes.c_ssize_t


class NativeInput(tk.Frame):
    def __init__(self, master, *, bg="#1b1f2b", fg="#f2f4fa", size=12, on_change=None, on_paste=None):
        super().__init__(master, bg=bg, height=42, width=1, takefocus=True)
        self.pack_propagate(False)
        self._bindings = {}
        self._on_change = on_change
        self._on_paste = on_paste
        self._state = "normal"
        self._released = False
        self._pending = deque()
        self._change_pending = False
        self._background = win32api.RGB(*self.winfo_rgb8(bg))
        self._foreground = win32api.RGB(*self.winfo_rgb8(fg))
        self._brush = win32gui.CreateSolidBrush(self._background)
        font = win32gui.LOGFONT()
        font.lfFaceName = "Segoe UI"
        font.lfHeight = -round(self.winfo_fpixels(f"{size}p"))
        self._font = win32gui.CreateFontIndirect(font)
        self.hwnd = win32gui.CreateWindowEx(
            0,
            "EDIT",
            "",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP | win32con.ES_AUTOHSCROLL,
            10,
            9,
            1,
            24,
            self.winfo_id(),
            0,
            win32api.GetModuleHandle(None),
            None,
        )
        win32gui.SendMessage(self.hwnd, win32con.WM_SETFONT, self._font, True)
        # Keep overlong input intact so the parser can report it, never run a prefix.
        win32gui.SendMessage(self.hwnd, win32con.EM_LIMITTEXT, 65535, 0)
        self._edit_callback = _SUBCLASS(self._edit_message)
        self._frame_callback = _SUBCLASS(self._frame_message)
        if not _CONTROLS.SetWindowSubclass(self.hwnd, self._edit_callback, 1, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _CONTROLS.SetWindowSubclass(self.winfo_id(), self._frame_callback, 1, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        super().bind("<Configure>", self._resize)
        super().bind("<FocusIn>", self._focus_native)
        self._poll_after = self.after(20, self._poll_native)

    def winfo_rgb8(self, color):
        return tuple(component // 257 for component in self.winfo_rgb(color))

    def _resize(self, event):
        if not self._released:
            line_height = round(self.winfo_fpixels("18p"))
            win32gui.MoveWindow(
                self.hwnd,
                10,
                max(0, (event.height - line_height) // 2),
                max(1, event.width - 20),
                line_height,
                True,
            )

    def _dispatch(self, sequence):
        if sequence in self._bindings and not self._released:
            self._pending.append(("binding", sequence))

    def _poll_native(self):
        if self._released:
            return
        if self._change_pending:
            self._change_pending = False
            if self._on_change:
                self._on_change()
        for _ in range(min(len(self._pending), 50)):
            kind, value = self._pending.popleft()
            if kind == "binding":
                callback = self._bindings.get(value)
                if callback:
                    callback(SimpleNamespace(widget=self))
            elif kind == "paste":
                if self._on_paste:
                    self._on_paste(value)
            else:
                widget = self.tk_focusPrev() if value else self.tk_focusNext()
                widget.focus_set()
            if self._released:
                return
        self._poll_after = self.after(20, self._poll_native)

    def _edit_message(self, hwnd, message, wparam, lparam, subclass_id, ref_data):
        if message == win32con.WM_PASTE and self._on_paste and not self._released:
            owner = wintypes.DWORD()
            _USER.GetWindowThreadProcessId(_USER.GetClipboardOwner(), ctypes.byref(owner))
            before = self.get()
            result = _CONTROLS.DefSubclassProc(hwnd, message, wparam, lparam)
            self._pending.append(("paste", {"field": int(hwnd), "owner": owner.value,
                                            "before": before, "text": self.get()}))
            return result
        if message == win32con.WM_KEYDOWN:
            if wparam in (win32con.VK_RETURN, win32con.VK_ESCAPE):
                sequence = "<Escape>" if wparam == win32con.VK_ESCAPE else "<Return>"
                if wparam == win32con.VK_RETURN:
                    if win32api.GetKeyState(win32con.VK_SHIFT) < 0:
                        sequence = "<Shift-Return>"
                    elif win32api.GetKeyState(win32con.VK_CONTROL) < 0:
                        sequence = "<Control-Return>"
                self._dispatch(sequence)
                return 0
            if wparam == ord("A") and win32api.GetKeyState(win32con.VK_CONTROL) < 0:
                win32gui.SendMessage(hwnd, win32con.EM_SETSEL, 0, -1)
                return 0
            if wparam == win32con.VK_TAB:
                self._pending.append(("focus", win32api.GetKeyState(win32con.VK_SHIFT) < 0))
                return 0
        if message == win32con.WM_CHAR and wparam in (9, 13, 27):
            return 0
        return _CONTROLS.DefSubclassProc(hwnd, message, wparam, lparam)

    def _frame_message(self, hwnd, message, wparam, lparam, subclass_id, ref_data):
        if message == win32con.WM_CTLCOLOREDIT:
            win32gui.SetTextColor(wparam, self._foreground)
            win32gui.SetBkColor(wparam, self._background)
            return int(self._brush)
        if message == win32con.WM_COMMAND and win32api.HIWORD(wparam) == win32con.EN_CHANGE:
            if self._on_change and not self._released:
                self._change_pending = True
        return _CONTROLS.DefSubclassProc(hwnd, message, wparam, lparam)

    def bind(self, sequence=None, func=None, add=None):
        if sequence in ("<Return>", "<Shift-Return>", "<Control-Return>", "<Escape>"):
            self._bindings[sequence] = func
            return None
        return super().bind(sequence, func, add)

    def event_generate(self, sequence, **kwargs):
        if sequence in self._bindings:
            self._dispatch(sequence)
        else:
            super().event_generate(sequence, **kwargs)

    def get(self):
        length = _USER.GetWindowTextLengthW(self.hwnd)
        value = ctypes.create_unicode_buffer(length + 1)
        _USER.GetWindowTextW(self.hwnd, value, length + 1)
        return value.value

    def set_text(self, text):
        win32gui.SetWindowText(self.hwnd, text)
        win32gui.SendMessage(self.hwnd, win32con.EM_SETSEL, -1, -1)

    def configure(self, cnf=None, **kwargs):
        state = kwargs.pop("state", None)
        if state is not None:
            if state not in ("normal", "disabled"):
                raise ValueError("Input state must be normal or disabled")
            self._state = state
            win32gui.SendMessage(self.hwnd, win32con.EM_SETREADONLY, state == "disabled", 0)
            win32gui.EnableWindow(self.hwnd, state == "normal")
        return super().configure(cnf, **kwargs) if cnf or kwargs else None

    config = configure

    def _focus_native(self, event=None):
        # Map/focus events can arrive after disabling or destroying the field.
        if (not self._released and self._state == "normal" and win32gui.IsWindow(self.hwnd)
                and win32gui.IsWindowVisible(self.hwnd) and win32gui.IsWindowEnabled(self.hwnd)):
            try:
                win32gui.SetFocus(self.hwnd)
            except win32gui.error:
                pass  # A disappearing native window cannot accept focus.

    def focus_set(self):
        super().focus_set()
        self._focus_native()

    def focus_force(self):
        self.update_idletasks()
        super().focus_force()
        self._focus_native()

    def has_focus(self):
        return not self._released and win32gui.GetFocus() == self.hwnd

    def destroy(self):
        if not self._released:
            self._released = True
            self.after_cancel(self._poll_after)
            if win32gui.IsWindow(self.hwnd):
                _CONTROLS.RemoveWindowSubclass(self.hwnd, self._edit_callback, 1)
                win32gui.DestroyWindow(self.hwnd)
            if win32gui.IsWindow(self.winfo_id()):
                _CONTROLS.RemoveWindowSubclass(self.winfo_id(), self._frame_callback, 1)
            win32gui.DeleteObject(self._font)
            win32gui.DeleteObject(self._brush)
        super().destroy()
