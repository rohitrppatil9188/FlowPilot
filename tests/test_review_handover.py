import os
import threading
import time
from types import SimpleNamespace

import pytest

from flowpilot.models import StaleBinding


def fixture(monkeypatch):
    import win32process

    state = {"foreground": 90}
    calls = []
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, os.getpid() if hwnd == 90 else 44))
    native = SimpleNamespace(
        gui=SimpleNamespace(GetForegroundWindow=lambda: state["foreground"],
                            GetWindowText=lambda hwnd: "FlowPilot · Voice desktop control" if hwnd == 90 else "Owned app"),
        ensure_safe=lambda hwnd: None, control=lambda meta, hwnd: calls.append("rebind"))
    def focus(hwnd, guard):
        guard()
        calls.append("focus")
        state["foreground"] = hwnd
        guard()
    native.focus = focus
    request = {"hwnd": 10, "pid": 44, "title": "Owned app", "owner_pid": os.getpid(),
               "review_foreground": 90, "control": {"runtime_id": [4]}}
    return native, request, state, calls


def handover(native, request):
    from flowpilot.native_operations import focus_reviewed

    return focus_reviewed(native, request, threading.Event(), time.monotonic_ns() + 1_000_000_000)


def test_review_can_release_the_controller_foreground_to_the_same_fresh_control(monkeypatch):
    native, request, state, calls = fixture(monkeypatch)
    assert handover(native, request)["focused"]
    assert state["foreground"] == 10 and calls == ["rebind", "focus", "rebind"]


def test_foreign_foreground_cannot_be_treated_as_review_handover(monkeypatch):
    native, request, state, calls = fixture(monkeypatch)
    state["foreground"] = 88
    with pytest.raises(StaleBinding):
        handover(native, request)
    assert calls == []


def test_takeover_during_focus_acquisition_stops_before_another_focus_attempt(monkeypatch):
    native, request, state, calls = fixture(monkeypatch)
    def focus(hwnd, guard):
        guard()
        state["foreground"] = 88
        guard()
        calls.append("focus")
    native.focus = focus
    with pytest.raises(StaleBinding):
        handover(native, request)
    assert calls == ["rebind"]
