import json
import threading
import tkinter as tk

import httpx

from flowpilot.config import Config
from flowpilot.jev import JevSelector
from flowpilot.models import Action, Observation
from flowpilot.ui import Palette


def test_native_field_binding_and_password_exclusion():
    from types import SimpleNamespace

    import pytest

    from flowpilot.models import AutomationError
    from flowpilot.native import NativeDesktop

    def control(rid, password=False):
        rect = SimpleNamespace(left=10, top=10, right=100, bottom=60)
        return SimpleNamespace(
            element_info=SimpleNamespace(
                runtime_id=[rid],
                name="Input",
                control_type="Edit",
                _element=SimpleNamespace(CurrentIsPassword=password),
            ),
            is_visible=lambda: True,
            is_enabled=lambda: True,
            rectangle=lambda: rect,
        )

    original, other = control(1), control(2)
    native = NativeDesktop.__new__(NativeDesktop)
    current = [original]
    window = SimpleNamespace(descendants=lambda: current)
    native.desktop = SimpleNamespace(window=lambda **k: SimpleNamespace(wrapper_object=lambda: window))
    metadata = native.editor_metadata(original)
    current[:] = [other]
    with pytest.raises(AutomationError, match="field changed"):
        native.bound_editor(1, metadata)
    current[:] = [control(1, password=True)]
    with pytest.raises(AutomationError, match="Password"):
        native.bound_editor(1, metadata)


def test_coordinate_guard_refuses_other_window():
    from types import SimpleNamespace

    import pytest

    from flowpilot.models import AutomationError
    from flowpilot.native import NativeDesktop

    native = NativeDesktop.__new__(NativeDesktop)
    native.gui = SimpleNamespace(WindowFromPoint=lambda xy: 2, GetAncestor=lambda h, k: h)
    with pytest.raises(AutomationError, match="different window"):
        native.guard_point(1, 20, 20)


def test_keyboard_focus_refuses_password_and_unknown():
    from types import SimpleNamespace

    import pytest

    from flowpilot.models import AutomationError
    from flowpilot.native import NativeDesktop

    focused = SimpleNamespace(
        has_keyboard_focus=lambda: True,
        is_visible=lambda: True,
        is_enabled=lambda: True,
        element_info=SimpleNamespace(_element=SimpleNamespace(CurrentIsPassword=True)),
    )
    window = SimpleNamespace(has_keyboard_focus=lambda: False, descendants=lambda: [focused])
    native = NativeDesktop.__new__(NativeDesktop)
    native.desktop = SimpleNamespace(window=lambda **k: SimpleNamespace(wrapper_object=lambda: window))
    with pytest.raises(AutomationError, match="Password"):
        native.focused_control(1)
    focused.element_info._element = SimpleNamespace()
    with pytest.raises(AutomationError, match="Password status"):
        native.focused_control(1)


def test_jev_never_receives_text_payload():
    captured = []

    def handle(req):
        captured.append(req.content.decode())
        return httpx.Response(
            200,
            json={
                "model": "test",
                "answers": {
                    "action": {
                        "type": "choice",
                        "choice": "a",
                        "confidence": 0.9,
                        "probabilities": {"a": 0.95, "stop": 0.05},
                    }
                },
            },
        )

    s = JevSelector("key", client=httpx.Client(transport=httpx.MockTransport(handle)))
    action = Action(
        "a", "type_text", {"text": "private-secret-value"}, "Write private-secret-value into Notepad"
    )
    s.select("type_text " + json.dumps(dict(action.args)), Observation(), [action], threading.Event())
    assert "private-secret-value" not in captured[0]


def test_confirmation_is_nonblocking_and_cancel_closes_it(monkeypatch, tk_root):
    from tkinter import messagebox

    def fail(*a, **k):
        raise AssertionError("Blocking message box prevents cancellation processing")

    monkeypatch.setattr(messagebox, "askyesno", fail)
    root = tk.Toplevel(tk_root)
    app = Palette(root, Config(selector="deterministic"), start_worker=False, register_hotkeys=False)
    request = {
        "action": Action("a", "delete", {"path": "D:/Local/test.txt"}, "Delete test.txt"),
        "reason": "Recycle file?",
        "done": threading.Event(),
        "approved": False,
    }
    try:
        app.consume({"status": "confirm_request", "request": request})
        assert app.pending is request and not request["done"].is_set()
        app.cancel_command()
        assert request["done"].is_set() and not request["approved"]
    finally:
        app.close()
