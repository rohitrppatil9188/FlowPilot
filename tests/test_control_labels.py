from flowpilot.native import matching_controls
from flowpilot.parser import CommandParser


def test_visible_control_labels_ignore_accessibility_punctuation_and_shortcuts():
    controls = [{"name": "Save As…\tCtrl+Shift+S"}, {"name": "&File"}, {"name": "Save a copy"}]
    assert matching_controls("file", controls) == [controls[1]]
    assert matching_controls("Save As", controls) == [controls[0]]
    assert matching_controls("Save", [{"name": "Save"}, {"name": "Save As"}]) == [{"name": "Save"}]


def test_any_application_can_fill_a_named_native_field():
    step = CommandParser().parse('Fill "Search" with "a phrase"').steps[0]
    assert step.kind == "fill_field" and step.args == {"label": "Search", "text": "a phrase"}


def test_control_without_invoke_pattern_uses_guarded_mouse_fallback():
    from types import SimpleNamespace

    from pywinauto.uia_defines import NoPatternInterfaceError

    from flowpilot.models import Action
    from flowpilot.native import NativeDesktop

    clicked = []
    native = NativeDesktop.__new__(NativeDesktop)
    native.focus = lambda hwnd: None
    native.foreground_dialog = lambda hwnd: 0
    native.fingerprint = lambda hwnd: bool(clicked)
    native.guard_point = lambda hwnd, x, y: clicked.append("guarded")

    def unsupported():
        raise NoPatternInterfaceError()

    control = SimpleNamespace(
        invoke=unsupported,
        rectangle=lambda: SimpleNamespace(left=20, top=20, right=100, bottom=100),
        click_input=lambda: clicked.append("clicked"),
    )
    native.control = lambda args, hwnd: control
    result = native.click(Action("a", "click", {"label": "Check"}, "Click Check", 10))
    assert clicked == ["guarded", "clicked"]
    assert not result.verified  # An unrelated fingerprint change is not a semantic receipt.


def test_text_input_never_pastes_before_the_bound_editor_has_focus(monkeypatch):
    from types import SimpleNamespace

    from flowpilot.native import NativeDesktop

    monkeypatch.setattr("flowpilot.native.time.sleep", lambda delay: None)
    native = NativeDesktop.__new__(NativeDesktop)
    pasted = []
    editor = SimpleNamespace(set_focus=lambda: None, has_keyboard_focus=lambda: False)
    native.focus = lambda hwnd: None
    native.editor = lambda hwnd: editor
    native.check_password = lambda field: None
    native.read_text = lambda field: ""
    native.paste = lambda text, *args: pasted.append(text)
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: 10)
    result = native.type_text(10, "Hello World")
    assert not result.verified and not pasted


def test_refused_paste_restores_text_clipboard_without_sending_keys(monkeypatch):
    from types import SimpleNamespace

    import pytest
    import win32clipboard

    from flowpilot.models import AutomationError
    from flowpilot.native import NativeDesktop

    clipboard, keys = ["original clipboard"], []
    foreground = iter((10, 99))
    monkeypatch.setattr(win32clipboard, "OpenClipboard", lambda: None)
    monkeypatch.setattr(win32clipboard, "CloseClipboard", lambda: None)
    monkeypatch.setattr(win32clipboard, "EmptyClipboard", lambda: clipboard.__setitem__(0, ""))
    monkeypatch.setattr(win32clipboard, "IsClipboardFormatAvailable", lambda format: True)
    monkeypatch.setattr(win32clipboard, "GetClipboardData", lambda format: clipboard[0])
    monkeypatch.setattr(
        win32clipboard, "SetClipboardText", lambda value, format: clipboard.__setitem__(0, value)
    )
    native = NativeDesktop.__new__(NativeDesktop)
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: next(foreground))
    native.input = SimpleNamespace(hotkey=lambda *args: keys.append(args))
    editor = SimpleNamespace(has_keyboard_focus=lambda: True)
    with pytest.raises(AutomationError, match="lost focus"):
        native.paste("private payload", 10, editor)
    assert not keys and clipboard == ["original clipboard"]
