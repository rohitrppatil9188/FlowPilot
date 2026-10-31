import threading
from types import SimpleNamespace

import pytest

from flowpilot.native import NativeDesktop, window_matches_app


def test_store_application_matches_its_exact_windows_app_id():
    app = SimpleNamespace(
        kind="appsfolder",
        target="Microsoft.WindowsCalculator_abc!App",
        process_names=("calculatorapp.exe",),
        title_tokens=("calculator",),
    )
    assert window_matches_app(app, {"app_id": app.target, "process": "applicationframehost.exe"})
    assert not window_matches_app(
        app, {"app_id": "Other!App", "process": "applicationframehost.exe", "title": "Calculator"}
    )


def test_generic_installed_executable_matches_process_without_title_assumptions():
    app = SimpleNamespace(
        kind="exe", target="D:/Apps/custom.exe", process_names=("custom.exe",), title_tokens=()
    )
    assert window_matches_app(app, {"app_id": "", "process": "custom.exe", "title": "Project - Editor"})
    assert not window_matches_app(app, {"process": "chrome.exe", "title": "custom.exe"})


def test_browser_app_never_matches_another_window_with_the_same_process():
    app = SimpleNamespace(kind="appsfolder", target="Chrome._crx.test", process_names=("chrome.exe",))
    assert window_matches_app(app, {"app_id": app.target, "process": "chrome.exe"})
    assert not window_matches_app(app, {"app_id": "Chrome", "process": "chrome.exe"})
    assert not window_matches_app(app, {"app_id": "", "process": "chrome.exe"})


def test_registered_shortcut_uses_its_app_id_before_shared_process_name():
    app = SimpleNamespace(
        kind="shortcut",
        target="D:/Apps/test.lnk",
        process_names=("chrome.exe",),
        shortcut=SimpleNamespace(app_id="Chrome._crx.test"),
    )
    assert not window_matches_app(app, {"app_id": "Chrome._crx.other", "process": "chrome.exe"})


def test_launch_verification_refuses_minimized_cloaked_and_zero_size_frames(monkeypatch):
    import flowpilot.native as module

    native = NativeDesktop.__new__(NativeDesktop)
    state = {"iconic": False, "cloaked": False, "rect": (10, 10, 600, 400),
             "client": (0, 0, 590, 390), "extended_style": 0}
    native.gui = SimpleNamespace(
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsIconic=lambda h: state["iconic"],
        GetWindowRect=lambda h: state["rect"],
        GetClientRect=lambda h: state["client"],
        GetWindowLong=lambda h, index: state["extended_style"],
        GetForegroundWindow=lambda: 5,
    )
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: state["cloaked"])
    assert native.window_ready(5)
    state["iconic"] = True
    assert not native.window_ready(5)
    state["iconic"] = False
    state["cloaked"] = True
    assert not native.window_ready(5)
    state["cloaked"] = False
    state["rect"] = (0, 0, 0, 0)
    assert not native.window_ready(5)


@pytest.mark.parametrize("client,extended_style", [((0, 0, 0, 0), 0), ((0, 0, 300, 200), 0x08000000)])
def test_auxiliary_windows_are_not_action_targets_or_launch_receipts(monkeypatch, client, extended_style):
    import win32process

    import flowpilot.native as module

    native = NativeDesktop.__new__(NativeDesktop)
    native.gui = SimpleNamespace(
        EnumWindows=lambda callback, arg: [callback(hwnd, arg) for hwnd in (10, 11)],
        IsWindow=lambda hwnd: True, IsWindowVisible=lambda hwnd: True, IsIconic=lambda hwnd: False,
        GetForegroundWindow=lambda: 11, GetWindowText=lambda hwnd: "App" if hwnd == 10 else "Auxiliary",
        GetWindow=lambda hwnd, flag: 0, GetWindowRect=lambda hwnd: (0, 0, 314, 214),
        GetClientRect=lambda hwnd: (0, 0, 300, 200) if hwnd == 10 else client,
        GetWindowLong=lambda hwnd, index: 0 if hwnd == 10 else extended_style,
    )
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 999999))
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: False)
    monkeypatch.setattr(module, "window_app_id", lambda hwnd: "com.unfamiliar.app")
    monkeypatch.setattr(module, "process_name", lambda hwnd: "unfamiliar.exe")
    monkeypatch.setattr(module, "process_executable", lambda hwnd: "D:/Apps/unfamiliar.exe")
    assert [window["hwnd"] for window in native.windows()] == [10]
    assert not native.window_ready(11)


