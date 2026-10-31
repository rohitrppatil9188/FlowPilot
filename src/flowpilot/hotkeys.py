import ctypes
import os
import threading


class Hotkeys:
    def __init__(self, emit):
        self.emit = emit
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="FlowPilot-Hotkeys")

    def start(self):
        if os.name == "nt":
            self.thread.start()

    def _run(self):
        from ctypes import wintypes

        user = ctypes.WinDLL("user32", use_last_error=True)
        msg = wintypes.MSG()
        active = []
        try:
            for ident, key in ((1, 0x20), (2, 0x1B)):
                if user.RegisterHotKey(None, ident, 0x0001 | 0x0002 | 0x4000, key):
                    active.append(ident)
                else:
                    self.emit(
                        {"status": "hotkey_error", "detail": f"Global shortcut {ident} is already in use."}
                    )
            while not self.stop.wait(0.03):
                while user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312:
                        self.emit({"status": "summon" if msg.wParam == 1 else "cancel_hotkey"})
        finally:
            for ident in active:
                user.UnregisterHotKey(None, ident)

    def close(self):
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1)
