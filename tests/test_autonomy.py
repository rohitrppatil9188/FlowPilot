from types import SimpleNamespace

import pytest

from flowpilot.models import Action, AutomationError, Observation
from flowpilot.native import NativeDesktop
from flowpilot.parser import CommandParser
from flowpilot.policy import confirmation_reason


def test_routine_navigation_and_bound_empty_input_do_not_prompt():
    for kind, args in (
        ("scroll", {"amount": -3}),
        ("type_text", {"_auto_input_empty": True, "text": "Hello"}),
        ("close_window", {"_clean_close": "bound-clean-state"}),
        ("close_window", {"_already_closed": True}),
        ("click", {"_navigation_select": True}),
    ):
        assert confirmation_reason(Action("a", kind, args, "fixture")) is None


def test_unknown_or_modified_operations_still_prompt():
    for kind in ("delete", "rename", "close_window", "click", "type_text", "keys", "browser_click"):
        assert confirmation_reason(Action("a", kind, {}, "fixture"))


def native_with_tabs(monkeypatch, names, title="Untitled - Notepad"):
    import flowpilot.native as module

    native = NativeDesktop.__new__(NativeDesktop)
    native.ensure_safe = lambda hwnd: None
    native.gui = SimpleNamespace(GetWindowText=lambda hwnd: title)
    tabs = [
        SimpleNamespace(element_info=SimpleNamespace(name=name, runtime_id=(1, i + 1)))
        for i, name in enumerate(names)
    ]
    native.desktop = SimpleNamespace(
        window=lambda **kw: SimpleNamespace(
            wrapper_object=lambda: SimpleNamespace(descendants=lambda **kw: tabs)
        )
    )
    monkeypatch.setattr(module, "process_name", lambda hwnd: "notepad.exe")
    return native


def test_clean_close_checks_every_notepad_tab_not_only_active_editor(monkeypatch):
    native = native_with_tabs(monkeypatch, ["Untitled. Unmodified.", "Notes. Modified."])
    assert native.clean_close_state(10) is None
    native = native_with_tabs(monkeypatch, ["Untitled. Unmodified.", "Saved. Unmodified."])
    assert native.clean_close_state(10)


@pytest.mark.parametrize(
    "names,title",
    [
        ([], "Untitled - Notepad"),
        (["Untitled"], "Untitled - Notepad"),
        (["Untitled. Unmodified."], "*Untitled - Notepad"),
    ],
)
def test_unknown_dirty_or_unavailable_close_state_needs_review(monkeypatch, names, title):
    assert native_with_tabs(monkeypatch, names, title).clean_close_state(10) is None


def test_empty_input_autonomy_cannot_overwrite_newly_typed_text():
    from flowpilot.backend import WindowsBackend

    backend = WindowsBackend.__new__(WindowsBackend)
    backend.native = SimpleNamespace(
        bound_editor=lambda *args: object(), read_text=lambda editor: "user draft"
    )
    action = Action("a", "type_text", {"_editor": {}, "_auto_input_empty": True}, "fixture")
    with pytest.raises(AutomationError, match="no longer empty"):
        backend.validate(action)


def test_clean_close_state_change_requires_new_review(monkeypatch):
    import win32process

    from flowpilot.backend import WindowsBackend

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 20))
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.native = SimpleNamespace(
        ensure_safe=lambda hwnd: None,
        gui=SimpleNamespace(GetWindowText=lambda hwnd: "Untitled - Notepad"),
        clean_close_state=lambda hwnd: "new-modified-state",
    )
    action = Action(
        "a",
        "close_window",
        {
            "_pid": 20,
            "_title": "Untitled - Notepad",
            "_clean_close": "original-state",
        },
        "fixture",
        10,
    )
    with pytest.raises(AutomationError, match="Unsaved|changed"):
        backend.validate(action)


def test_already_closed_known_app_is_verified_noop(tmp_path):
    import threading

    from flowpilot.apps import AppCatalog, InstalledApp
    from flowpilot.backend import WindowsBackend

    executable = tmp_path / "notes.exe"
    executable.write_bytes(b"fixture")
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.apps = AppCatalog(lambda: [InstalledApp("notes", "Study Notes", "exe", str(executable))])
    backend.native = SimpleNamespace(target=0, windows=lambda: [])
    actions = backend.candidates(CommandParser().parse("Close Study Notes").steps[0], Observation())
    assert len(actions) == 1 and actions[0].args["_already_closed"]
    backend.validate(actions[0])
    assert backend.execute(actions[0], threading.Event()).verified
    backend.native.windows = lambda: [{"hwnd": 42, "process": "notes.exe", "executable": str(executable)}]
    with pytest.raises(AutomationError, match="opened|appeared"):
        backend.validate(actions[0])
