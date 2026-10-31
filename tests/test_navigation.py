import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Cancelled
from flowpilot.parser import CommandParser


@pytest.mark.parametrize("command", ["Open This PC", "Show This PC", "Go to My Computer", "Open Computer"])
def test_this_pc_uses_a_shell_location(command):
    step = CommandParser().parse(command).steps[0]
    assert step.kind == "open_location"
    assert step.args == {"location": "this pc"}


@pytest.mark.parametrize("command", [r"Open Downloads\Research", r"Go to D:\Academic 2", "Navigate to C:\\"])
def test_folder_navigation_grammar(command):
    step = CommandParser().parse(command).steps[0]
    assert step.kind == "open_path"


@pytest.mark.parametrize(
    "command,path",
    [
        ("Go to Videos", "videos"),
        ("Go to the Videos folder", "videos"),
        ("Open my music", "music"),
        ("Open the Pictures folder", "pictures"),
        ("Go to downloads", "downloads"),
        ("Open Videos", "videos"),
    ],
)
def test_spoken_known_folder_names_resolve_locally(command, path):
    steps = CommandParser().parse(command).steps
    assert len(steps) == 1
    assert steps[0].kind == "open_path"
    assert steps[0].args["path"] == path


def test_every_parser_known_folder_is_a_resolvable_alias():
    from flowpilot.config import known_folders
    from flowpilot.parser import KNOWN_FOLDER

    for name in known_folders():
        assert KNOWN_FOLDER.fullmatch(name), name


def test_navigation_accepts_existing_local_folder_outside_write_roots(tmp_path):
    from flowpilot.navigation import resolve_folder

    outside = tmp_path / "outside write roots"
    outside.mkdir()
    assert resolve_folder(str(outside)) == outside.resolve()
    child = tmp_path / "child"
    child.mkdir()
    assert resolve_folder("Downloads/child", {"downloads": tmp_path}) == child.resolve()
    assert resolve_folder(str(tmp_path.anchor)) == Path(tmp_path.anchor).resolve()


@pytest.mark.parametrize(
    "path",
    [
        r"\\server\share",
        "//server/share",
        r"\\?\C:\Windows",
        "shell:AppsFolder",
        "https://example.com",
        "relative folder",
        "folder\x00name",
    ],
)
def test_navigation_refuses_network_device_shell_and_relative_paths(path):
    from flowpilot.navigation import resolve_folder

    with pytest.raises(AutomationError):
        resolve_folder(path)


def test_navigation_refuses_files_and_missing_folders(tmp_path):
    from flowpilot.navigation import resolve_folder

    file = tmp_path / "app.exe"
    file.write_bytes(b"fixture")
    for path in (file, tmp_path / "missing"):
        with pytest.raises(AutomationError):
            resolve_folder(str(path))


def fake_navigation(monkeypatch, path):
    from flowpilot import navigation

    foreground, launches = [0], []
    window = SimpleNamespace(
        HWND=123, Document=SimpleNamespace(Folder=SimpleNamespace(Self=SimpleNamespace(Path=path)))
    )
    shell = SimpleNamespace(
        NameSpace=lambda key: SimpleNamespace(Self=SimpleNamespace(Path=path)), Windows=lambda: [window]
    )
    native = SimpleNamespace(
        target=0,
        resolve_app=lambda name: "C:/Windows/explorer.exe",
        gui=SimpleNamespace(
            GetForegroundWindow=lambda: foreground[0], GetClassName=lambda hwnd: "CabinetWClass"
        ),
        focus=lambda hwnd: foreground.__setitem__(0, hwnd),
    )
    monkeypatch.setattr(navigation.subprocess, "Popen", lambda args, **kw: launches.append((args, kw)))
    navigator = navigation.FolderNavigation(native, shell_factory=lambda: shell)
    return navigator, window, launches, foreground


def test_this_pc_resolves_registered_namespace_and_verifies_foreground(monkeypatch):
    namespace = "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
    navigator, _, launches, foreground = fake_navigation(monkeypatch, namespace)
    assert navigator.location("this pc") == namespace
    result = navigator.open(namespace, threading.Event(), virtual=True)
    assert result.verified
    assert foreground[0] == navigator.native.target == 123
    assert launches == []  # An existing exact location must be focused, never relaunched.
    with pytest.raises(AutomationError):
        navigator.location("shell:AppsFolder")


