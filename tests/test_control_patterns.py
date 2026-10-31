import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import Action, Cancelled
from flowpilot.native import NativeDesktop


def selection_native(monkeypatch, selected=False, effective=True):
    native = NativeDesktop.__new__(NativeDesktop)
    calls = []
    pattern = SimpleNamespace(CurrentIsSelected=selected)

    def select():
        calls.append("select")
        if effective:
            pattern.CurrentIsSelected = True

    pattern.Select = select
    control = SimpleNamespace(element_info=SimpleNamespace(control_type="ListItem", name="Choice"), iface_selection_item=pattern, invoke=lambda: calls.append("invoke"))
    native.control = lambda args, hwnd: control
    native.focus = lambda hwnd: None
    native.fingerprint = lambda hwnd: ("unrelated clock changed", len(calls))
    native.foreground_dialog = lambda hwnd: 0
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    return native, calls


def test_list_selection_uses_pattern_and_reads_selected_state(monkeypatch):
    native, calls = selection_native(monkeypatch)
    result = native.click(Action("a", "click", {"label": "Choice"}, "Select Choice", 10))
    assert result.verified and calls == ["select"]


def test_failed_selection_is_not_verified_by_unrelated_fingerprint(monkeypatch):
    native, calls = selection_native(monkeypatch, effective=False)
    result = native.click(Action("a", "click", {"label": "Choice"}, "Select Choice", 10))
    assert not result.verified and calls == ["select"]


def test_already_selected_item_is_idempotent(monkeypatch):
    native, calls = selection_native(monkeypatch, selected=True)
    result = native.click(Action("a", "click", {"label": "Choice"}, "Select Choice", 10))
    assert result.verified and not calls


def test_cancelled_native_click_dispatches_no_input(monkeypatch):
    native, calls = selection_native(monkeypatch)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        native.click(Action("a", "click", {"label": "Choice"}, "Select Choice", 10), cancel)
    assert not calls
