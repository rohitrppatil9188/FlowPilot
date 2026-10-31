"""A changed desktop is not a receipt for the requested control or value."""

from types import SimpleNamespace

from flowpilot.models import Action
from flowpilot.native import NativeDesktop


def test_discovered_control_after_800_nodes_can_be_freshly_rebound():
    native = object.__new__(NativeDesktop)
    native.ensure_safe = lambda hwnd: None
    rectangle = SimpleNamespace(left=1, top=2, right=30, bottom=40)
    controls = [SimpleNamespace(element_info=SimpleNamespace(runtime_id=[index]))
                for index in range(800)]
    target = SimpleNamespace(
        element_info=SimpleNamespace(runtime_id=[999], name="Experiment board", control_type="Button"),
        rectangle=lambda: rectangle, is_visible=lambda: True, is_enabled=lambda: True,
    )
    controls.append(target)
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: controls)))
    args = {"runtime_id": [999], "name": "Experiment board", "type": "Button",
            "rect": [1, 2, 30, 40]}
    assert native.control(args, 10) is target


def test_unrelated_fingerprint_change_cannot_verify_a_button_effect(monkeypatch):
    native = object.__new__(NativeDesktop)
    calls = []
    control = SimpleNamespace(element_info=SimpleNamespace(control_type="Button"),
                              invoke=lambda: calls.append("invoke"))
    native.focus = lambda hwnd: None
    native.control = lambda args, hwnd: control
    native.fingerprint = lambda hwnd: len(calls)
    native.foreground_dialog = lambda hwnd: 0
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    receipt = native.click(Action("a", "click", {"label": "Apply"}, "Apply", 10))
    assert calls == ["invoke"]
    assert receipt.verified and receipt.operation == "invoke"
    assert receipt.evidence_class == "operation" and receipt.effect_verified is False


def test_set_value_receipt_requires_exact_text_not_an_added_substring(monkeypatch):
    native = object.__new__(NativeDesktop)
    editor = SimpleNamespace(value="previous", set_focus=lambda: None,
                             has_keyboard_focus=lambda: True)
    editor.set_edit_text = lambda text: setattr(editor, "value", "unwanted prefix " + text)
    native.focus = lambda hwnd: None
    native.editor = lambda hwnd: editor
    native.check_password = lambda editor: None
    native.read_text = lambda editor: editor.value
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: 10)
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    receipt = native.type_text(10, "exact requested value")
    assert not receipt.verified


def test_exact_value_receipt_accepts_equivalent_windows_line_endings(monkeypatch):
    native = object.__new__(NativeDesktop)
    editor = SimpleNamespace(value="", set_focus=lambda: None, has_keyboard_focus=lambda: True)
    editor.set_edit_text = lambda text: setattr(editor, "value", text.replace("\n", "\r\n"))
    native.focus = lambda hwnd: None
    native.editor = lambda hwnd: editor
    native.check_password = lambda editor: None
    native.read_text = lambda editor: editor.value
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: 10)
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    assert native.type_text(10, "first\nsecond").verified
