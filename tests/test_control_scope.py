from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Intent, Observation
from flowpilot.native import NativeDesktop
from flowpilot.parser import CommandParser


def node(name, kind="Group", parent=None):
    return SimpleNamespace(element_info=SimpleNamespace(name=name, control_type=kind), parent=lambda: parent)


def test_scoped_click_parses_without_losing_exact_labels():
    step = CommandParser().parse('Click "New session" in "Recent sessions"').steps[0]
    assert step.kind == "click" and dict(step.args) == {"label": "New session", "scope": "Recent sessions"}


def test_context_excludes_document_body_and_retains_named_container():
    document = node("private document body", "Document")
    group = node("Recent sessions", parent=document)
    control = node("New session", "Button", group)
    assert NativeDesktop.control_context(control) == [{"name": "Recent sessions", "type": "Group"}]


def test_scoped_click_binds_only_the_requested_container(monkeypatch):
    import win32process

    from flowpilot.backend import WindowsBackend

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 1))
    backend = WindowsBackend.__new__(WindowsBackend)
    group_a, group_b = node("Project A"), node("Project B")
    controls = {1: node("New session", "Button", group_a), 2: node("New session", "Button", group_b)}
    backend.native = SimpleNamespace(
        control=lambda meta, hwnd: controls[meta["runtime_id"][0]],
        control_context=NativeDesktop.control_context,
        gui=SimpleNamespace(GetWindowText=lambda hwnd: "Workspace"),
    )
    metadata = [{"name": "New session", "type": "Button", "runtime_id": [i], "rect": [0, i, 10, i + 1]} for i in (1, 2)]
    actions = backend.candidates(Intent("click", {"label": "New session", "scope": "Project B"}), Observation(10, "Workspace", controls=metadata))
    assert len(actions) == 1 and actions[0].args["runtime_id"] == [2]
    assert "Project B" in actions[0].description


def test_control_moved_to_different_container_is_rejected():
    old, new = node("Project A"), node("Project B")
    rect = SimpleNamespace(left=0, top=0, right=10, bottom=10)
    control = node("New session", "Button", new)
    control.element_info.runtime_id = [1]
    control.rectangle = lambda: rect
    control.is_visible = control.is_enabled = lambda: True
    native = NativeDesktop.__new__(NativeDesktop)
    native.ensure_safe = lambda hwnd: None
    window = SimpleNamespace(descendants=lambda: [control])
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(wrapper_object=lambda: window))
    with pytest.raises(AutomationError, match="Control changed"):
        native.control({"runtime_id": [1], "name": "New session", "rect": [0, 0, 10, 10], "_scope_context": NativeDesktop.control_context(node("New session", "Button", old))}, 10)
