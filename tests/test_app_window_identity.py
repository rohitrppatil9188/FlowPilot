from pathlib import Path

import pytest

from flowpilot.apps import AppCatalog, InstalledApp, ShortcutMetadata
from flowpilot.models import AutomationError
from flowpilot.native import window_matches_app


def installation(tmp_path):
    root = tmp_path / "installed"
    root.mkdir()
    launcher = root / "Aster.exe"
    launcher.write_bytes(b"installed launcher")
    (root / "Update.exe").write_bytes(b"installed updater")
    version = root / "app-1.2.3"
    version.mkdir()
    executable = version / launcher.name
    executable.write_bytes(b"installed application")
    record = InstalledApp("appsfolder:vendor.aster", "Aster", "appsfolder", "vendor.aster",
                          executable=str(launcher))
    return AppCatalog(lambda: [record]), launcher, executable


def test_versioned_installed_executable_is_a_discovered_window_identity(tmp_path):
    catalog, _, executable = installation(tmp_path)
    app = catalog.exact("Aster")[0]
    assert catalog.validate(app) == app
    assert window_matches_app(app, {"app_id": "", "process": executable.name.lower(),
                                    "executable": str(executable)})


def test_versioned_window_fallback_requires_installed_updater_evidence(tmp_path):
    catalog, launcher, executable = installation(tmp_path)
    (launcher.parent / "Update.exe").unlink()
    app = catalog.exact("Aster")[0]
    assert not window_matches_app(app, {"app_id": "", "process": executable.name.lower(),
                                       "executable": str(executable)})


def test_versioned_signed_bootstrap_without_updater_uses_product_and_signer(tmp_path, monkeypatch):
    import flowpilot.apps as apps

    catalog, launcher, executable = installation(tmp_path)
    (launcher.parent / "Update.exe").unlink()
    monkeypatch.setattr(apps, "matching_signed_product", lambda first, second: first == launcher
                        and second == executable, raising=False)
    selected = catalog.exact("Aster")[0]
    assert window_matches_app(selected, {"app_id": "", "process": executable.name.lower(),
                                         "executable": str(executable)})
    assert catalog.validate(selected) == selected


def test_versioned_bootstrap_with_different_or_untrusted_signer_is_not_identity(tmp_path, monkeypatch):
    import flowpilot.apps as apps

    catalog, launcher, executable = installation(tmp_path)
    (launcher.parent / "Update.exe").unlink()
    monkeypatch.setattr(apps, "matching_signed_product", lambda first, second: False, raising=False)
    assert not window_matches_app(catalog.exact("Aster")[0], {"app_id": "",
        "process": executable.name.lower(), "executable": str(executable)})


def test_versioned_window_fallback_rejects_another_installation(tmp_path):
    catalog, _, executable = installation(tmp_path)
    other = tmp_path / "other" / executable.name
    other.parent.mkdir()
    other.write_bytes(b"another executable")
    assert not window_matches_app(catalog.exact("Aster")[0], {
        "app_id": "", "process": executable.name.lower(), "executable": str(other)})


def test_versioned_identity_change_invalidates_selected_launch(tmp_path):
    catalog, _, executable = installation(tmp_path)
    selected = catalog.exact("Aster")[0]
    executable.write_bytes(b"replacement application with different contents")
    with pytest.raises(AutomationError, match="changed"):
        catalog.validate(selected)


def test_incomplete_old_version_does_not_hide_the_live_version(tmp_path):
    catalog, launcher, executable = installation(tmp_path)
    (launcher.parent / "app-0.1.0").mkdir()
    assert window_matches_app(catalog.exact("Aster")[0], {
        "app_id": "", "process": executable.name.lower(), "executable": str(executable)})


@pytest.mark.parametrize("kind", ["appsfolder", "exe"])
def test_dedicated_full_paths_disambiguate_equal_process_basenames(tmp_path, kind):
    records = []
    for name in ("first", "second"):
        root = tmp_path / name
        root.mkdir()
        executable = root / "workspace.exe"
        executable.write_bytes(name.encode())
        target = "vendor." + name if kind == "appsfolder" else str(executable)
        records.append(InstalledApp(name, name, kind, target,
                                    executable=str(executable)))
    catalog = AppCatalog(lambda: records)
    for record in records:
        selected = catalog.exact(record.name)[0]
        assert window_matches_app(selected, {
            "app_id": "", "process": "workspace.exe", "executable": selected.executable})
        other = next(r for r in records if r.id != record.id)
        assert not window_matches_app(selected, {
            "app_id": "", "process": "workspace.exe", "executable": other.executable})


@pytest.mark.parametrize("kind", ["exe", "shortcut"])
def test_prepared_unregistered_app_rejects_same_name_outside_its_installation(tmp_path, kind):
    executable = tmp_path / "workspace.exe"
    executable.write_bytes(b"installed")
    target, shortcut = str(executable), None
    if kind == "shortcut":
        target = str(tmp_path / "Workspace.lnk")
        Path(target).write_bytes(b"test shortcut")
        shortcut = ShortcutMetadata(str(executable))
    selected = AppCatalog(lambda: [InstalledApp("owned", "Owned", kind, target, shortcut=shortcut)]).exact("Owned")[0]
    other = tmp_path / "unrelated" / executable.name
    other.parent.mkdir()
    other.write_bytes(b"unrelated")
    assert window_matches_app(selected, {"process": "workspace.exe", "executable": str(executable)})
    assert not window_matches_app(selected, {"process": "workspace.exe", "executable": str(other)})
    assert not window_matches_app(selected, {"process": "workspace.exe"})


def test_browser_installed_app_cannot_claim_shared_browser_executable(tmp_path):
    executable = tmp_path / "browser.exe"
    executable.write_bytes(b"browser")
    app = AppCatalog(lambda: [InstalledApp("web", "Web Board", "appsfolder",
        "Browser._crx.board", executable=str(executable))]).exact("Web Board")[0]
    assert not window_matches_app(app, {"app_id": "", "process": "browser.exe",
                                       "executable": str(executable)})


def test_same_basename_in_nested_nonversion_directory_is_not_identity(tmp_path):
    catalog, launcher, _ = installation(tmp_path)
    nested = launcher.parent / "resources"
    nested.mkdir()
    executable = nested / launcher.name
    executable.write_bytes(b"unrelated helper")
    assert not window_matches_app(catalog.exact("Aster")[0], {
        "app_id": "", "process": executable.name.lower(), "executable": str(executable)})


def test_versioned_executable_symlink_cannot_escape_installation(tmp_path):
    catalog, _, executable = installation(tmp_path)
    outside = tmp_path / "outside.exe"
    outside.write_bytes(b"outside")
    executable.unlink()
    try:
        executable.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation unavailable for this Windows account")
    assert not window_matches_app(catalog.exact("Aster")[0], {
        "app_id": "", "process": executable.name.lower(), "executable": str(Path(executable))})
