import os
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Requires owned Win32 control")
def test_foreign_classic_edit_requires_message_readback_and_preserves_unicode():
    import win32gui

    from flowpilot.readback import win32_text

    title = f"FlowPilot readback {time.time_ns()}"
    process = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"), title], creationflags=0x08000000)
    hwnd = 0
    try:
        for _ in range(100):
            hwnd = win32gui.FindWindow("FlowPilotTestFixture", title)
            if hwnd and win32gui.IsWindowVisible(hwnd):
                break
            time.sleep(.02)
        assert hwnd
        edit = win32gui.GetDlgItem(hwnd, 101)
        expected = "Owned Unicode \u03a9 \U0001f680\r\nsecond line"
        win32gui.SendMessage(edit, 0x000C, 0, expected)
        assert win32gui.GetWindowText(edit) != expected  # caption API cannot read the foreign Edit
        assert win32_text(edit) == expected
        assert win32_text(edit, limit=2) is None  # partial text cannot be a successful receipt
    finally:
        if hwnd and win32gui.IsWindow(hwnd):
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        process.wait(timeout=5)