def test_store_window_uses_process_identity_when_window_property_is_empty(monkeypatch):
    from types import SimpleNamespace

    from win32com.propsys import propsys

    from flowpilot import native

    store = SimpleNamespace(GetValue=lambda key: SimpleNamespace(GetValue=lambda: ""))
    monkeypatch.setattr(propsys, "SHGetPropertyStoreForWindow", lambda hwnd: store)
    monkeypatch.setattr(native, "process_application_id", lambda hwnd: "com.acme.package!App", raising=False)
    assert native.window_app_id(10) == "com.acme.package!App"


def test_explicit_window_app_id_is_preferred_over_shared_process_identity(monkeypatch):
    from types import SimpleNamespace

    from win32com.propsys import propsys

    from flowpilot import native

    store = SimpleNamespace(GetValue=lambda key: SimpleNamespace(GetValue=lambda: "Chrome._crx.acme"))
    monkeypatch.setattr(propsys, "SHGetPropertyStoreForWindow", lambda hwnd: store)
    monkeypatch.setattr(native, "process_application_id", lambda hwnd: "com.acme.package!App", raising=False)
    assert native.window_app_id(10) == "Chrome._crx.acme"


def app_fixture(monkeypatch, windows):
    import flowpilot.native as module

    native = NativeDesktop.__new__(NativeDesktop)
    foreground, launches = [0], []
    native.target = 0
    native.windows = lambda: list(windows)
    native.focus = lambda hwnd: (foreground.__setitem__(0, hwnd), setattr(native, "target", hwnd))
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: foreground[0])
    native.window_ready = lambda hwnd: foreground[0] == hwnd
    native.input = SimpleNamespace(hotkey=lambda *keys: pytest.fail("Opening an app must not create extra blank windows"))
    catalog = SimpleNamespace(validate=lambda app: app, launch=lambda app, project: launches.append(app.id))
    app = SimpleNamespace(id="custom", name="Custom app", kind="exe", target="D:/Apps/custom.exe", process_names=("custom.exe",))
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: False)
    return native, catalog, app, launches


def test_three_app_opens_focus_existing_without_launch(monkeypatch):
    window = {"hwnd": 12, "process": "custom.exe", "title": "Custom", "owner": 0}
    native, catalog, app, launches = app_fixture(monkeypatch, [window])
    for _ in range(3):
        assert native.open_installed_app(app, catalog, None, threading.Event()).verified
    assert native.target == 12
    assert launches == []


def test_app_reuse_prefers_the_sequence_window_over_other_same_app_windows(monkeypatch):
    windows = [{"hwnd": hwnd, "process": "custom.exe", "title": "Custom", "owner": 0} for hwnd in (12, 13)]
    native, catalog, app, launches = app_fixture(monkeypatch, windows)
    native.target = 12
    assert native.open_installed_app(app, catalog, None, threading.Event()).verified
    assert native.target == 12
    assert launches == []


def test_cancelled_app_open_never_dispatches(monkeypatch):
    from flowpilot.models import Cancelled

    native, catalog, app, launches = app_fixture(monkeypatch, [])
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        native.open_installed_app(app, catalog, None, cancel)
    assert launches == []


def test_app_reuse_focus_failure_never_falls_back_to_launch(monkeypatch):
    from flowpilot.models import AutomationError

    native, catalog, app, launches = app_fixture(monkeypatch, [{"hwnd": 12, "process": "custom.exe", "title": "Custom", "owner": 0}])
    native.focus = lambda hwnd: (_ for _ in ()).throw(AutomationError("Could not focus"))
    with pytest.raises(AutomationError, match="focus"):
        native.open_installed_app(app, catalog, None, threading.Event())
    assert launches == []


def test_new_launch_tracks_catalog_identity_for_startup_window_handoff(monkeypatch):
    windows = []
    native, catalog, app, launches = app_fixture(monkeypatch, windows)

    def launch(entry, project):
        launches.append(entry.id)
        windows.append({"hwnd": 12, "process": "custom.exe", "title": "Bootstrap", "owner": 0})

    catalog.launch = launch
    assert native.open_installed_app(app, catalog, None, threading.Event()).verified
    assert launches == ["custom"]
    assert getattr(native, "_launch_pending_app", None) == app
