"""Actual scoped capture and SendInput; a separate Win32 reader checks effects."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows pointer integration")
def test_owned_checkbox_uses_the_production_visual_binding_and_virtual_desktop_input(tmp_path):
    import pythoncom
    import win32gui

    from flowpilot.backend import WindowsBackend
    from flowpilot.capture import WindowTarget
    from flowpilot.config import Config
    from flowpilot.goals import GoalContext
    from flowpilot.models import AutomationError, StaleBinding
    from flowpilot.task_state import TaskProgress
    from flowpilot.visual_runtime import VisionPermissions, VisualRuntime
    from flowpilot.visual_targets import VisualDecision

    pythoncom.CoInitialize()
    title = "FlowPilot visual input fixture " + str(time.time_ns())
    process = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"), title],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    backend = WindowsBackend(Config(file_roots=(tmp_path,), runtime=tmp_path))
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
        left, top, _, _ = win32gui.GetWindowRect(hwnd)
        backend.native.input.moveTo(left + 30, top + 12)
        time.sleep(.2)  # Fixture setup: park away from the animated target.
        checkbox = win32gui.GetDlgItem(hwnd, 104)
        assert win32gui.SendMessage(checkbox, 0x00F0, 0, 0) == 0

        class KnownFixtureGrounder:
            """Only grounding is mocked; capture/identity/input are production."""

            def locate(self, frame, description, cancel):
                assert description == "Option"
                self.last_frame = frame
                x1, y1, x2, y2 = frame.source_rect
                left, top, right, bottom = frame.content_rect
                region = list(win32gui.GetWindowRect(checkbox))
                # Ground the visible checkbox glyph, not the oversized child
                # rectangle whose right edge overlaps this fixture's listbox.
                region[2] = min(region[2], region[0] + 26)
                box = ((left + (region[0] - x1) * (right - left) / (x2 - x1)) / frame.image_size[0],
                       (top + (region[1] - y1) * (bottom - top) / (y2 - y1)) / frame.image_size[1],
                       (left + (region[2] - x1) * (right - left) / (x2 - x1)) / frame.image_size[0],
                       (top + (region[3] - y1) * (bottom - top) / (y2 - y1)) / frame.image_size[1])
                return VisualDecision(frame.frame_id, True, False, box, .99, .99, "fixture-grounding-only")

        permissions = VisionPermissions()
        permissions.grant(WindowTarget.bind(hwnd), allow_export=True)
        router = VisualRuntime(KnownFixtureGrounder(), permissions)
        backend.visual_runtime = router
        try:
            cancel = threading.Event()
            context = GoalContext.from_text("Click Option")
            action = router.discover(context, backend.observe("Option"), TaskProgress.from_goal(context), cancel)
            try:
                backend.validate(action)
            except StaleBinding:
                # Real desktop input may arrive during initial helper startup.
                # It must not silently inherit the old visual authority.
                assert win32gui.SendMessage(checkbox, 0x00F0, 0, 0) == 0
            # Explicit owned-fixture approval hands focus/input back only after
            # the same current pixels and identity have been revalidated.
            backend.approval_completed(action, cancel)
            backend.validate(action)
            receipt = backend.execute(action, cancel)
            assert receipt.verified and receipt.effect_verified is False
            assert receipt.evidence_class == "model_visual"
            for _ in range(30):
                if win32gui.SendMessage(checkbox, 0x00F0, 0, 0) == 1:
                    break
                time.sleep(.05)
            assert win32gui.SendMessage(checkbox, 0x00F0, 0, 0) == 1
            with pytest.raises(AutomationError, match="dispatched|replay"):
                backend.execute(action, cancel)
            assert win32gui.SendMessage(checkbox, 0x00F0, 0, 0) == 1
        finally:
            router.close()
    finally:
        backend.close()
        if hwnd and win32gui.IsWindow(hwnd):
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        if process.poll() is None:
            process.wait(timeout=5)
        pythoncom.CoUninitialize()
