"""Offline adversarial regressions for the capability continuation review."""

import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import Action, AutomationError, Cancelled
from flowpilot.native import NativeDesktop


def test_selection_receipt_cannot_come_from_replaced_control(monkeypatch):
    native = NativeDesktop.__new__(NativeDesktop)
    selected = SimpleNamespace(CurrentIsSelected=False)
    detached = False

    def select():
        nonlocal detached
        selected.CurrentIsSelected = True
        detached = True

    selected.Select = select
    old = SimpleNamespace(element_info=SimpleNamespace(control_type="ListItem"), iface_selection_item=selected)

    def current(args, hwnd):
        if detached:
            raise AutomationError("Control changed after selection")
        return old

    native.control = current
    native.focus = lambda hwnd: None
    native.fingerprint = lambda hwnd: "unchanged"
    native.foreground_dialog = lambda hwnd: 0
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    try:
        result = native.click(Action("a", "click", {"label": "Choice"}, "Select Choice", 10))
    except AutomationError:
        return
    assert not result.verified


def test_ocr_cancellation_during_reobservation_dispatches_no_click():
    native = NativeDesktop.__new__(NativeDesktop)
    cancel, clicks = threading.Event(), []

    def find(label, rect):
        cancel.set()
        return [{"x": 4, "y": 5}]

    native.vision = SimpleNamespace(find_text=find)
    native.input = SimpleNamespace(click=lambda *args, **kwargs: clicks.append((args, kwargs)))
    native.focus = lambda hwnd: None
    native.fingerprint = lambda hwnd: "unchanged"
    native.guard_point = lambda *args: None
    action = Action("a", "click", {"ocr": True, "label": "Choice", "rect": [0, 0, 10, 10], "x": 4, "y": 5}, "Click Choice", 10)
    with pytest.raises(Cancelled):
        native.click(action, cancel)
    assert not clicks
