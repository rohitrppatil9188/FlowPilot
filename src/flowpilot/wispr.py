"""Activate the existing desktop application's configured hotkey; no speech/API integration."""

import os
import time

from .models import AutomationError


class DictationGate:
    """One permission for a finished paste from an explicitly armed provider.

    Process creation time prevents PID reuse from inheriting an old permission.
    No clipboard contents or global input are monitored.
    """

    def __init__(self):
        self._armed = None

    def arm(self, field, sources, baseline, *, now=None):
        now = time.monotonic() if now is None else now
        if self._armed and self._armed[0] == field and now <= self._armed[3]:
            return  # A second Mic press finishes the existing dictation.
        self._armed = (field, dict(sources), baseline, now + 120) if sources else None

    def disarm(self):
        self._armed = None

    def accept(self, *, field, owner, before, text, current, focused, eligible, sources, now=None):
        armed, self._armed = self._armed, None
        now = time.monotonic() if now is None else now
        return bool(armed and eligible and focused and field == armed[0] and now <= armed[3]
                    and owner in armed[1] and sources.get(owner) == armed[1][owner]
                    and before == armed[2] and text.strip() and text != before and text == current)


class WisprBridge:
    @staticmethod
    def sources():
        import psutil

        return {p.pid: p.info["create_time"] for p in psutil.process_iter(["name", "create_time"])
                if "wispr" in (p.info.get("name") or "").lower() and p.info.get("create_time") is not None}

    @staticmethod
    def keys(shortcut):
        aliases = {"control": "ctrl", "windows": "winleft", "win": "winleft"}
        keys = [aliases.get(k.strip().lower(), k.strip().lower()) for k in shortcut.split("+")]
        allowed = {"ctrl", "alt", "shift", "winleft", "space", "f8", "f9", "f10"}
        if not keys or len(keys) > 4 or any(k not in allowed for k in keys):
            raise AutomationError("Use a Wispr shortcut composed of ctrl/alt/shift/win and space or F8–F10.")
        return keys

    @classmethod
    def toggle(cls, shortcut="ctrl+win+space"):
        if os.name != "nt":
            raise AutomationError("Wispr Flow Desktop activation requires Windows.")
        import psutil

        if not any("wispr" in (p.info.get("name") or "").lower() for p in psutil.process_iter(["name"])):
            raise AutomationError("Open Wispr Flow Desktop first, then use the microphone button.")
        from .win32_input import hotkey

        hotkey(*cls.keys(shortcut))
        return "Wispr shortcut sent · speak, then tap the mic again to finish"
