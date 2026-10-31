"""Regressions for Windows identity metadata and dormant package activation."""

import threading
from types import SimpleNamespace

import pytest

from flowpilot import native as module
from flowpilot.apps import AppCatalog, InstalledApp
from flowpilot.backend import WindowsBackend
from flowpilot.models import Action, AutomationError, Intent, Observation
from flowpilot.native import NativeDesktop


def packaged_app():
    return InstalledApp("registered", "Fixture", "appsfolder", "com.fixture_abcdefghijklm!App")


def dormant_frame(**changes):
    return {"hwnd": 91, "title": "Fixture", "owner": 0, "cloaked": True,
            "cloak_reason": 2, "on_current_desktop": True, "pid": 902,
            "class_name": "ApplicationFrameWindow", "app_id": packaged_app().target,
            "process": "framehost.exe", **changes}


def launch_fixture(monkeypatch, windows):
    desktop = NativeDesktop.__new__(NativeDesktop)
    desktop.target = 0
    desktop._app_windows = {}
    foreground = [0]
    launches, safety = [], []
    desktop.windows = lambda: list(windows)
    desktop.gui = SimpleNamespace(GetForegroundWindow=lambda: foreground[0])
    desktop.focus = lambda hwnd: (foreground.__setitem__(0, hwnd), setattr(desktop, "target", hwnd))
    desktop.ensure_safe = lambda hwnd: safety.append(hwnd)
    desktop.window_ready = lambda hwnd: foreground[0] == hwnd and not windows[0]["cloaked"]
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: windows[0]["cloaked"])

    def activate(app, project):
        launches.append(app.id)
        windows[:] = [{**windows[0], "cloaked": False, "cloak_reason": 0}]

    catalog = SimpleNamespace(validate=lambda app: app, launch=activate)
    return desktop, catalog, launches, safety


def test_registered_activation_can_restore_shell_cloaked_package_on_current_desktop(monkeypatch):
    desktop, catalog, launches, safety = launch_fixture(monkeypatch, [dormant_frame()])
    result = desktop.open_installed_app(packaged_app(), catalog, None, threading.Event())
    assert result.verified
    assert launches == ["registered"]
    assert safety == [91]
    assert desktop.target == 91


@pytest.mark.parametrize("changes", [
    {"on_current_desktop": False}, {"on_current_desktop": None}, {"owner": 88},
    {"class_name": "#32770"}, {"cloak_reason": 4}, {"cloak_reason": None},
    {"app_id": "com.other_abcdefghijklm!App"},
])
def test_dormant_activation_rejects_unproven_desktop_owner_and_identity(changes):
    assert not module.window_can_reactivate(packaged_app(), dormant_frame(**changes))


def test_window_main_eligibility_keeps_real_other_desktop_windows_out():
    assert not module.window_is_main(dormant_frame(cloaked=False, on_current_desktop=False))
    assert not module.window_is_main(dormant_frame(cloaked=False, owner=88))
    assert module.window_is_main(dormant_frame(cloaked=False, on_current_desktop=True))


def test_real_other_desktop_package_is_not_activated_or_focused(monkeypatch):
    desktop, catalog, launches, safety = launch_fixture(
        monkeypatch, [dormant_frame(on_current_desktop=False)])
    desktop.focus = lambda hwnd: pytest.fail("Another virtual desktop must not be focused")
    with pytest.raises(AutomationError, match="desktop"):
        desktop.open_installed_app(packaged_app(), catalog, None, threading.Event())
    assert launches == []
    assert safety == []


def test_activation_refuses_protected_dormant_package_before_dispatch(monkeypatch):
    desktop, catalog, launches, _ = launch_fixture(monkeypatch, [dormant_frame()])
    desktop.ensure_safe = lambda hwnd: (_ for _ in ()).throw(AutomationError("Elevated target"))
    with pytest.raises(AutomationError, match="Elevated"):
        desktop.open_installed_app(packaged_app(), catalog, None, threading.Event())
    assert launches == []


def test_app_scoped_window_snapshot_does_not_inspect_client_or_focus():
    app = packaged_app()
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.apps = SimpleNamespace(validate=lambda selected: selected)
    window = dormant_frame()
    backend.native = SimpleNamespace(windows=lambda: [window, {**window, "hwnd": 92, "app_id": "Other!App"}],
                                    observe=lambda: pytest.fail("Snapshot must not inspect UIA"))
    assert backend.app_windows(app) == [window]