def test_folder_focus_is_verified_after_navigation(monkeypatch, tmp_path):
    navigator, window, _, _ = fake_navigation(monkeypatch, str(tmp_path))

    def focus_and_change(hwnd):
        window.Document.Folder.Self.Path = str(tmp_path.parent)

    navigator.native.focus = focus_and_change
    cancel = SimpleNamespace(wait=lambda timeout: False, is_set=lambda: False)
    assert not navigator.open(str(tmp_path), cancel).verified


def test_cancelled_navigation_does_not_launch(monkeypatch, tmp_path):
    navigator, _, launches, _ = fake_navigation(monkeypatch, str(tmp_path))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        navigator.open(str(tmp_path), cancel)
    assert launches == []


def test_three_opens_reuse_the_exact_folder(monkeypatch, tmp_path):
    navigator, _, launches, foreground = fake_navigation(monkeypatch, str(tmp_path))
    for _ in range(3):
        assert navigator.open(str(tmp_path), threading.Event()).verified
    assert foreground[0] == 123
    assert launches == []


def test_different_folders_navigate_in_one_explorer_window(monkeypatch, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    navigator, window, launches, _ = fake_navigation(monkeypatch, str(first))
    calls = []

    def navigate(path):
        calls.append(path)
        window.Document.Folder.Self.Path = path

    window.Navigate2 = navigate
    assert navigator.open(str(first), threading.Event()).verified
    assert navigator.open(str(second), threading.Event()).verified
    assert navigator.open(str(first), threading.Event()).verified
    assert calls == [str(second.resolve()), str(first.resolve())]
    assert launches == []


def test_failed_reuse_does_not_launch_another_window(monkeypatch, tmp_path):
    destination = tmp_path / "destination"
    destination.mkdir()
    navigator, window, launches, _ = fake_navigation(monkeypatch, str(tmp_path))
    window.Navigate2 = lambda path: None
    cancel = SimpleNamespace(wait=lambda seconds: False, is_set=lambda: False)
    assert not navigator.open(str(destination), cancel).verified
    assert launches == []


def test_first_folder_open_dispatches_once_only_when_no_explorer_exists(monkeypatch, tmp_path):
    navigator, window, launches, _ = fake_navigation(monkeypatch, str(tmp_path))
    shell = navigator.shell_factory()
    shell.Windows = lambda: [window] if launches else []
    assert navigator.open(str(tmp_path), threading.Event()).verified
    assert len(launches) == 1


def test_focus_error_does_not_trigger_duplicate_launch(monkeypatch, tmp_path):
    navigator, _, launches, _ = fake_navigation(monkeypatch, str(tmp_path))

    def focus(hwnd):
        raise AutomationError("Cannot acquire foreground")

    navigator.native.focus = focus
    with pytest.raises(AutomationError, match="foreground"):
        navigator.open(str(tmp_path), threading.Event())
    assert launches == []


def test_first_open_uses_discovered_folder_handler_without_removed_app_alias(monkeypatch, tmp_path):
    from flowpilot import navigation

    navigator, window, launches, _ = fake_navigation(monkeypatch, str(tmp_path))
    del navigator.native.resolve_app
    server = tmp_path / "registered folder server.exe"
    server.write_bytes(b"fixture; never executed")
    monkeypatch.setattr(navigation, "folder_handler_executable", lambda: str(server), raising=False)
    navigator.shell_factory().Windows = lambda: [window] if launches else []
    assert navigator.open(str(tmp_path), threading.Event()).verified
    assert launches == [([str(server), str(tmp_path.resolve())], {"shell": False})]


def test_first_open_without_discovered_folder_handler_never_launches(monkeypatch, tmp_path):
    from flowpilot import navigation

    navigator, _, launches, _ = fake_navigation(monkeypatch, str(tmp_path))
    del navigator.native.resolve_app
    monkeypatch.setattr(navigation, "folder_handler_executable", lambda: "", raising=False)
    navigator.shell_factory().Windows = lambda: []
    with pytest.raises(AutomationError, match="handler|association"):
        navigator.open(str(tmp_path), threading.Event())
    assert not launches
