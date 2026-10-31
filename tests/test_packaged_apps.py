from pathlib import Path

from flowpilot.apps import _discover_apps_folder


def library():
    from flowpilot import packaged_apps
    return packaged_apps


def test_package_manifest_binds_unique_executable_without_app_name_assumptions(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    executable = root / "UnusualName.exe"
    executable.write_bytes(b"fixture")
    (root / "AppxManifest.xml").write_text('<Package xmlns="urn:example"><Applications><Application Id="App" Executable="UnusualName.exe" /></Applications></Package>')
    actual = library().package_executable("Future.Package_abcdefghijklm!App", paths=lambda family: [root])
    assert actual == str(executable.resolve())


def test_shared_manifest_executable_is_not_unique_application_identity(tmp_path):
    (tmp_path / "Shared.exe").write_bytes(b"fixture")
    (tmp_path / "AppxManifest.xml").write_text('<Package><Applications><Application Id="First" Executable="Shared.exe"/><Application Id="Second" Executable="Shared.exe"/></Applications></Package>')
    assert library().package_executable("Future.Package_abcdefghijklm!First", paths=lambda family: [tmp_path]) == ""


def test_invalid_manifest_paths_cannot_escape_registered_package(tmp_path):
    outside = tmp_path / "outside.exe"
    outside.write_bytes(b"fixture")
    root = tmp_path / "package"
    root.mkdir()
    (root / "AppxManifest.xml").write_text('<Package><Applications><Application Id="App" Executable="../outside.exe"/></Applications></Package>')
    assert library().package_executable("Future.Package_abcdefghijklm!App", paths=lambda family: [root]) == ""
    calls = []
    assert library().package_executable("classic.or.browser!App", paths=lambda family: calls.append(family)) == ""
    assert calls == []


def test_missing_and_malformed_manifest_are_optional_metadata(tmp_path):
    assert library().package_executable("Future.Package_abcdefghijklm!App", paths=lambda family: [tmp_path]) == ""
    (tmp_path / "AppxManifest.xml").write_text("broken XML")
    assert library().package_executable("Future.Package_abcdefghijklm!App", paths=lambda family: [tmp_path]) == ""


def test_apps_folder_adds_package_executable_to_current_registration(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from flowpilot import apps

    executable = tmp_path / "Future.exe"
    executable.write_bytes(b"fixture")
    monkeypatch.setattr(apps, "package_executable", lambda app_id: str(executable))
    item = SimpleNamespace(Path="Future.Package_abcdefghijklm!App", Name="Future", ExtendedProperty=lambda name: "")
    shell = SimpleNamespace(NameSpace=lambda value: SimpleNamespace(Items=lambda: [item]))
    result = _discover_apps_folder(shell)
    assert len(result) == 1 and Path(result[0].executable) == executable