def test_window_inventory_keeps_pid_class_and_desktop_evidence(monkeypatch):
    import win32process

    desktop = NativeDesktop.__new__(NativeDesktop)
    desktop.gui = SimpleNamespace(
        EnumWindows=lambda fn, arg: fn(91, arg), IsWindowVisible=lambda hwnd: True,
        GetWindowText=lambda hwnd: "Fixture", GetClientRect=lambda hwnd: (0, 0, 600, 400),
        GetWindowLong=lambda hwnd, flag: 0, GetWindow=lambda hwnd, flag: 0,
        GetClassName=lambda hwnd: "ApplicationFrameWindow")
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (100, 902))
    monkeypatch.setattr(module, "process_executable", lambda hwnd: "C:/fixture/framehost.exe")
    monkeypatch.setattr(module, "window_app_id", lambda hwnd: packaged_app().target)
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: True)
    monkeypatch.setattr(module, "window_cloak_reason", lambda hwnd: 2, raising=False)
    monkeypatch.setattr(module, "window_on_current_desktop", lambda hwnd: True, raising=False)
    monkeypatch.setattr(module, "shell_folder_windows", lambda: {}, raising=False)
    window = desktop.windows()[0]
    assert {key: window.get(key) for key in ("pid", "class_name", "cloak_reason", "on_current_desktop")} == {
        "pid": 902, "class_name": "ApplicationFrameWindow", "cloak_reason": 2, "on_current_desktop": True}


def namespace_catalog(tmp_path):
    executable = tmp_path / "folder-server.exe"
    executable.write_bytes(b"installed folder association handler")
    record = InstalledApp("shell-launcher", "Folder viewer", "appsfolder", "com.fixture.folderviewer",
                          shell_namespace="::{01234567-89ab-cdef-0123-456789abcdef}",
                          shell_handler_executable=str(executable))
    catalog = AppCatalog(lambda: [record])
    return catalog, catalog.snapshot()[0]


def test_exact_namespace_launch_binds_only_new_foreground_shell_folder(tmp_path):
    catalog, app = namespace_catalog(tmp_path)
    desktop = NativeDesktop.__new__(NativeDesktop)
    desktop.gui = SimpleNamespace(GetForegroundWindow=lambda: 51)
    window = {"hwnd": 51, "pid": 90, "owner": 0, "cloaked": False,
              "on_current_desktop": True, "app_id": "", "shell_folder": True,
              "executable": app.shell_handler_executable}
    bound = desktop._bind_shell_launch(app, {50}, [window])
    assert bound and module.window_matches_app(app, bound)
    assert not module.window_matches_app(app, window)
    assert catalog.validate(app) == app


@pytest.mark.parametrize("changes,previous", [
    ({}, {51}), ({"owner": 8}, set()), ({"cloaked": True}, set()),
    ({"on_current_desktop": False}, set()), ({"shell_folder": False}, set()),
    ({"app_id": "Chrome._crx.another"}, set()), ({"pid": 0}, set()),
])
def test_shell_launch_provenance_rejects_existing_auxiliary_and_conflicting_windows(tmp_path, changes, previous):
    _, app = namespace_catalog(tmp_path)
    desktop = NativeDesktop.__new__(NativeDesktop)
    desktop.gui = SimpleNamespace(GetForegroundWindow=lambda: 51)
    window = {"hwnd": 51, "pid": 90, "owner": 0, "cloaked": False,
              "on_current_desktop": True, "app_id": "", "shell_folder": True,
              "executable": app.shell_handler_executable, **changes}
    assert desktop._bind_shell_launch(app, previous, [window]) is None


def test_shell_namespace_discovery_does_not_invent_a_physical_executable(monkeypatch, tmp_path):
    from flowpilot import apps

    handler = tmp_path / "folder-server.exe"
    handler.write_bytes(b"folder handler")
    namespace = "::{01234567-89ab-cdef-0123-456789abcdef}"
    props = {"System.AppUserModel.ID": "com.fixture.folderviewer", "System.Link.TargetParsingPath": namespace}
    item = SimpleNamespace(Name="Folder viewer", Path="com.fixture.folderviewer",
                           ExtendedProperty=lambda key: props.get(key, ""))
    shell = SimpleNamespace(NameSpace=lambda name: SimpleNamespace(Items=lambda: [item]))
    monkeypatch.setattr(apps, "folder_handler_executable", lambda: str(handler), raising=False)
    record = apps._discover_apps_folder(shell)[0]
    assert record.executable == ""
    assert record.shell_namespace == namespace
    assert record.shell_handler_executable == str(handler)
    assert not module.window_matches_app(AppCatalog(lambda: [record]).snapshot()[0], {
        "app_id": "", "executable": str(handler), "process": handler.name, "shell_folder": True})


