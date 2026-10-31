"""Real MTA helper -> owned Win32 app -> independent Win32 value readback."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows UIA")
def test_owned_app_is_observed_and_edited_through_the_supervised_mta(tmp_path):
    import pythoncom
    import win32gui

    from flowpilot.backend import WindowsBackend
    from flowpilot.config import Config
    from flowpilot.engine import Engine
    from flowpilot.jev import DeterministicSelector
    from flowpilot.models import Intent, Plan
    from flowpilot.readback import win32_text

    pythoncom.CoInitialize()
    title = "FlowPilot MTA fixture " + str(time.time_ns())
    process = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"), title],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(tmp_path,), runtime=tmp_path))
    hwnd = 0
    try:
        for _ in range(80):
            hwnd = win32gui.FindWindow("FlowPilotTestFixture", title)
            if hwnd:
                break
            time.sleep(.05)
        assert hwnd
        backend.set_target(hwnd)
        backend.native.focus(hwnd)
        state = backend.observe("Apply")
        assert state.uia_generation and state.foreground == hwnd
        editor = next(c for c in state.controls if "set_value" in c.get("patterns", ()))
        from flowpilot.models import AutomationError

        original_generation = state.uia_generation
        missing = {**editor, "runtime_id": [-999999]}
        with pytest.raises(AutomationError, match="Control changed"):
            backend.uia.call("validate", {**backend._window_request(hwnd), "control": missing},
                             generation=original_generation)
        assert backend.uia.generation == original_generation
        command = Plan("Owned exact edit", (Intent("set_value", {"runtime_id": editor["runtime_id"],
                                                                "text": "Independent exact value"}),))
        engine = Engine(backend, DeterministicSelector(), confirm=lambda action, reason: action.target_hwnd == hwnd)
        receipt = engine.run(command, threading.Event())[0]
        assert receipt.effect_verified and receipt.operation == "set_value"
        assert win32_text(win32gui.GetDlgItem(hwnd, 101)) == "Independent exact value"
        from flowpilot.capture import CaptureService, WindowTarget

        target = WindowTarget.bind(hwnd)
        with CaptureService(allowed_targets=(target,)) as capture:
            frame = capture.capture_window(target, threading.Event())
            checkbox = next(c for c in backend.observe("Option").controls
                            if c.get("name") == "Option" and "set_toggle" in c.get("patterns", ()))
            engine.run(Plan("Owned exact toggle", (Intent("set_toggle", {
                "runtime_id": checkbox["runtime_id"], "state": True}),)), threading.Event())
            assert win32gui.SendMessage(win32gui.GetDlgItem(hwnd, 104), 0x00F0, 0, 0) == 1
            after = capture.capture_window(WindowTarget.bind(hwnd), threading.Event())
            # An independent physical Win32 glyph rectangle checks real DPI mapping,
            # rather than trusting dimensions or a whole-window change.
            glyph = list(win32gui.GetWindowRect(win32gui.GetDlgItem(hwnd, 104)))
            glyph[2] = min(glyph[2], glyph[0] + 26)
            assert frame.region_hash(glyph) != after.region_hash(glyph)
        assert frame.hwnd == hwnd and frame.pid == target.pid
        assert frame.source == "win32_printwindow" and frame.source_rect == tuple(win32gui.GetWindowRect(hwnd))
        assert 256 <= min(frame.image_size) <= max(frame.image_size) <= 1568
        assert frame.image_size[0] * frame.image_size[1] >= 78_400
        preview = Path(__file__).parents[1] / "runtime/architecture-owned-capture-preview.png"
        preview.write_bytes(frame.png)
    finally:
        backend.close()
        if hwnd and win32gui.IsWindow(hwnd):
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        if process.poll() is None:
            process.wait(timeout=5)
        pythoncom.CoUninitialize()
