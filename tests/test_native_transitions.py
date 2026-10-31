from types import SimpleNamespace

from flowpilot.models import Action
from flowpilot.native import NativeDesktop


def desktop(monkeypatch, dialog_pid=20):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 20 if hwnd == 10 else dialog_pid))
    native = NativeDesktop.__new__(NativeDesktop)
    foreground = [10]
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: foreground[0], GetClassName=lambda hwnd: "#32770" if hwnd == 11 else "MainWindow", GetWindowText=lambda hwnd: "Test")
    native.ensure_safe = lambda hwnd: None
    native.focus = lambda hwnd: None
    native.fingerprint = lambda hwnd: ("unchanged",)
    native.calls = []
    control = SimpleNamespace(invoke=lambda: (native.calls.append("invoke"), foreground.__setitem__(0, 11)))
    native.control = lambda args, hwnd: control
    monkeypatch.setattr("flowpilot.native.time.sleep", lambda seconds: None)
    return native


def test_new_same_process_common_dialog_verifies_single_click(monkeypatch):
    native = desktop(monkeypatch)
    result = native.click(Action("a", "click", {}, "Add project", 10))
    assert result.verified and native.calls == ["invoke"]
    assert native.target == 11
    assert result.operation == "invoke" and result.effect_verified is False
    assert result.evidence == {"dialog_hwnd": 11}


def test_unrelated_dialog_never_verifies_the_click(monkeypatch):
    native = desktop(monkeypatch, dialog_pid=30)
    result = native.click(Action("a", "click", {}, "Add project", 10))
    assert not result.verified and native.calls == ["invoke"]


def test_same_process_ownerless_picker_becomes_the_observed_target(monkeypatch):
    native = desktop(monkeypatch)
    native.gui.GetForegroundWindow = lambda: 11
    native.windows = lambda: [{"hwnd": 10}, {"hwnd": 11, "owner": 0}]
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(wrapper_object=lambda: SimpleNamespace(descendants=lambda: [])))
    assert native.observe().foreground == 11 and native.target == 11


def test_loading_app_hands_observation_to_its_real_foreground_window(monkeypatch):
    native = desktop(monkeypatch)
    native.gui.GetForegroundWindow = lambda: 12
    native._launch_pending_app = SimpleNamespace(id='acme', kind='exe', process_names=('acme.exe',))
    native.windows = lambda: [
        {'hwnd': 10, 'title': 'Bootstrap', 'process': 'acme.exe'},
        {'hwnd': 12, 'title': 'Workspace', 'process': 'acme.exe'},
    ]
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [])))
    observation = native.observe()
    assert observation.foreground == 12 and native.target == 12


def test_loading_app_never_hands_off_to_an_unrelated_foreground_process(monkeypatch):
    native = desktop(monkeypatch)
    native.gui.GetForegroundWindow = lambda: 12
    native._launch_pending_app = SimpleNamespace(id='acme', kind='exe', process_names=('acme.exe',))
    native.windows = lambda: [
        {'hwnd': 10, 'title': 'Bootstrap', 'process': 'acme.exe'},
        {'hwnd': 12, 'title': 'Other', 'process': 'other.exe'},
    ]
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [])))
    assert native.observe().foreground == 10 and native.target == 10


def test_launch_handoff_ends_when_client_controls_load_and_preserves_target(monkeypatch):
    native = desktop(monkeypatch)
    foreground = [12]
    native.gui.GetForegroundWindow = lambda: foreground[0]
    native._launch_pending_app = SimpleNamespace(id="acme", kind="exe", process_names=("acme.exe",))
    native.windows = lambda: [
        {"hwnd": hwnd, "title": "Workspace", "process": "acme.exe"} for hwnd in (10, 12, 13)
    ]
    pane = SimpleNamespace(element_info=SimpleNamespace(control_type="Pane"))
    button = SimpleNamespace(
        is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: pane,
        element_info=SimpleNamespace(control_type="Button", name="New", runtime_id=[1]),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=20))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [button])))
    assert native.observe().foreground == 12
    assert native._launch_pending_app is None
    foreground[0] = 13
    assert native.observe().foreground == 12


def test_pending_launch_does_not_handoff_to_owned_or_cloaked_windows(monkeypatch):
    native = desktop(monkeypatch)
    native.gui.GetForegroundWindow = lambda: 12
    native._launch_pending_app = SimpleNamespace(id="acme", kind="exe", process_names=("acme.exe",))
    secondary = {"hwnd": 12, "title": "Other", "process": "acme.exe", "owner": 10}
    native.windows = lambda: [
        {"hwnd": 10, "title": "Bootstrap", "process": "acme.exe"}, secondary]
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [])))
    assert native.observe().foreground == 10
    secondary.update(owner=0, cloaked=True)
    assert native.observe().foreground == 10