def test_backend_passes_mkdir_operation_into_exact_grant_resolution(tmp_path):
    from flowpilot.files import PathBoundary

    root = tmp_path / "ordinary"
    root.mkdir()
    destination = tmp_path / "one requested folder"
    boundary = PathBoundary([root])
    grant = boundary.authorize_mkdir(destination, task_id="shell-repair")
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.boundary = boundary.with_grants(task_id="shell-repair", grants=[grant])
    backend.native = SimpleNamespace(target=0)
    actions = backend.candidates(Intent("mkdir", {"path": str(destination)}), Observation())
    assert actions[0].args["path"] == str(destination)
    backend.validate(actions[0])
    with pytest.raises(PermissionError):
        backend.candidates(Intent("delete", {"path": str(destination)}), Observation())
    assert not destination.exists()


def test_folder_requirement_reads_current_shell_location_without_client_observation(tmp_path):
    expected, other = tmp_path / "expected", tmp_path / "other"
    expected.mkdir()
    other.mkdir()
    backend = WindowsBackend.__new__(WindowsBackend)
    window = {"hwnd": 51, "pid": 90, "owner": 0, "cloaked": False,
              "on_current_desktop": True, "shell_folder": True, "folder_path": str(expected)}
    backend.native = SimpleNamespace(target=51, windows=lambda: [window], window_ready=lambda hwnd: True)
    requirement = SimpleNamespace(kind="open_path", expected=str(expected), binding={"args": {}, "hwnd": 0})
    assert backend.read_requirement(requirement)
    window["folder_path"] = str(other)
    assert not backend.read_requirement(requirement)


def close_fixture(monkeypatch):
    import win32process

    backend = WindowsBackend.__new__(WindowsBackend)
    state = {"open": True, "foreground": 51, "pid": 90}
    posts = []

    def post(hwnd, message, wparam, lparam):
        posts.append((hwnd, message))
        state["open"] = False

    backend.native = SimpleNamespace(target=51, focus=lambda hwnd: None,
        ensure_safe=lambda hwnd: None, clean_close_state=lambda hwnd: "clean",
        gui=SimpleNamespace(PostMessage=post, IsWindow=lambda hwnd: state["open"],
            GetForegroundWindow=lambda: state["foreground"], GetWindowText=lambda hwnd: "Fixture"))
    backend.uia = SimpleNamespace(call=lambda *args, **kwargs: pytest.fail("Close must not use UIA Invoke"))
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (100, state["pid"]))
    action = Action("close", "close_window", {"_pid": 90, "_title": "Fixture"}, "Close", 51)
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: False)
    return backend, state, posts, action, cancel


def test_close_receipt_verifies_window_absence_without_rebinding_destroyed_control(monkeypatch):
    backend, _, posts, action, cancel = close_fixture(monkeypatch)
    receipt = backend.execute(action, cancel)
    assert receipt.verified and receipt.effect_verified is True
    assert receipt.operation == "close_window"
    assert posts == [(51, 0x0010)]
    assert backend.native.target == 0


def test_close_refuses_foreground_takeover_before_request(monkeypatch):
    backend, state, posts, action, cancel = close_fixture(monkeypatch)
    backend.native.focus = lambda hwnd: state.update(foreground=99)
    with pytest.raises(AutomationError, match="foreground|Foreground"):
        backend.execute(action, cancel)
    assert posts == []


def test_close_revalidates_process_after_focus_before_request(monkeypatch):
    backend, state, posts, action, cancel = close_fixture(monkeypatch)
    backend.native.focus = lambda hwnd: state.update(pid=900)
    with pytest.raises(AutomationError, match="process"):
        backend.execute(action, cancel)
    assert posts == []


def test_registered_namespace_open_binds_new_window_after_one_launch(monkeypatch, tmp_path):
    _, app = namespace_catalog(tmp_path)
    desktop = NativeDesktop.__new__(NativeDesktop)
    windows, foreground, launches = [], [0], []
    desktop.target = 0
    desktop.gui = SimpleNamespace(GetForegroundWindow=lambda: foreground[0])
    desktop.windows = lambda: [desktop.with_launch_identity(window) for window in windows]
    desktop.focus = lambda hwnd: setattr(desktop, "target", hwnd)
    desktop.window_ready = lambda hwnd: foreground[0] == hwnd
    monkeypatch.setattr(module, "window_cloaked", lambda hwnd: False)

    def launch(selected, project):
        launches.append(selected.id)
        foreground[0] = 51
        windows.append({"hwnd": 51, "pid": 90, "title": "Dynamic folder title", "owner": 0,
                        "cloaked": False, "on_current_desktop": True, "app_id": "", "shell_folder": True,
                        "executable": app.shell_handler_executable})

    catalog = SimpleNamespace(validate=lambda selected: selected, launch=launch)
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: False)
    assert desktop.open_installed_app(app, catalog, None, cancel).verified
    assert launches == [app.id]
    assert module.window_matches_app(app, desktop.windows()[0])
    windows[0]["pid"] = 900
    assert not module.window_matches_app(app, desktop.windows()[0])


