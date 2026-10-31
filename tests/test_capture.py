import threading
import time
from dataclasses import replace

import pytest

from flowpilot.models import AutomationError, Cancelled


def test_window_capture_is_denied_without_an_explicit_local_capture_scope():
    from flowpilot.capture import CaptureService, WindowTarget

    target = WindowTarget(10, 20, 1.0, (0, 0, 500, 300), "Owned fixture")
    with CaptureService() as capture:
        with pytest.raises(AutomationError, match="scope|permi|capture"):
            capture.capture_window(target, threading.Event())


def test_cancellation_is_checked_before_any_capture_worker_is_started():
    from flowpilot.capture import CaptureService, WindowTarget

    target = WindowTarget(10, 20, 1.0, (0, 0, 500, 300), "Owned fixture")
    cancel = threading.Event()
    cancel.set()
    with CaptureService(allowed_targets=(target,)) as capture:
        with pytest.raises(Cancelled):
            capture.capture_window(target, cancel)
        assert capture.worker.generation == ""


def test_handle_reuse_does_not_inherit_capture_permission():
    from flowpilot.capture import CaptureService, WindowTarget

    target = WindowTarget(10, 20, 1.0, (0, 0, 500, 300), "Owned fixture")
    with CaptureService(allowed_targets=(target,)) as capture:
        for changed in (replace(target, pid=99), replace(target, process_created=2.0)):
            with pytest.raises(AutomationError, match="scope|permi|identity"):
                capture.capture_window(changed, threading.Event())


def test_native_capture_revalidates_process_and_geometry_before_grabbing(monkeypatch):
    import win32gui
    import win32process

    from flowpilot.capture import WindowTarget, capture_request

    calls = []
    monkeypatch.setattr(win32gui, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "IsWindowVisible", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(win32gui, "GetWindowRect", lambda hwnd: (0, 0, 500, 300))
    monkeypatch.setattr(win32gui, "GetWindowText", lambda hwnd: "Owned fixture")
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 99))
    monkeypatch.setattr("flowpilot.capture.print_window", lambda target: calls.append(target))
    target = WindowTarget(10, 20, 1.0, (0, 0, 500, 300), "Owned fixture")
    with pytest.raises(AutomationError, match="identity|process|changed"):
        capture_request("capture", {"target": target.public(), "owner_pid": 100},
                        threading.Event(), time.monotonic_ns() + 1_000_000_000)
    assert not calls
