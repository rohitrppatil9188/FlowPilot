from types import SimpleNamespace

from flowpilot.apps import AppCatalog, InstalledApp
from flowpilot.backend import WindowsBackend
from flowpilot.models import Observation
from flowpilot.parser import CommandParser


def backend_with_apps(apps):
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.apps = apps
    backend.native = SimpleNamespace(target=11, gui=SimpleNamespace(GetWindowText=lambda hwnd: str(hwnd)))
    return backend


def test_explicit_refresh_resolves_newly_installed_apps_before_any_side_effect(tmp_path):
    target = tmp_path / "new.exe"
    target.write_bytes(b"fixture")
    records = []
    catalog = AppCatalog(lambda: records)
    assert catalog.names() == []
    records.append(InstalledApp("new", "New editor", "exe", str(target)))
    backend_with_apps(catalog).preflight(CommandParser().parse("Refresh apps and open New editor"))


def test_installed_identity_has_priority_over_a_browser_article_title(tmp_path, monkeypatch):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, hwnd))
    target = tmp_path / "AsterEditor.exe"
    target.write_bytes(b"fixture")
    backend = backend_with_apps(
        AppCatalog(lambda: [InstalledApp("astereditor", "AsterEditor", "exe", str(target))])
    )
    windows = [
        {"hwnd": 11, "title": "AsterEditor news - Google Chrome", "process": "chrome.exe"},
        {"hwnd": 22, "title": "AsterEditor Premium", "process": "astereditor.exe", "executable": str(target)},
    ]
    actions = backend.candidates(
        CommandParser().parse("Switch to AsterEditor").steps[0], Observation(11, "", windows)
    )
    assert [action.target_hwnd for action in actions] == [22]


def test_same_named_app_approval_contains_the_actual_bound_launch_path(tmp_path):
    folders = [tmp_path / "first", tmp_path / "second"]
    records = []
    for i, folder in enumerate(folders):
        folder.mkdir()
        executable = folder / "Foo.exe"
        executable.write_bytes(b"fixture")
        records.append(InstalledApp(str(i), "Foo", "exe", str(executable)))
    backend = backend_with_apps(AppCatalog(lambda: records))
    actions = backend.candidates(CommandParser().parse("Open Foo").steps[0], Observation())
    assert len(actions) == 2
    assert {action.args["_launch_details"]["target"] for action in actions} == {a.target for a in records}


def test_folder_navigation_does_not_grant_file_write_access(tmp_path):
    import pytest

    from flowpilot.files import PathBoundary

    root, outside = tmp_path / "writable", tmp_path / "other local folder"
    root.mkdir()
    outside.mkdir()
    backend = backend_with_apps(AppCatalog(lambda: []))
    backend.boundary = PathBoundary([root])
    actions = backend.candidates(CommandParser().parse(f'Open "{outside}"').steps[0], Observation())
    assert actions[0].args["path"] == str(outside.resolve())
    backend.validate(actions[0])
    with pytest.raises(PermissionError, match="outside configured"):
        backend.candidates(
            CommandParser().parse(f'Create folder "{outside / "new"}"').steps[0], Observation()
        )