def test_minimized_main_window_keeps_identity_when_windows_reports_zero_client_size():
    desktop = NativeDesktop.__new__(NativeDesktop)
    state = {"iconic": True, "style": 0, "normal": (10, 10, 800, 600)}
    desktop.gui = SimpleNamespace(GetClientRect=lambda hwnd: (0, 0, 0, 0),
        IsIconic=lambda hwnd: state["iconic"], GetWindowLong=lambda hwnd, index: state["style"],
        GetWindowPlacement=lambda hwnd: (0, 2, (0, 0), (0, 0), state["normal"]))
    assert desktop.has_interactive_client(51)
    state["iconic"] = False
    assert not desktop.has_interactive_client(51)
    state.update(iconic=True, style=0x08000000)
    assert not desktop.has_interactive_client(51)
    state.update(style=0, normal=(0, 0, 0, 0))
    assert not desktop.has_interactive_client(51)


def test_unbound_close_requirement_cannot_use_hwnd_zero_as_absence_proof():
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.native = SimpleNamespace(gui=SimpleNamespace(IsWindow=lambda hwnd: False))
    requirement = SimpleNamespace(kind="close_window", expected="Fixture", binding={})
    assert not backend.read_requirement(requirement)


def test_open_requirement_excludes_proven_other_desktop_even_if_uncloaked():
    backend = WindowsBackend.__new__(WindowsBackend)
    app = packaged_app()
    backend.apps = SimpleNamespace(exact=lambda name: [app], validate=lambda selected: selected)
    backend.native = SimpleNamespace(windows=lambda: [dormant_frame(cloaked=False, on_current_desktop=False)])
    requirement = SimpleNamespace(kind="open_app", expected="Fixture", binding={})
    assert not backend.read_requirement(requirement)


def test_package_reactivation_rechecks_desktop_after_safety_before_launch(monkeypatch):
    windows = [dormant_frame()]
    desktop, catalog, launches, _ = launch_fixture(monkeypatch, windows)
    desktop.ensure_safe = lambda hwnd: windows[0].update(on_current_desktop=False)
    with pytest.raises(AutomationError, match="changed|desktop"):
        desktop.open_installed_app(packaged_app(), catalog, None, threading.Event())
    assert launches == []


def test_safe_target_guard_refuses_proven_other_desktop_before_process_access(monkeypatch):
    import win32process

    desktop = NativeDesktop.__new__(NativeDesktop)
    desktop.gui = SimpleNamespace(IsWindow=lambda hwnd: True)
    monkeypatch.setattr(module, "process_name", lambda hwnd: "fixture.exe")
    monkeypatch.setattr(module, "window_on_current_desktop", lambda hwnd: False)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId",
                        lambda hwnd: pytest.fail("Other-desktop guard should run before process access"))
    with pytest.raises(AutomationError, match="desktop"):
        desktop.ensure_safe(51)


def test_registered_namespace_can_match_existing_folder_only_with_exact_catalog_caption(tmp_path):
    _, app = namespace_catalog(tmp_path)
    window = {"hwnd": 51, "pid": 90, "app_id": "", "shell_folder": True,
              "executable": app.shell_handler_executable, "title": "Dynamic folder - " + app.name}
    assert module.window_matches_app(app, window)
    for changes in ({"title": "Dynamic folder"}, {"title": app.name + " misleading suffix"},
                    {"shell_folder": False}, {"app_id": "Some.Other.Registered.App"}, {"executable": ""}):
        assert not module.window_matches_app(app, {**window, **changes})


def test_parent_shell_metadata_is_merged_only_for_the_same_window_process_and_title():
    child = {"hwnd": 51, "pid": 90, "title": "Folder", "class_name": "FolderClass", "shell_folder": False}
    parent = {**child, "shell_folder": True, "folder_path": "D:\\fixture"}
    assert WindowsBackend.merge_shell_metadata([child], [parent])[0]["shell_folder"] is True
    for changes in ({"pid": 900}, {"title": "Replacement"}, {"class_name": "OtherClass"}):
        assert WindowsBackend.merge_shell_metadata([child], [{**parent, **changes}])[0]["shell_folder"] is False
